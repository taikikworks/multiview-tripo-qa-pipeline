"""Resilient Blender 5.2+ headless post-processor & re-import QA for 3D assets.

Performs:
1. Deterministic orientation (-Y forward, +Z up) and real-world scale normalization (Z_min = 0.000 m)
2. Configurable UV seam split welding with over-weld collapse detection + bounded pinhole fill
3. Target triangle budget decimation (skipped automatically if already <= target_tris) + 2K UV atlas
4. Exact UV triangle rasterization mask (no alpha dependency!) + UV overlap & coverage metrics
5. High-to-Low Cycles 2K PBR 6-map bake supporting multi-material & no-texture GLBs,
   OpenGL/DirectX normal switching, explicit CPU/GPU device selection, bake ray-miss detection,
   and memory-efficient UV island dilation padding
6. Static FBX + GLB export
7. Mandatory empty-scene DIRECT re-import QA for BOTH FBX and GLB (before any material rebuild),
   side-by-side comparison against external PBR reconstruction, full diagnostic Preview/ suite,
   structured Preview/reimport_qa_report.json, and non-zero exit code on FAIL.

Usage:
  blender -b --factory-startup --python-exit-code 1 -P scripts/blender_postprocess_template.py -- \
    --glb path/to/raw.glb --out-dir path/to/export --name MyAsset \
    --target-height 1.85 --target-tris 30000 --tex-res 2048
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import zlib
from pathlib import Path
from typing import Any

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Blender 5.2+ Tripo3D -> Game-Ready FBX/GLB + Direct Re-Import QA")
    ap.add_argument("--glb", required=True, help="Input .glb file")
    ap.add_argument("--out-dir", required=True, help="Output export directory")
    ap.add_argument("--name", default="Asset", help="Base asset name")
    ap.add_argument("--target-height", type=float, default=None, help="Normalize Z height to meters")
    ap.add_argument("--target-length", type=float, default=None, help="Normalize Y depth/length to meters")
    ap.add_argument("--target-width", type=float, default=None, help="Normalize X width to meters")
    ap.add_argument("--rotate-z-deg", type=float, default=-90.0, help="Z rotation in degrees (default: -90)")
    ap.add_argument("--target-tris", type=int, default=30000, help="Target triangle budget (default: 30000)")
    ap.add_argument("--tex-res", type=int, default=2048, help="Texture atlas resolution (default: 2048)")
    ap.add_argument("--cage-ratio", type=float, default=0.004, help="Bake cage extrusion ratio of max_dim (default: 0.004)")
    ap.add_argument("--weld-dist-ratio", type=float, default=0.00025, help="Weld merge distance as ratio of max_dim (default: 0.00025)")
    ap.add_argument("--max-weld-collapse-ratio", type=float, default=0.75, help="Fail/warn threshold for fraction of verts removed by weld")
    ap.add_argument("--fill-holes-max-sides", type=int, default=8, help="Fill only tiny pinhole loops <= N edges (0 disables hole fill)")
    ap.add_argument("--normal-format", choices=["opengl", "directx"], default="opengl", help="Normal map green channel convention")
    ap.add_argument("--device", choices=["auto", "cpu", "cuda", "optix", "hip", "metal"], default="auto", help="Cycles compute device")
    ap.add_argument("--coat-mode", choices=["metallic", "none", "constant"], default="metallic", help="CoatMask generation strategy")
    ap.add_argument("--coat-value", type=float, default=0.15, help="Constant CoatMask value when --coat-mode=constant")
    ap.add_argument("--padding-passes", type=int, default=16, help="UV dilation padding passes (default: 16)")
    ap.add_argument("--bake-samples", type=int, default=16, help="Cycles samples for baking (default: 16)")
    ap.add_argument("--qa-samples", type=int, default=32, help="Cycles samples for QA renders (default: 32)")
    ap.add_argument("--qa-res", type=int, default=640, help="QA render tile resolution (default: 640)")
    ap.add_argument("--max-bake-miss-ratio", type=float, default=0.05, help="Max allowed unbaked pixel ratio inside UV area (default: 0.05)")
    ap.add_argument("--max-uv-overlap-ratio", type=float, default=0.05, help="Max allowed UV overlap ratio (default: 0.05)")
    ap.add_argument("--no-fail-on-qa", action="store_true", help="Exit 0 even if QA verdict is FAIL")
    return ap.parse_args(argv)


def write_png(path: Path, arr: np.ndarray) -> None:
    arr = np.ascontiguousarray(arr, dtype=np.uint8)
    h, w, c = arr.shape
    color_type = 6 if c == 4 else 2
    raw = bytearray((w * c + 1) * h)
    stride = w * c + 1
    for y in range(h):
        off = y * stride
        raw[off] = 0
        raw[off + 1 : off + stride] = arr[y].tobytes()

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def load_rgb_u8(path: Path) -> np.ndarray:
    im = bpy.data.images.load(str(path), check_existing=False)
    try:
        w, h = im.size
        buf = np.empty(w * h * 4, dtype=np.float32)
        im.pixels.foreach_get(buf)
        rgba = buf.reshape((h, w, 4))[::-1, :, :3]
        return np.clip(np.rint(rgba * 255.0), 0, 255).astype(np.uint8)
    finally:
        bpy.data.images.remove(im)


def save_grid(tiles_or_paths: list[Path | np.ndarray], out_path: Path, cols: int, rows: int, pad: int = 12) -> None:
    tiles = [load_rgb_u8(t) if isinstance(t, Path) else t for t in tiles_or_paths]
    th, tw, _ = tiles[0].shape
    cw = cols * tw + (cols + 1) * pad
    ch = rows * th + (rows + 1) * pad
    canvas = np.full((ch, cw, 3), 238, dtype=np.uint8)
    for idx, tile in enumerate(tiles):
        r, c = divmod(idx, cols)
        y0 = pad + r * (th + pad)
        x0 = pad + c * (tw + pad)
        canvas[y0 : y0 + th, x0 : x0 + tw] = tile[:th, :tw, :3]
    write_png(out_path, canvas)


def rasterize_uv_occupancy(mesh: bpy.types.Mesh, res: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Rasterize low-poly mesh UVs directly into occupancy mask, overlap count, and wireframe layout."""
    mesh.calc_loop_triangles()
    uv_layer = mesh.uv_layers.active
    counts = np.zeros((res, res), dtype=np.int32)
    edges_img = np.full((res, res, 3), 28, dtype=np.uint8)
    if uv_layer is None:
        return np.zeros((res, res), dtype=bool), counts, edges_img

    uv_data = uv_layer.data
    for tri in mesh.loop_triangles:
        u0, v0 = uv_data[tri.loops[0]].uv
        u1, v1 = uv_data[tri.loops[1]].uv
        u2, v2 = uv_data[tri.loops[2]].uv
        # Image row 0 = top (v=1), row res-1 = bottom (v=0)
        x0, y0 = u0 * (res - 1), (1.0 - v0) * (res - 1)
        x1, y1 = u1 * (res - 1), (1.0 - v1) * (res - 1)
        x2, y2 = u2 * (res - 1), (1.0 - v2) * (res - 1)

        min_x = max(0, int(math.floor(min(x0, x1, x2))))
        max_x = min(res - 1, int(math.ceil(max(x0, x1, x2))))
        min_y = max(0, int(math.floor(min(y0, y1, y2))))
        max_y = min(res - 1, int(math.ceil(max(y0, y1, y2))))
        if max_x < min_x or max_y < min_y:
            continue

        denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(denom) < 1e-10:
            continue

        xs = np.arange(min_x, max_x + 1, dtype=np.float32)[None, :] + 0.5
        ys = np.arange(min_y, max_y + 1, dtype=np.float32)[:, None] + 0.5
        w0 = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / denom
        w1 = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / denom
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        sub = counts[min_y : max_y + 1, min_x : max_x + 1]
        sub[inside] += 1

        # Draw crisp UV triangle border on layout preview
        border = inside & ((w0 < 0.06) | (w1 < 0.06) | (w2 < 0.06))
        esub = edges_img[min_y : max_y + 1, min_x : max_x + 1]
        esub[inside] = np.array([58, 96, 132], dtype=np.uint8)
        esub[border] = np.array([230, 245, 255], dtype=np.uint8)

    mask = counts > 0
    return mask, counts, edges_img


