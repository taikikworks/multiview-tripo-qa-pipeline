"""Generic Blender 5.2+ headless post-processor for Tripo3D GLB assets.

Performs:
1. Deterministic orientation (-Y forward, +Z up) and real-world scale normalization (Z_min = 0.000 m)
2. Tripo UV seam split welding (bmesh.ops.remove_doubles) + small pinhole fill
3. Clean COLLAPSE decimation to target triangle budget + single 2K UV atlas
4. High-to-Low Cycles 2K PBR 6-map bake (Albedo, Normal +Y OpenGL, MetallicSmoothness, AO, Roughness, CoatMask)
   with 18-pass NumPy UV island dilation padding and pure-Python PNG writing
5. Export Static FBX + GLB + mandatory empty-scene FBX re-import numeric & Cycles 4-view visual QA

Usage:
  blender -b --factory-startup --python-exit-code 1 -P scripts/blender_postprocess_template.py -- \
    --glb path/to/raw_tripo.glb --out-dir path/to/export --name MyAsset \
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

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Generic Tripo3D -> Game-Ready FBX/GLB + 2K PBR 6-map Blender 5.2+ processor")
    ap.add_argument("--glb", required=True, help="Input raw Tripo3D .glb file")
    ap.add_argument("--out-dir", required=True, help="Output export directory")
    ap.add_argument("--name", default="Asset", help="Base asset name (used for mesh, material, files)")
    ap.add_argument("--target-height", type=float, default=None, help="Normalize Z height to meters (mutually exclusive with --target-length/--target-width)")
    ap.add_argument("--target-length", type=float, default=None, help="Normalize Y depth/length to meters")
    ap.add_argument("--target-width", type=float, default=None, help="Normalize X width to meters")
    ap.add_argument("--rotate-z-deg", type=float, default=-90.0, help="Z rotation in degrees to align Tripo forward (+X) to Unity forward (-Y) (default: -90)")
    ap.add_argument("--target-tris", type=int, default=30000, help="Target triangle count (default: 30000)")
    ap.add_argument("--tex-res", type=int, default=2048, help="Texture atlas resolution (default: 2048)")
    ap.add_argument("--cage-ratio", type=float, default=0.004, help="Bake cage extrusion as fraction of max dimension (default: 0.004)")
    return ap.parse_args(argv)


def write_png(path: Path, arr: np.ndarray) -> None:
    h, w, c = arr.shape
    color_type = 6 if c == 4 else 2
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw.extend(arr[y].tobytes())

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    path.write_bytes(png)


def dilate_uv_padding(img: np.ndarray, mask: np.ndarray, passes: int = 18) -> np.ndarray:
    out = img.copy()
    valid = mask.copy()
    for _ in range(passes):
        if valid.all():
            break
        acc = np.zeros_like(out)
        cnt = np.zeros(valid.shape, dtype=np.float32)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
            sv = np.roll(np.roll(valid, dy, axis=0), dx, axis=1)
            si = np.roll(np.roll(out, dy, axis=0), dx, axis=1)
            if dy == 1:
                sv[0, :] = False
            elif dy == -1:
                sv[-1, :] = False
            if dx == 1:
                sv[:, 0] = False
            elif dx == -1:
                sv[:, -1] = False
            w = sv.astype(np.float32)
            acc += si * w[:, :, None]
            cnt += w
        fill = (~valid) & (cnt > 0)
        out[fill] = acc[fill] / cnt[fill, None]
        valid[fill] = True
    return out


def save_grid(paths: list[Path], out_path: Path, cols: int, rows: int, pad: int = 12) -> None:
    tiles = []
    for p in paths:
        im = bpy.data.images.load(str(p), check_existing=False)
        w, h = im.size
        buf = np.empty(w * h * 4, dtype=np.float32)
        im.pixels.foreach_get(buf)
        rgba = buf.reshape((h, w, 4))[::-1, :, :3]
        tiles.append(np.clip(np.rint(rgba * 255.0), 0, 255).astype(np.uint8))
        bpy.data.images.remove(im)
    th, tw, _ = tiles[0].shape
    cw = cols * tw + (cols + 1) * pad
    ch = rows * th + (rows + 1) * pad
    canvas = np.full((ch, cw, 3), 240, dtype=np.uint8)
    for idx, tile in enumerate(tiles):
        r, c = divmod(idx, cols)
        y0 = pad + r * (th + pad)
        x0 = pad + c * (tw + pad)
        canvas[y0 : y0 + th, x0 : x0 + tw] = tile
    write_png(out_path, canvas)


def setup_cycles(scene: bpy.types.Scene, samples: int = 32, denoise: bool = True) -> None:
    scene.render.engine = "CYCLES"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = denoise
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for dev in ("OPTIX", "CUDA", "METAL"):
            try:
                prefs.compute_device_type = dev
                prefs.get_devices()
                gpus = [d for d in prefs.devices if d.type != "CPU"]
                if gpus:
                    for d in prefs.devices:
                        d.use = (d.type != "CPU")
                    scene.cycles.device = "GPU"
                    return
            except Exception:
                continue
    except Exception:
        pass
    scene.cycles.device = "CPU"


def aim_cam(cam_obj: bpy.types.Object, loc: Vector, target: Vector, up_vec: Vector) -> None:
    fwd = (target - loc).normalized()
    z_axis = -fwd
    x_axis = up_vec.cross(z_axis).normalized()
    y_axis = z_axis.cross(x_axis).normalized()
    cam_obj.matrix_world = Matrix.Translation(loc) @ Matrix((x_axis, y_axis, z_axis)).transposed().to_4x4()


def wire_pbr(obj: bpy.types.Object, name: str, tex_paths: dict[str, Path]) -> None:
    mat = bpy.data.materials.new(f"M_{name}")
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")

    def add_t(path: Path, cs: str):
        n = nt.nodes.new("ShaderNodeTexImage")
        im = bpy.data.images.load(str(path), check_existing=False)
        im.colorspace_settings.name = cs
        n.image = im
        return n

    t_alb = add_t(tex_paths["Albedo"], "sRGB")
    t_nrm = add_t(tex_paths["Normal"], "Non-Color")
    t_ms = add_t(tex_paths["MetallicSmoothness"], "Non-Color")
    t_rgh = add_t(tex_paths["Roughness"], "Non-Color")
    t_ao = add_t(tex_paths["AO"], "Non-Color")
    t_coat = add_t(tex_paths["CoatMask"], "Non-Color")

    mix_ao = nt.nodes.new("ShaderNodeMix")
    mix_ao.data_type = "RGBA"
    mix_ao.blend_type = "MULTIPLY"
    mix_ao.inputs["Factor"].default_value = 0.22
    nt.links.new(t_alb.outputs["Color"], mix_ao.inputs[6])
    nt.links.new(t_ao.outputs["Color"], mix_ao.inputs[7])
    nt.links.new(mix_ao.outputs[2], bsdf.inputs["Base Color"])

    sep = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(t_ms.outputs["Color"], sep.inputs["Color"])
    nt.links.new(sep.outputs["Red"], bsdf.inputs["Metallic"])
    nt.links.new(t_rgh.outputs["Color"], bsdf.inputs["Roughness"])

    nmap = nt.nodes.new("ShaderNodeNormalMap")
    nmap.inputs["Strength"].default_value = 1.0
    nt.links.new(t_nrm.outputs["Color"], nmap.inputs["Color"])
    nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

    if "Coat Weight" in bsdf.inputs:
        nt.links.new(t_coat.outputs["Color"], bsdf.inputs["Coat Weight"])
        bsdf.inputs["Coat Roughness"].default_value = 0.18

    obj.data.materials.clear()
    obj.data.materials.append(mat)


def main() -> int:
    args = parse_args()
    glb_path = Path(args.glb).resolve()
    out_dir = Path(args.out_dir).resolve()
    models_dir = out_dir / "Models"
    tex_dir = out_dir / "Textures"
    preview_dir = out_dir / "Preview"
    tmp_dir = preview_dir / "_tmp_qa"
    for d in (models_dir, tex_dir, preview_dir, tmp_dir):
        d.mkdir(parents=True, exist_ok=True)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(glb_path))
    bpy.context.view_layer.update()

    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    bpy.ops.object.select_all(action="DESELECT")
    for o in meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    high_ob = bpy.context.view_layer.objects.active
    high_ob.name = f"{args.name}_High"

    # Bake existing matrix directly into mesh data & clear extra empties
    mw = high_ob.matrix_world.copy()
    high_ob.parent = None
    high_ob.matrix_world = Matrix.Identity(4)
    high_ob.data.transform(mw)
    for o in list(bpy.context.scene.objects):
        if o != high_ob:
            bpy.data.objects.remove(o, do_unlink=True)

    # Rotate & scale directly on mesh data (selection-independent)
    if abs(args.rotate_z_deg) > 1e-6:
        high_ob.data.transform(Matrix.Rotation(math.radians(args.rotate_z_deg), 4, "Z"))

    pts = [v.co for v in high_ob.data.vertices]
    bmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    bmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    dims = bmax - bmin
    sf = 1.0
    if args.target_height:
        sf = args.target_height / max(dims.z, 1e-6)
    elif args.target_length:
        sf = args.target_length / max(dims.y, 1e-6)
    elif args.target_width:
        sf = args.target_width / max(dims.x, 1e-6)
    if abs(sf - 1.0) > 1e-6:
        high_ob.data.transform(Matrix.Scale(sf, 4))

    pts = [v.co for v in high_ob.data.vertices]
    bmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    bmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    high_ob.data.transform(Matrix.Translation(Vector((-0.5 * (bmin.x + bmax.x), -0.5 * (bmin.y + bmax.y), -bmin.z))))
    high_ob.data.update()

    # Weld Tripo UV seam splits & fill pinholes
    max_dim = max((bmax - bmin).x, (bmax - bmin).y, (bmax - bmin).z)
    bm = bmesh.new()
    bm.from_mesh(high_ob.data)
    nm_before = sum(1 for e in bm.edges if not e.is_manifold)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=max_dim * 0.00025)
    boundary = [e for e in bm.edges if e.is_boundary]
    if boundary:
        bmesh.ops.holes_fill(bm, edges=boundary, sides=16)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    nm_after = sum(1 for e in bm.edges if not e.is_manifold)
    bm.to_mesh(high_ob.data)
    bm.free()
    high_ob.data.validate(verbose=False)
    for p in high_ob.data.polygons:
        p.use_smooth = True
    print(f"Welded high-poly: non-manifold edges {nm_before} -> {nm_after}")

    # Build low-poly welded MikkTSpace mesh
    low_ob = high_ob.copy()
    low_ob.data = high_ob.data.copy()
    low_ob.name = args.name
    low_ob.data.name = f"{args.name}_Mesh"
    bpy.context.collection.objects.link(low_ob)
    bpy.ops.object.select_all(action="DESELECT")
    low_ob.select_set(True)
    bpy.context.view_layer.objects.active = low_ob

    low_ob.data.calc_loop_triangles()
    ratio = max(0.005, min(0.95, args.target_tris / max(1, len(low_ob.data.loop_triangles))))
    mod = low_ob.modifiers.new("Decimate", type="DECIMATE")
    mod.decimate_type = "COLLAPSE"
    mod.ratio = ratio
    mod.use_collapse_triangulate = True
    bpy.ops.object.modifier_apply(modifier=mod.name)

    while len(low_ob.data.uv_layers) > 0:
        low_ob.data.uv_layers.remove(low_ob.data.uv_layers[0])
    low_ob.data.uv_layers.new(name="UVMap")
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.006, correct_aspect=True, scale_to_bounds=False)
    bpy.ops.uv.pack_islands(margin=0.006)
    bpy.ops.object.mode_set(mode="OBJECT")
    low_ob.data.validate(verbose=False)

    # Cycles High-to-Low 2K PBR 6-map bake
    scene = bpy.context.scene
    setup_cycles(scene, samples=16, denoise=False)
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

    hnt = high_ob.data.materials[0].node_tree
    hbsdf = next(n for n in hnt.nodes if n.type == "BSDF_PRINCIPLED")
    hout = next(n for n in hnt.nodes if n.type == "OUTPUT_MATERIAL")
    orig_link = hout.inputs["Surface"].links[0].from_socket

    def bake_bsdf_input(inp: str, is_color: bool) -> np.ndarray:
        emit = hnt.nodes.new("ShaderNodeEmission")
        sock = hbsdf.inputs[inp]
        if sock.is_linked:
            hnt.links.new(sock.links[0].from_socket, emit.inputs["Color"])
        elif is_color:
            emit.inputs["Color"].default_value = tuple(sock.default_value)
        else:
            v = float(sock.default_value)
            emit.inputs["Color"].default_value = (v, v, v, 1.0)
        hnt.links.new(emit.outputs["Emission"], hout.inputs["Surface"])
        arr = run_bake(f"Bake_{inp}", "EMIT", cs="Linear Rec.709" if is_color else "Non-Color")
        hnt.links.new(orig_link, hout.inputs["Surface"])
        hnt.nodes.remove(emit)
        return arr

    alb_lin = bake_bsdf_input("Base Color", True)
    mask = alb_lin[:, :, 3] > 0.5
    met_raw = bake_bsdf_input("Metallic", False)
    rgh_raw = bake_bsdf_input("Roughness", False)
    scene.render.bake.normal_space = "TANGENT"
    scene.render.bake.normal_r = "POS_X"
    scene.render.bake.normal_g = "POS_Y"
    scene.render.bake.normal_b = "POS_Z"
    nrm_raw = run_bake("Bake_Normal", "NORMAL")
    scene.cycles.samples = 24
    ao_raw = run_bake("Bake_AO", "AO")

    def lin_to_srgb(x: np.ndarray) -> np.ndarray:
        x = np.clip(x, 0.0, 1.0)
        return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1.0 / 2.4) - 0.055)

    alb_pad = dilate_uv_padding(lin_to_srgb(alb_lin[:, :, :3]), mask, 18)
    met_pad = dilate_uv_padding(np.clip(met_raw[:, :, :3], 0.0, 1.0), mask, 18)
    rgh_pad = dilate_uv_padding(np.clip(rgh_raw[:, :, :3], 0.0, 1.0), mask, 18)
    nrm_pad = dilate_uv_padding(np.clip(nrm_raw[:, :, :3], 0.0, 1.0), mask, 18)
    ao_pad = dilate_uv_padding(np.clip(ao_raw[:, :, :3], 0.0, 1.0), mask, 18)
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

    bpy.data.objects.remove(high_ob, do_unlink=True)
    wire_pbr(low_ob, args.name, tex_paths)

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

    # Mandatory empty-scene FBX re-import QA
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(static_fbx))
    bpy.context.view_layer.update()
    mesh = next(o for o in bpy.context.scene.objects if o.type == "MESH")
    dg = bpy.context.evaluated_depsgraph_get()
    ev = mesh.evaluated_get(dg)
    me = ev.to_mesh()
    try:
        pts = [ev.matrix_world @ v.co for v in me.vertices]
        bmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
        bmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
        dims = bmax - bmin
        me.calc_loop_triangles()
        tris, verts = len(me.loop_triangles), len(me.vertices)
    finally:
        ev.to_mesh_clear()

    wire_pbr(mesh, args.name, tex_paths)
    scene = bpy.context.scene
    setup_cycles(scene, samples=48, denoise=True)
    scene.render.resolution_x = scene.render.resolution_y = 768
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
    bg.inputs["Strength"].default_value = 0.45

    center = (bmin + bmax) * 0.5
    md = max(dims.x, dims.y, dims.z, 0.05)
    for lname, dvec, e_mul in [("Key", (1.2, -1.4, 1.5), 140.0), ("Fill", (-1.5, -1.0, 1.1), 75.0), ("Rim", (-0.5, 1.5, 1.3), 95.0)]:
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

    pbr_paths = []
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
        out_p = tmp_dir / f"pbr_{vn}.png"
        scene.render.filepath = str(out_p)
        bpy.ops.render.render(write_still=True)
        pbr_paths.append(out_p)
    pbr_sheet = preview_dir / "pbr_4view_sheet.png"
    save_grid(pbr_paths, pbr_sheet, cols=2, rows=2)

    print("@@JSON@@" + json.dumps({
        "mesh_scale": [round(s, 5) for s in mesh.scale],
        "dimensions_m": [round(v, 5) for v in dims],
        "z_min_m": round(bmin.z, 6),
        "vertices": verts,
        "triangles": tris,
        "static_fbx": str(static_fbx),
        "glb": str(glb_out),
        "pbr_sheet": str(pbr_sheet),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