def dilate_uv_padding_fast(
    img: np.ndarray,
    mask: np.ndarray,
    passes: int = 16,
    fallback_fill: tuple[float, ...] | None = None,
) -> np.ndarray:
    """Memory-lean 4-neighbor + diagonal alternating UV island dilation with safe background fill."""
    out = img.astype(np.float32, copy=True)
    valid = mask.astype(bool, copy=True)
    h, w = valid.shape
    c = out.shape[2]
    acc = np.empty_like(out)
    cnt = np.empty((h, w), dtype=np.float32)

    for step in range(passes):
        if valid.all():
            break
        acc.fill(0.0)
        cnt.fill(0.0)
        shifts = [(-1, 0), (1, 0), (0, -1), (0, 1)]
        if step % 2 == 0:
            shifts.extend([(-1, -1), (-1, 1), (1, -1), (1, 1)])
        for dy, dx in shifts:
            sy0 = max(0, -dy)
            sy1 = h - max(0, dy)
            sx0 = max(0, -dx)
            sx1 = w - max(0, dx)
            dy0 = max(0, dy)
            dy1 = h - max(0, -dy)
            dx0 = max(0, dx)
            dx1 = w - max(0, -dx)

            v_slice = valid[sy0:sy1, sx0:sx1]
            if not v_slice.any():
                continue
            vf = v_slice.astype(np.float32)
            cnt[dy0:dy1, dx0:dx1] += vf
            for ch in range(c):
                acc[dy0:dy1, dx0:dx1, ch] += out[sy0:sy1, sx0:sx1, ch] * vf

        fill = (~valid) & (cnt > 0.0)
        if not fill.any():
            break
        inv = 1.0 / cnt[fill]
        for ch in range(c):
            out[:, :, ch][fill] = acc[:, :, ch][fill] * inv
        valid[fill] = True

    # Fill any remaining unreached gutter background so mipmaps & texture QA never see dead black voids
    if (~valid).any():
        if fallback_fill is not None:
            for ch in range(c):
                out[:, :, ch][~valid] = fallback_fill[min(ch, len(fallback_fill) - 1)]
        elif mask.any():
            for ch in range(c):
                out[:, :, ch][~valid] = float(out[:, :, ch][mask].mean())
    return out


def setup_cycles(scene: bpy.types.Scene, device_mode: str, samples: int, denoise: bool) -> str:
    scene.render.engine = "CYCLES"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = denoise
    if device_mode == "cpu":
        scene.cycles.device = "CPU"
        return "CPU"

    order = [device_mode.upper()] if device_mode != "auto" else ["OPTIX", "CUDA", "HIP", "METAL"]
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for dev_type in order:
            try:
                prefs.compute_device_type = dev_type
                prefs.get_devices()
                enabled = False
                for d in prefs.devices:
                    use_dev = d.type == dev_type
                    d.use = use_dev
                    enabled = enabled or use_dev
                if enabled:
                    scene.cycles.device = "GPU"
                    return dev_type
            except Exception:
                continue
    except Exception:
        pass
    scene.cycles.device = "CPU"
    return "CPU"


def aim_cam(cam_obj: bpy.types.Object, loc: Vector, target: Vector, up: Vector) -> None:
    cam_obj.location = loc
    z_axis = (loc - target).normalized()
    x_axis = up.cross(z_axis)
    if x_axis.length < 1e-6:
        x_axis = Vector((1.0, 0.0, 0.0))
    x_axis.normalize()
    y_axis = z_axis.cross(x_axis).normalized()
    cam_obj.matrix_world = Matrix(
        (
            (x_axis.x, y_axis.x, z_axis.x, loc.x),
            (x_axis.y, y_axis.y, z_axis.y, loc.y),
            (x_axis.z, y_axis.z, z_axis.z, loc.z),
            (0.0, 0.0, 0.0, 1.0),
        )
    )


def wire_pbr(ob: bpy.types.Object, name: str, tex_paths: dict[str, Path], normal_format: str) -> None:
    mat = bpy.data.materials.new(f"M_{name}_PBR")
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    def add_img(path: Path, cs: str):
        node = nt.nodes.new("ShaderNodeTexImage")
        im = bpy.data.images.load(str(path), check_existing=False)
        im.colorspace_settings.name = cs
        node.image = im
        return node

    t_alb = add_img(tex_paths["Albedo"], "sRGB")
    t_ms = add_img(tex_paths["MetallicSmoothness"], "Non-Color")
    t_rgh = add_img(tex_paths["Roughness"], "Non-Color")
    t_nrm = add_img(tex_paths["Normal"], "Non-Color")
    t_coat = add_img(tex_paths["CoatMask"], "Non-Color")

    # Link Albedo directly to Principled BSDF Base Color so BOTH FBX and GLB direct exporters preserve it
    nt.links.new(t_alb.outputs["Color"], bsdf.inputs["Base Color"])

    sep_ms = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(t_ms.outputs["Color"], sep_ms.inputs["Color"])
    nt.links.new(sep_ms.outputs["Red"], bsdf.inputs["Metallic"])
    nt.links.new(t_rgh.outputs["Color"], bsdf.inputs["Roughness"])

    nmap = nt.nodes.new("ShaderNodeNormalMap")
    nmap.inputs["Strength"].default_value = 1.0
    if normal_format == "directx":
        sep_n = nt.nodes.new("ShaderNodeSeparateColor")
        comb_n = nt.nodes.new("ShaderNodeCombineColor")
        inv_g = nt.nodes.new("ShaderNodeMath")
        inv_g.operation = "SUBTRACT"
        inv_g.inputs[0].default_value = 1.0
        nt.links.new(t_nrm.outputs["Color"], sep_n.inputs["Color"])
        nt.links.new(sep_n.outputs["Red"], comb_n.inputs["Red"])
        nt.links.new(sep_n.outputs["Green"], inv_g.inputs[1])
        nt.links.new(inv_g.outputs["Value"], comb_n.inputs["Green"])
        nt.links.new(sep_n.outputs["Blue"], comb_n.inputs["Blue"])
        nt.links.new(comb_n.outputs["Color"], nmap.inputs["Color"])
    else:
        nt.links.new(t_nrm.outputs["Color"], nmap.inputs["Color"])
    nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

    if "Coat Weight" in bsdf.inputs:
        nt.links.new(t_coat.outputs["Color"], bsdf.inputs["Coat Weight"])

    ob.data.materials.clear()
    ob.data.materials.append(mat)


def ensure_default_material(ob: bpy.types.Object) -> bool:
    """Ensure mesh has at least one Principled BSDF material (handles --no-texture GLBs)."""
    had_materials = len(ob.data.materials) > 0 and any(m is not None for m in ob.data.materials)
    if not had_materials:
        mat = bpy.data.materials.new("M_FallbackNeutral")
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf is not None:
            bsdf.inputs["Base Color"].default_value = (0.62, 0.62, 0.62, 1.0)
            bsdf.inputs["Metallic"].default_value = 0.0
            bsdf.inputs["Roughness"].default_value = 0.55
        ob.data.materials.clear()
        ob.data.materials.append(mat)
    return had_materials


def setup_qa_studio(scene: bpy.types.Scene, bmin: Vector, bmax: Vector, device_mode: str, samples: int, res: int) -> tuple[bpy.types.Object, Vector, float]:
    setup_cycles(scene, device_mode, samples=samples, denoise=True)
    scene.render.resolution_x = scene.render.resolution_y = res
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    for vt in ("AgX", "Khronos PBR Neutral", "Standard"):
        try:
            scene.view_settings.view_transform = vt
            break
        except TypeError:
            continue

    world = bpy.data.worlds.new("QAWorld")
    scene.world = world
    bg = next(n for n in world.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs["Color"].default_value = (0.76, 0.78, 0.80, 1.0)
    bg.inputs["Strength"].default_value = 0.48

    dims = bmax - bmin
    center = (bmin + bmax) * 0.5
    md = max(dims.x, dims.y, dims.z, 0.05)
    for lname, dvec, e_mul in [
        ("Key", (1.2, -1.4, 1.5), 140.0),
        ("Fill", (-1.5, -1.0, 1.1), 75.0),
        ("Rim", (-0.5, 1.5, 1.3), 95.0),
    ]:
        ld = bpy.data.lights.new(lname, type="AREA")
        ld.shape = "DISK"
        ld.size = md * 1.2
        ld.energy = e_mul * (md ** 2)
        lo = bpy.data.objects.new(lname, ld)
        bpy.context.collection.objects.link(lo)
        lo.location = center + Vector(dvec) * md
        lo.rotation_euler = (center - lo.location).to_track_quat("-Z", "Y").to_euler()

    cam_d = bpy.data.cameras.new("QACam")
    cam_d.clip_start = 0.001
    cam_d.clip_end = max(100.0, md * 50.0)
    cam_o = bpy.data.objects.new("QACam", cam_d)
    bpy.context.collection.objects.link(cam_o)
    scene.camera = cam_o
    return cam_o, center, md


def render_4view_sheet(
    scene: bpy.types.Scene,
    cam_o: bpy.types.Object,
    center: Vector,
    md: float,
    tmp_dir: Path,
    prefix: str,
    out_sheet: Path,
) -> Path:
    cam_d = cam_o.data
    paths: list[Path] = []
    for vn, ct, dv in [
        ("front", "ORTHO", Vector((0, -1, 0))),
        ("left", "ORTHO", Vector((1, 0, 0))),
        ("back", "ORTHO", Vector((0, 1, 0))),
        ("hero", "PERSP", Vector((0.65, -1.0, 0.25)).normalized()),
    ]:
        cam_d.type = ct
        if ct == "ORTHO":
            cam_d.ortho_scale = md * 1.18
            loc = center + dv * (md * 2.5)
        else:
            cam_d.lens = 55.0
            loc = center + dv * (md * 1.9)
        aim_cam(cam_o, loc, center, Vector((0, 0, 1)))
        out_p = tmp_dir / f"{prefix}_{vn}.png"
        scene.render.filepath = str(out_p)
        bpy.ops.render.render(write_still=True)
        paths.append(out_p)
    save_grid(paths, out_sheet, cols=2, rows=2)
    return paths[3]


def inspect_imported_scene() -> tuple[list[bpy.types.Object], dict[str, Any], Vector, Vector]:
    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError("No MESH object found after re-import")
    dg = bpy.context.evaluated_depsgraph_get()
    all_pts: list[Vector] = []
    total_tris = 0
    total_verts = 0
    mat_names: list[str] = []
    tex_node_count = 0
    linked_img_count = 0
    missing_img_paths: list[str] = []
    uv_layers = 0
    scales = []

    for ob in meshes:
        scales.append([round(s, 5) for s in ob.scale])
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        try:
            all_pts.extend(ev.matrix_world @ v.co for v in me.vertices)
            me.calc_loop_triangles()
            total_tris += len(me.loop_triangles)
            total_verts += len(me.vertices)
            uv_layers = max(uv_layers, len(me.uv_layers))
        finally:
            ev.to_mesh_clear()
        for mat in ob.data.materials:
            if mat is None:
                continue
            mat_names.append(mat.name)
            if mat.node_tree is not None:
                for n in mat.node_tree.nodes:
                    if n.type == "TEX_IMAGE":
                        tex_node_count += 1
                        if n.image is not None:
                            linked_img_count += 1
                            if not n.image.packed_file and n.image.filepath:
                                abs_p = Path(bpy.path.abspath(n.image.filepath))
                                if not abs_p.exists():
                                    missing_img_paths.append(str(abs_p))

    bmin = Vector((min(p.x for p in all_pts), min(p.y for p in all_pts), min(p.z for p in all_pts)))
    bmax = Vector((max(p.x for p in all_pts), max(p.y for p in all_pts), max(p.z for p in all_pts)))
    dims = bmax - bmin
    info = {
        "mesh_objects": len(meshes),
        "scales": scales,
        "dimensions_m": [round(dims.x, 5), round(dims.y, 5), round(dims.z, 5)],
        "z_min_m": round(bmin.z, 6),
        "vertices": total_verts,
        "triangles": total_tris,
        "uv_layers": uv_layers,
        "materials": mat_names,
        "texture_nodes": tex_node_count,
        "linked_images": linked_img_count,
        "missing_image_paths": missing_img_paths,
    }
    return meshes, info, bmin, bmax


def render_wireframe_preview(
    meshes: list[bpy.types.Object],
    scene: bpy.types.Scene,
    cam_o: bpy.types.Object,
    center: Vector,
    md: float,
    out_path: Path,
) -> None:
    wf_mat = bpy.data.materials.new("M_QA_Wireframe")
    nt = wf_mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    mix = nt.nodes.new("ShaderNodeMixShader")
    wf = nt.nodes.new("ShaderNodeWireframe")
    wf.use_pixel_size = True
    wf.inputs["Size"].default_value = 1.15
    base_s = nt.nodes.new("ShaderNodeBsdfDiffuse")
    base_s.inputs["Color"].default_value = (0.76, 0.79, 0.84, 1.0)
    line_s = nt.nodes.new("ShaderNodeEmission")
    line_s.inputs["Color"].default_value = (0.06, 0.08, 0.12, 1.0)
    line_s.inputs["Strength"].default_value = 1.0
    nt.links.new(wf.outputs["Fac"], mix.inputs["Fac"])
    nt.links.new(base_s.outputs["BSDF"], mix.inputs[1])
    nt.links.new(line_s.outputs["Emission"], mix.inputs[2])
    nt.links.new(mix.outputs["Shader"], out.inputs["Surface"])

    saved = []
    for ob in meshes:
        saved.append((ob, list(ob.data.materials)))
        ob.data.materials.clear()
        ob.data.materials.append(wf_mat)
    try:
        cam_o.data.type = "PERSP"
        cam_o.data.lens = 55.0
        aim_cam(cam_o, center + Vector((0.65, -1.0, 0.25)).normalized() * (md * 1.9), center, Vector((0, 0, 1)))
        scene.render.filepath = str(out_path)
        bpy.ops.render.render(write_still=True)
    finally:
        for ob, mats in saved:
            ob.data.materials.clear()
            for m in mats:
                ob.data.materials.append(m)
        bpy.data.materials.remove(wf_mat)


def fill_bounded_pinholes(bm: bmesh.types.BMesh, max_sides: int, max_perimeter: float) -> int:
    """Fill only tiny pinhole boundary loops, avoiding large intentional openings."""
    if max_sides <= 0:
        return 0
    boundary_edges = {e for e in bm.edges if e.is_boundary}
    visited: set[bmesh.types.BMEdge] = set()
    pinhole_edges: list[bmesh.types.BMEdge] = []
    loops_filled = 0

    for start in boundary_edges:
        if start in visited:
            continue
        loop_edges = []
        stack = [start]
        visited.add(start)
        while stack:
            cur = stack.pop()
            loop_edges.append(cur)
            for v in cur.verts:
                for nxt in v.link_edges:
                    if nxt in boundary_edges and nxt not in visited:
                        visited.add(nxt)
                        stack.append(nxt)
        perim = sum(e.calc_length() for e in loop_edges)
        if 3 <= len(loop_edges) <= max_sides and perim <= max_perimeter:
            pinhole_edges.extend(loop_edges)
            loops_filled += 1

    if pinhole_edges:
        bmesh.ops.holes_fill(bm, edges=pinhole_edges, sides=max_sides)
    return loops_filled


def main() -> int:
    args = parse_args()
    glb_path = Path(args.glb).resolve()
    out_dir = Path(args.out_dir).resolve()
    models_dir = out_dir / "Models"
    tex_dir = out_dir / "Textures"
    preview_dir = out_dir / "Preview"
    tmp_dir = out_dir / "_tmp"
    for d in (models_dir, tex_dir, preview_dir, tmp_dir):
        d.mkdir(parents=True, exist_ok=True)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(glb_path))

    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"No MESH objects imported from {glb_path}")

    # Bake world transforms into each mesh and join into one high-poly source
    bpy.ops.object.select_all(action="DESELECT")
    for m in meshes:
        m.data.transform(m.matrix_world.copy())
        m.matrix_world = Matrix.Identity(4)
        m.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    high_ob = bpy.context.view_layer.objects.active
    high_ob.name = f"{args.name}_HighPoly"
    for o in list(bpy.context.scene.objects):
        if o != high_ob:
            bpy.data.objects.remove(o, do_unlink=True)

    had_source_materials = ensure_default_material(high_ob)
    source_material_count = len([m for m in high_ob.data.materials if m is not None])

    # Deterministic orientation & real-world scale normalization
    if abs(args.rotate_z_deg) > 1e-6:
        high_ob.data.transform(Matrix.Rotation(math.radians(args.rotate_z_deg), 4, "Z"))
    pts = [v.co.copy() for v in high_ob.data.vertices]
    bmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    bmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    dims = bmax - bmin

    scale = 1.0
    if args.target_height is not None:
        scale = args.target_height / max(dims.z, 1e-6)
    elif args.target_length is not None:
        scale = args.target_length / max(dims.y, 1e-6)
    elif args.target_width is not None:
        scale = args.target_width / max(dims.x, 1e-6)
    if abs(scale - 1.0) > 1e-6:
        high_ob.data.transform(Matrix.Scale(scale, 4))

    pts = [v.co.copy() for v in high_ob.data.vertices]
    bmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    bmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    shift = Vector((-(bmin.x + bmax.x) * 0.5, -(bmin.y + bmax.y) * 0.5, -bmin.z))
    high_ob.data.transform(Matrix.Translation(shift))
    high_ob.matrix_world = Matrix.Identity(4)

    # Weld Tripo UV seam splits + bounded pinhole fill + collapse detection
    max_dim = max((bmax - bmin).x, (bmax - bmin).y, (bmax - bmin).z, 1e-4)
    bm = bmesh.new()
    bm.from_mesh(high_ob.data)
    verts_before_weld = len(bm.verts)
    nm_before = sum(1 for e in bm.edges if not e.is_manifold)
    weld_dist = max_dim * args.weld_dist_ratio
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=weld_dist)
    verts_after_weld = len(bm.verts)
    weld_collapse_ratio = (verts_before_weld - verts_after_weld) / max(1, verts_before_weld)
    pinholes_filled = fill_bounded_pinholes(bm, args.fill_holes_max_sides, max_dim * 0.03)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    nm_after = sum(1 for e in bm.edges if not e.is_manifold)
    bm.to_mesh(high_ob.data)
    bm.free()
    high_ob.data.validate(verbose=False)
    for p in high_ob.data.polygons:
        p.use_smooth = True

    # Build low-poly welded MikkTSpace mesh (skip Decimate if already <= target_tris)
    low_ob = high_ob.copy()
    low_ob.data = high_ob.data.copy()
    low_ob.name = args.name
    low_ob.data.name = f"{args.name}_Mesh"
    bpy.context.collection.objects.link(low_ob)
    bpy.ops.object.select_all(action="DESELECT")
    low_ob.select_set(True)
    bpy.context.view_layer.objects.active = low_ob

    low_ob.data.calc_loop_triangles()
    high_tris = len(low_ob.data.loop_triangles)
    decimated = False
    if high_tris > args.target_tris:
        ratio = max(0.005, min(0.99, args.target_tris / max(1, high_tris)))
        mod = low_ob.modifiers.new("Decimate", type="DECIMATE")
        mod.decimate_type = "COLLAPSE"
        mod.ratio = ratio
        mod.use_collapse_triangulate = True
        bpy.ops.object.modifier_apply(modifier=mod.name)
        decimated = True

    while len(low_ob.data.uv_layers) > 0:
        low_ob.data.uv_layers.remove(low_ob.data.uv_layers[0])
    low_ob.data.uv_layers.new(name="UVMap")
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.006, correct_aspect=True, scale_to_bounds=False)
    bpy.ops.uv.pack_islands(margin=0.006)
    bpy.ops.object.mode_set(mode="OBJECT")
    low_ob.data.validate(verbose=False)

    # Exact UV occupancy & overlap mask from actual low-poly UV triangles (NOT alpha!)
    uv_mask, uv_counts, uv_layout_rgb = rasterize_uv_occupancy(low_ob.data, args.tex_res)
    uv_occupied_px = int(uv_mask.sum())
    uv_overlap_px = int((uv_counts > 1).sum())
    uv_coverage_ratio = uv_occupied_px / float(args.tex_res * args.tex_res)
    uv_overlap_ratio = uv_overlap_px / float(max(1, uv_occupied_px))

    # Cycles High-to-Low 2K PBR 6-map bake (all materials supported!)
    scene = bpy.context.scene
    active_device = setup_cycles(scene, args.device, samples=args.bake_samples, denoise=False)
    scene.render.bake.use_selected_to_active = True
    scene.render.bake.use_cage = False
    scene.render.bake.cage_extrusion = max_dim * args.cage_ratio
    scene.render.bake.max_ray_distance = max_dim * args.cage_ratio * 3.0
    scene.render.bake.margin = 0
    scene.render.bake.use_clear = True

    bake_mat = bpy.data.materials.new("M_BakeTarget")
    nt_l = bake_mat.node_tree
    tex_node = nt_l.nodes.new("ShaderNodeTexImage")
    low_ob.data.materials.clear()
    low_ob.data.materials.append(bake_mat)

    def run_bake(img_name: str, bake_type: str, cs: str = "Non-Color") -> np.ndarray:
        im = bpy.data.images.new(img_name, width=args.tex_res, height=args.tex_res, alpha=True, float_buffer=True)
        im.colorspace_settings.name = cs
        tex_node.image = im
        nt_l.nodes.active = tex_node
        bpy.ops.object.select_all(action="DESELECT")
        high_ob.select_set(True)
        low_ob.select_set(True)
        bpy.context.view_layer.objects.active = low_ob
        bpy.ops.object.bake(type=bake_type)
        buf = np.empty(args.tex_res * args.tex_res * 4, dtype=np.float32)
        im.pixels.foreach_get(buf)
        arr = buf.reshape((args.tex_res, args.tex_res, 4))[::-1, :, :].copy()
        bpy.data.images.remove(im)
        return arr

    def bake_bsdf_input_all_mats(inp: str, is_color: bool) -> np.ndarray:
        restorers: list[tuple[bpy.types.NodeTree, bpy.types.NodeSocket, Any, bpy.types.Node]] = []
        try:
            for mat in high_ob.data.materials:
                if mat is None or mat.node_tree is None:
                    continue
                nt = mat.node_tree
                hout = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
                hbsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
                if hout is None or hbsdf is None or inp not in hbsdf.inputs:
                    continue
                orig_sock = hout.inputs["Surface"].links[0].from_socket if hout.inputs["Surface"].is_linked else None
                emit = nt.nodes.new("ShaderNodeEmission")
                sock = hbsdf.inputs[inp]
                if sock.is_linked:
                    nt.links.new(sock.links[0].from_socket, emit.inputs["Color"])
                elif is_color:
                    emit.inputs["Color"].default_value = tuple(sock.default_value)
                else:
                    v = float(sock.default_value)
                    emit.inputs["Color"].default_value = (v, v, v, 1.0)
                nt.links.new(emit.outputs["Emission"], hout.inputs["Surface"])
                restorers.append((nt, hout.inputs["Surface"], orig_sock, emit))
            return run_bake(f"Bake_{inp}", "EMIT", cs="Linear Rec.709" if is_color else "Non-Color")
        finally:
            for nt, surf_in, orig_sock, emit in restorers:
                if orig_sock is not None:
                    nt.links.new(orig_sock, surf_in)
                nt.nodes.remove(emit)

    alb_lin = bake_bsdf_input_all_mats("Base Color", True)
    met_raw = bake_bsdf_input_all_mats("Metallic", False)
    rgh_raw = bake_bsdf_input_all_mats("Roughness", False)

    scene.render.bake.normal_space = "TANGENT"
    scene.render.bake.normal_r = "POS_X"
    scene.render.bake.normal_g = "NEG_Y" if args.normal_format == "directx" else "POS_Y"
    scene.render.bake.normal_b = "POS_Z"
    nrm_raw = run_bake("Bake_Normal", "NORMAL")

    scene.cycles.samples = max(args.bake_samples, 24)
    ao_raw = run_bake("Bake_AO", "AO")

    # Bake ray-hit & error detection against exact UV occupancy mask
    bake_hit_mask = (alb_lin[:, :, 3] > 0.5) & (nrm_raw[:, :, 3] > 0.5)
    valid_bake_mask = uv_mask & bake_hit_mask
    missed_mask = uv_mask & (~bake_hit_mask)
    bake_miss_px = int(missed_mask.sum())
    bake_miss_ratio = bake_miss_px / float(max(1, uv_occupied_px))

    def lin_to_srgb(x: np.ndarray) -> np.ndarray:
        x = np.clip(x, 0.0, 1.0)
        return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1.0 / 2.4) - 0.055)

    # Pad from valid hit pixels inside true UV mask (heals tiny ray-miss pinholes cleanly too)
    pad_seed = valid_bake_mask if valid_bake_mask.any() else uv_mask
    alb_pad = dilate_uv_padding_fast(lin_to_srgb(alb_lin[:, :, :3]), pad_seed, args.padding_passes)
    met_pad = dilate_uv_padding_fast(np.clip(met_raw[:, :, :3], 0.0, 1.0), pad_seed, args.padding_passes)
    rgh_pad = dilate_uv_padding_fast(np.clip(rgh_raw[:, :, :3], 0.0, 1.0), pad_seed, args.padding_passes)
    nrm_pad = dilate_uv_padding_fast(
        np.clip(nrm_raw[:, :, :3], 0.0, 1.0), pad_seed, args.padding_passes, fallback_fill=(0.5, 0.5, 1.0)
    )
    ao_pad = dilate_uv_padding_fast(np.clip(ao_raw[:, :, :3], 0.0, 1.0), pad_seed, args.padding_passes)

    if args.coat_mode == "none":
        coat_pad = np.zeros_like(met_pad)
    elif args.coat_mode == "constant":
        coat_pad = np.full_like(met_pad, max(0.0, min(1.0, args.coat_value)))
    else:
        coat_pad = np.clip((met_pad - 0.4) * 0.4, 0.0, 0.25)

    ms_rgba = np.zeros((args.tex_res, args.tex_res, 4), dtype=np.float32)
    ms_rgba[:, :, :3] = met_pad[:, :, :1]
    ms_rgba[:, :, 3] = 1.0 - rgh_pad[:, :, 0]

    to_u8 = lambda x: np.clip(np.rint(x * 255.0), 0, 255).astype(np.uint8)
    tex_paths = {
        "Albedo": tex_dir / f"T_{args.name}_Albedo.png",
        "Normal": tex_dir / f"T_{args.name}_Normal.png",
        "MetallicSmoothness": tex_dir / f"T_{args.name}_MetallicSmoothness.png",
        "AO": tex_dir / f"T_{args.name}_AO.png",
        "Roughness": tex_dir / f"T_{args.name}_Roughness.png",
        "CoatMask": tex_dir / f"T_{args.name}_CoatMask.png",
    }
    write_png(tex_paths["Albedo"], to_u8(alb_pad))
    write_png(tex_paths["Normal"], to_u8(nrm_pad))
    write_png(tex_paths["MetallicSmoothness"], to_u8(ms_rgba))
    write_png(tex_paths["AO"], to_u8(ao_pad))
    write_png(tex_paths["Roughness"], to_u8(rgh_pad))
    write_png(tex_paths["CoatMask"], to_u8(coat_pad))

    # Diagnostic 2D maps in Preview/
    write_png(preview_dir / "uv_layout.png", uv_layout_rgb)
    overlap_vis = np.full((args.tex_res, args.tex_res, 3), 24, dtype=np.uint8)
    overlap_vis[uv_counts == 1] = np.array([56, 170, 95], dtype=np.uint8)
    overlap_vis[uv_counts > 1] = np.array([235, 50, 50], dtype=np.uint8)
    write_png(preview_dir / "uv_overlap.png", overlap_vis)

    bake_err_vis = np.full((args.tex_res, args.tex_res, 3), 24, dtype=np.uint8)
    bake_err_vis[valid_bake_mask] = np.array([52, 168, 92], dtype=np.uint8)
    bake_err_vis[missed_mask] = np.array([245, 48, 48], dtype=np.uint8)
    write_png(preview_dir / "bake_error_map.png", bake_err_vis)
    write_png(preview_dir / "normal_visualization.png", to_u8(nrm_pad))

    # Export Static FBX and GLB
    bpy.data.objects.remove(high_ob, do_unlink=True)
    wire_pbr(low_ob, args.name, tex_paths, args.normal_format)

    bpy.ops.object.select_all(action="DESELECT")
    low_ob.select_set(True)
    bpy.context.view_layer.objects.active = low_ob
    static_fbx = models_dir / f"{args.name}_Static.fbx"
    bpy.ops.export_scene.fbx(
        filepath=str(static_fbx),
        use_selection=True,
        apply_unit_scale=True,
        apply_scale_options="FBX_SCALE_ALL",
        bake_space_transform=False,
        axis_forward="-Z",
        axis_up="Y",
        mesh_smooth_type="FACE",
        use_tspace=True,
        path_mode="COPY",
        embed_textures=False,
    )
    glb_out = models_dir / f"{args.name}.glb"
    bpy.ops.export_scene.gltf(filepath=str(glb_out), export_format="GLB", use_selection=True, export_yup=True)

    # 1. Empty-scene DIRECT FBX re-import QA (NO material rebuild!)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(static_fbx))
    bpy.context.view_layer.update()
    fbx_meshes, fbx_direct_info, fbx_bmin, fbx_bmax = inspect_imported_scene()
    cam_o, center, md = setup_qa_studio(bpy.context.scene, fbx_bmin, fbx_bmax, args.device, args.qa_samples, args.qa_res)
    fbx_direct_hero = render_4view_sheet(
        bpy.context.scene, cam_o, center, md, tmp_dir, "fbx_direct", preview_dir / "fbx_direct_import.png"
    )
    render_wireframe_preview(fbx_meshes, bpy.context.scene, cam_o, center, md, preview_dir / "wireframe.png")

    # 2. Reconstructed PBR preview on re-imported FBX (for direct vs reconstructed comparison)
    for m in fbx_meshes:
        wire_pbr(m, args.name, tex_paths, args.normal_format)
    pbr_reconst_hero = render_4view_sheet(
        bpy.context.scene, cam_o, center, md, tmp_dir, "pbr_reconst", preview_dir / "pbr_reconstructed.png"
    )

    # 3. Empty-scene DIRECT GLB re-import QA (NO material rebuild!)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(glb_out))
    bpy.context.view_layer.update()
    _, glb_direct_info, glb_bmin, glb_bmax = inspect_imported_scene()
    cam_o2, center2, md2 = setup_qa_studio(bpy.context.scene, glb_bmin, glb_bmax, args.device, args.qa_samples, args.qa_res)
    glb_direct_hero = render_4view_sheet(
        bpy.context.scene, cam_o2, center2, md2, tmp_dir, "glb_direct", preview_dir / "glb_direct_import.png"
    )

    # Side-by-side comparison: [FBX Direct | GLB Direct | Reconstructed External PBR]
    save_grid([fbx_direct_hero, glb_direct_hero, pbr_reconst_hero], preview_dir / "material_comparison.png", cols=3, rows=1)

    # Evaluate QA pass/warn/fail criteria
    checks: list[dict[str, Any]] = []
    failures: list[str] = []
    warnings: list[str] = []

    def record_check(name: str, passed: bool, detail: str, severity: str = "FAIL") -> None:
        checks.append({"name": name, "passed": passed, "severity": severity, "detail": detail})
        if not passed:
            if severity == "FAIL":
                failures.append(f"{name}: {detail}")
            else:
                warnings.append(f"{name}: {detail}")

    fbx_scale_ok = all(all(abs(v - 1.0) <= 0.01 for v in sc) for sc in fbx_direct_info["scales"])
    record_check("fbx_unit_scale", fbx_scale_ok, f"scales={fbx_direct_info['scales']}")
    record_check("fbx_ground_contact", abs(fbx_direct_info["z_min_m"]) <= 0.015, f"z_min={fbx_direct_info['z_min_m']}m")
    record_check("glb_ground_contact", abs(glb_direct_info["z_min_m"]) <= 0.015, f"z_min={glb_direct_info['z_min_m']}m")
    record_check(
        "triangle_budget",
        fbx_direct_info["triangles"] <= int(args.target_tris * 1.05),
        f"fbx_tris={fbx_direct_info['triangles']}, budget={args.target_tris}",
    )
    dim_diff = max(abs(a - b) for a, b in zip(fbx_direct_info["dimensions_m"], glb_direct_info["dimensions_m"]))
    record_check("fbx_glb_bounds_match", dim_diff <= max(0.01, max_dim * 0.02), f"max_axis_diff={dim_diff:.5f}m")
    record_check("fbx_has_material", len(fbx_direct_info["materials"]) > 0, f"materials={fbx_direct_info['materials']}")
    record_check("glb_has_material", len(glb_direct_info["materials"]) > 0, f"materials={glb_direct_info['materials']}")
    record_check(
        "fbx_no_missing_textures",
        len(fbx_direct_info["missing_image_paths"]) == 0,
        f"missing={fbx_direct_info['missing_image_paths']}",
        severity="WARN",
    )
    record_check(
        "weld_not_overcollapsed",
        weld_collapse_ratio <= args.max_weld_collapse_ratio,
        f"collapse_ratio={weld_collapse_ratio:.3f} (verts {verts_before_weld}->{verts_after_weld})",
    )
    record_check(
        "bake_ray_coverage",
        bake_miss_ratio <= args.max_bake_miss_ratio,
        f"missed_ratio={bake_miss_ratio:.4f} ({bake_miss_px}/{uv_occupied_px} px)",
    )
    record_check(
        "uv_overlap_budget",
        uv_overlap_ratio <= args.max_uv_overlap_ratio,
        f"overlap_ratio={uv_overlap_ratio:.4f} ({uv_overlap_px}/{uv_occupied_px} px)",
        severity="WARN",
    )

    verdict = "FAIL" if failures else ("WARN" if warnings else "PASS")
    report = {
        "verdict": verdict,
        "asset_name": args.name,
        "source_glb": str(glb_path),
        "cycles_device": active_device,
        "normal_format": args.normal_format,
        "coat_mask_strategy": {
            "mode": args.coat_mode,
            "note": "In 'metallic' mode, CoatMask is heuristically derived from Metallic via clamp((metallic - 0.4) * 0.4, 0, 0.25).",
        },
        "source_info": {
            "had_materials": had_source_materials,
            "material_count": source_material_count,
            "high_poly_triangles": high_tris,
            "decimated": decimated,
        },
        "weld_and_repair": {
            "weld_distance_m": round(weld_dist, 6),
            "verts_before": verts_before_weld,
            "verts_after": verts_after_weld,
            "collapse_ratio": round(weld_collapse_ratio, 5),
            "non_manifold_before": nm_before,
            "non_manifold_after": nm_after,
            "pinholes_filled": pinholes_filled,
        },
        "uv_and_bake": {
            "texture_resolution": args.tex_res,
            "uv_coverage_ratio": round(uv_coverage_ratio, 5),
            "uv_overlap_ratio": round(uv_overlap_ratio, 5),
            "bake_miss_ratio": round(bake_miss_ratio, 5),
            "bake_miss_pixels": bake_miss_px,
            "padding_passes": args.padding_passes,
        },
        "fbx_direct_reimport": fbx_direct_info,
        "glb_direct_reimport": glb_direct_info,
        "outputs": {
            "static_fbx": str(static_fbx),
            "glb": str(glb_out),
            "textures": {k: str(v) for k, v in tex_paths.items()},
            "previews": {
                "fbx_direct_import": str(preview_dir / "fbx_direct_import.png"),
                "glb_direct_import": str(preview_dir / "glb_direct_import.png"),
                "pbr_reconstructed": str(preview_dir / "pbr_reconstructed.png"),
                "material_comparison": str(preview_dir / "material_comparison.png"),
                "uv_layout": str(preview_dir / "uv_layout.png"),
                "uv_overlap": str(preview_dir / "uv_overlap.png"),
                "normal_visualization": str(preview_dir / "normal_visualization.png"),
                "wireframe": str(preview_dir / "wireframe.png"),
                "bake_error_map": str(preview_dir / "bake_error_map.png"),
            },
        },
        "checks": checks,
        "failures": failures,
        "warnings": warnings,
    }
    report_path = preview_dir / "reimport_qa_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"QA Report written to {report_path} (verdict={verdict})")
    print("@@JSON@@" + json.dumps({"verdict": verdict, "report": str(report_path), "failures": failures, "warnings": warnings}, ensure_ascii=False))

    if verdict == "FAIL" and not args.no_fail_on_qa:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
