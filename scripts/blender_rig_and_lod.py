"""Blender 5.2+ Reusable Auto-Rigging, Pose QA, LOD0-LOD3 Chain & Collision Generator.

Features:
- Rig templates: humanoid (18 bones), quadruped (21 bones), mechanical (4 bones), or none
- Bounding-box-fitted armature placement + guaranteed 0 unassigned vertices + max-4 bone weight limit & normalization
- Action pose deformation test with Rest vs Action volume-preservation delta (%) and side-by-side Preview/pose_compare_sheet.png
- Automatic LOD0 / LOD1 (50%) / LOD2 (25%) / LOD3 (10%) generation with silhouette IoU tracking
- Automatic convex hull collision proxy (UCX_<Name>.fbx/.glb)
- Optional Unreal ORM texture packing from existing AO/Roughness/Metallic maps
- Structured Preview/rig_lod_qa_report.json with PASS/WARN/FAIL verdict

Usage:
  blender -b --factory-startup --python-exit-code 1 -P scripts/blender_rig_and_lod.py -- \
    --model path/to/asset.glb --out-dir path/to/out --name MyAsset \
    --rig-template humanoid --generate-lods --generate-collision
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
from mathutils import Euler, Matrix, Vector


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Blender 5.2+ Auto-Rigging, LOD0-LOD3 & Collision Generator")
    ap.add_argument("--model", required=True, help="Input .glb, .fbx, or .obj mesh")
    ap.add_argument("--out-dir", required=True, help="Output directory")
    ap.add_argument("--name", default="Asset", help="Asset name")
    ap.add_argument("--rig-template", choices=["none", "humanoid", "quadruped", "mechanical"], default="humanoid")
    ap.add_argument("--max-influences", type=int, default=4, help="Max bone weights per vertex (default: 4)")
    ap.add_argument("--generate-lods", action="store_true", help="Generate LOD0, LOD1 (50%), LOD2 (25%), LOD3 (10%)")
    ap.add_argument("--generate-collision", action="store_true", help="Generate convex hull collision proxy UCX_<Name>")
    ap.add_argument("--textures-dir", help="Optional Textures/ directory for Unreal ORM packing")
    ap.add_argument("--pack-orm", action="store_true", help="Pack Unreal ORM (R=AO, G=Roughness, B=Metallic) from --textures-dir")
    ap.add_argument("--qa-res", type=int, default=512, help="Pose comparison render resolution (default: 512)")
    ap.add_argument("--qa-samples", type=int, default=16, help="Cycles samples for pose preview (default: 16)")
    return ap.parse_args(argv)


def write_png(path: Path, arr: np.ndarray) -> None:
    arr = np.ascontiguousarray(arr, dtype=np.uint8)
    h, w, c = arr.shape
    color_type = 6 if c == 4 else 2
    stride = w * c + 1
    raw = bytearray(stride * h)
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
        return np.clip(np.rint(buf.reshape((h, w, 4))[::-1, :, :3] * 255.0), 0, 255).astype(np.uint8)
    finally:
        bpy.data.images.remove(im)


def save_side_by_side(p1: Path, p2: Path, out_path: Path, pad: int = 12) -> None:
    a, b = load_rgb_u8(p1), load_rgb_u8(p2)
    h, w, _ = a.shape
    canvas = np.full((h + 2 * pad, 2 * w + 3 * pad, 3), 238, dtype=np.uint8)
    canvas[pad : pad + h, pad : pad + w] = a
    canvas[pad : pad + h, 2 * pad + w : 2 * pad + 2 * w] = b[:h, :w]
    write_png(out_path, canvas)


def _norm_pt(bmin: Vector, dims: Vector, nx: float, ny: float, nz: float) -> Vector:
    return Vector((bmin.x + dims.x * nx, bmin.y + dims.y * ny, bmin.z + dims.z * nz))


def build_rig_spec(template: str, bmin: Vector, bmax: Vector) -> tuple[list[tuple[str, str | None, Vector, Vector]], dict[str, tuple[float, float, float]]]:
    dims = bmax - bmin
    p = lambda nx, ny, nz: _norm_pt(bmin, dims, nx, ny, nz)

    if template == "humanoid":
        bones = [
            ("Root", None, p(0.5, 0.5, 0.0), p(0.5, 0.5, 0.12)),
            ("Pelvis", "Root", p(0.5, 0.5, 0.48), p(0.5, 0.5, 0.56)),
            ("Spine", "Pelvis", p(0.5, 0.5, 0.56), p(0.5, 0.5, 0.68)),
            ("Chest", "Spine", p(0.5, 0.5, 0.68), p(0.5, 0.5, 0.80)),
            ("Neck", "Chest", p(0.5, 0.5, 0.80), p(0.5, 0.5, 0.86)),
            ("Head", "Neck", p(0.5, 0.5, 0.86), p(0.5, 0.5, 0.99)),
            ("UpperArm.L", "Chest", p(0.65, 0.5, 0.78), p(0.80, 0.5, 0.64)),
            ("Forearm.L", "UpperArm.L", p(0.80, 0.5, 0.64), p(0.90, 0.48, 0.50)),
            ("Hand.L", "Forearm.L", p(0.90, 0.48, 0.50), p(0.96, 0.47, 0.44)),
            ("UpperArm.R", "Chest", p(0.35, 0.5, 0.78), p(0.20, 0.5, 0.64)),
            ("Forearm.R", "UpperArm.R", p(0.20, 0.5, 0.64), p(0.10, 0.48, 0.50)),
            ("Hand.R", "Forearm.R", p(0.10, 0.48, 0.50), p(0.04, 0.47, 0.44)),
            ("Thigh.L", "Pelvis", p(0.58, 0.5, 0.48), p(0.60, 0.5, 0.26)),
            ("Shin.L", "Thigh.L", p(0.60, 0.5, 0.26), p(0.60, 0.52, 0.06)),
            ("Foot.L", "Shin.L", p(0.60, 0.52, 0.06), p(0.60, 0.35, 0.01)),
            ("Thigh.R", "Pelvis", p(0.42, 0.5, 0.48), p(0.40, 0.5, 0.26)),
            ("Shin.R", "Thigh.R", p(0.40, 0.5, 0.26), p(0.40, 0.52, 0.06)),
            ("Foot.R", "Shin.R", p(0.40, 0.52, 0.06), p(0.40, 0.35, 0.01)),
        ]
        pose = {
            "UpperArm.L": (0.0, 0.0, -25.0),
            "Forearm.L": (25.0, 0.0, 0.0),
            "UpperArm.R": (0.0, 0.0, 20.0),
            "Head": (0.0, 0.0, 14.0),
            "Spine": (6.0, 0.0, -6.0),
        }
        return bones, pose

    if template == "quadruped":
        bones = [
            ("Root", None, p(0.5, 0.5, 0.0), p(0.5, 0.5, 0.12)),
            ("Pelvis", "Root", p(0.5, 0.65, 0.58), p(0.5, 0.55, 0.60)),
            ("Spine1", "Pelvis", p(0.5, 0.55, 0.60), p(0.5, 0.42, 0.62)),
            ("Spine2", "Spine1", p(0.5, 0.42, 0.62), p(0.5, 0.30, 0.62)),
            ("Neck", "Spine2", p(0.5, 0.30, 0.62), p(0.5, 0.20, 0.64)),
            ("Head", "Neck", p(0.5, 0.20, 0.64), p(0.5, 0.04, 0.62)),
            ("Tail1", "Pelvis", p(0.5, 0.68, 0.56), p(0.5, 0.78, 0.50)),
            ("Tail2", "Tail1", p(0.5, 0.78, 0.50), p(0.5, 0.89, 0.42)),
            ("Tail3", "Tail2", p(0.5, 0.89, 0.42), p(0.5, 0.99, 0.35)),
            ("ForeUpper.L", "Spine2", p(0.66, 0.34, 0.54), p(0.68, 0.34, 0.30)),
            ("ForeLower.L", "ForeUpper.L", p(0.68, 0.34, 0.30), p(0.68, 0.32, 0.10)),
            ("ForeFoot.L", "ForeLower.L", p(0.68, 0.32, 0.10), p(0.68, 0.26, 0.01)),
            ("ForeUpper.R", "Spine2", p(0.34, 0.34, 0.54), p(0.32, 0.34, 0.30)),
            ("ForeLower.R", "ForeUpper.R", p(0.32, 0.34, 0.30), p(0.32, 0.32, 0.10)),
            ("ForeFoot.R", "ForeLower.R", p(0.32, 0.32, 0.10), p(0.32, 0.26, 0.01)),
            ("HindUpper.L", "Pelvis", p(0.66, 0.64, 0.56), p(0.68, 0.66, 0.30)),
            ("HindLower.L", "HindUpper.L", p(0.68, 0.66, 0.30), p(0.68, 0.66, 0.10)),
            ("HindFoot.L", "HindLower.L", p(0.68, 0.66, 0.10), p(0.68, 0.60, 0.01)),
            ("HindUpper.R", "Pelvis", p(0.34, 0.64, 0.56), p(0.32, 0.66, 0.30)),
            ("HindLower.R", "HindUpper.R", p(0.32, 0.66, 0.30), p(0.32, 0.66, 0.10)),
            ("HindFoot.R", "HindLower.R", p(0.32, 0.66, 0.10), p(0.32, 0.60, 0.01)),
        ]
        pose = {
            "Neck": (0.0, 0.0, 12.0),
            "Head": (8.0, 0.0, 10.0),
            "Tail1": (0.0, 0.0, -14.0),
            "Tail2": (0.0, 0.0, -18.0),
        }
        return bones, pose

    # mechanical (4 bones)
    bones = [
        ("Root", None, p(0.5, 0.5, 0.0), p(0.5, 0.5, 0.12)),
        ("Body", "Root", p(0.5, 0.5, 0.12), p(0.5, 0.5, 0.55)),
        ("ActuatorUpper", "Body", p(0.5, 0.5, 0.55), p(0.5, 0.5, 0.96)),
        ("ActuatorFront", "Body", p(0.5, 0.35, 0.50), p(0.5, 0.08, 0.50)),
    ]
    pose = {"ActuatorUpper": (0.0, 0.0, 18.0), "ActuatorFront": (10.0, 0.0, 0.0)}
    return bones, pose


def _point_to_segment_dist(pt: Vector, a: Vector, b: Vector) -> float:
    ab = b - a
    ab_len2 = ab.length_squared
    if ab_len2 < 1e-12:
        return (pt - a).length
    t = max(0.0, min(1.0, (pt - a).dot(ab) / ab_len2))
    proj = a + ab * t
    return (pt - proj).length


def assign_robust_weights(
    mesh_ob: bpy.types.Object,
    arm_ob: bpy.types.Object,
    max_influences: int = 4,
) -> dict[str, Any]:
    """Guaranteed 0-unassigned-vertex inverse-distance bone skinning with strict influence cap & normalization."""
    mesh_ob.vertex_groups.clear()
    deform_bones = [b for b in arm_ob.data.bones if b.name != "Root"]
    if not deform_bones:
        deform_bones = list(arm_ob.data.bones)

    vgroups = {b.name: mesh_ob.vertex_groups.new(name=b.name) for b in arm_ob.data.bones}
    segs = [(b.name, b.head_local.copy(), b.tail_local.copy()) for b in deform_bones]

    # Sharp falloff exponent for clean anatomical locality
    for v in mesh_ob.data.vertices:
        co = v.co
        scored = []
        for bname, head, tail in segs:
            d = _point_to_segment_dist(co, head, tail)
            w = 1.0 / ((d + 0.025) ** 4.0)
            scored.append((w, bname))
        scored.sort(reverse=True)
        top = scored[:max_influences]
        total = sum(w for w, _ in top)
        for w, bname in top:
            vgroups[bname].add([v.index], w / max(total, 1e-12), "REPLACE")

    # Parent mesh to armature with Armature modifier
    mod = mesh_ob.modifiers.new("Armature", type="ARMATURE")
    mod.object = arm_ob
    mesh_ob.parent = arm_ob

    # Audit vertex weights
    unassigned = 0
    over_limit = 0
    max_weight_err = 0.0
    for v in mesh_ob.data.vertices:
        gs = [g for g in v.groups if g.weight > 1e-6]
        if not gs:
            unassigned += 1
        if len(gs) > max_influences:
            over_limit += 1
        s = sum(g.weight for g in gs)
        max_weight_err = max(max_weight_err, abs(1.0 - s))

    return {
        "bone_count": len(arm_ob.data.bones),
        "unassigned_vertices": unassigned,
        "vertices_over_influence_cap": over_limit,
        "max_weight_normalization_error": round(max_weight_err, 6),
    }


def evaluated_volume(ob: bpy.types.Object) -> float:
    dg = bpy.context.evaluated_depsgraph_get()
    ev = ob.evaluated_get(dg)
    me = ev.to_mesh()
    bm = bmesh.new()
    try:
        bm.from_mesh(me)
        return abs(bm.calc_volume(signed=True))
    finally:
        bm.free()
        ev.to_mesh_clear()


def _mesh_silhouette_iou(verts_a: np.ndarray, tris_a: np.ndarray, verts_b: np.ndarray, tris_b: np.ndarray, res: int = 128) -> float:
    bmin = np.minimum(verts_a.min(axis=0), verts_b.min(axis=0))
    bmax = np.maximum(verts_a.max(axis=0), verts_b.max(axis=0))

    def rast(verts: np.ndarray, tris: np.ndarray, ax: tuple[int, int]) -> np.ndarray:
        mask = np.zeros((res, res), dtype=bool)
        au, av = ax
        span = float(max(bmax[au] - bmin[au], bmax[av] - bmin[av], 1e-6))
        scale = (res - 1) / (span * 1.1)
        u0m, v0m = float(bmin[au]) - span * 0.05, float(bmin[av]) - span * 0.05
        p0, p1, p2 = verts[tris[:, 0]], verts[tris[:, 1]], verts[tris[:, 2]]
        u0, v0 = (p0[:, au] - u0m) * scale, (p0[:, av] - v0m) * scale
        u1, v1 = (p1[:, au] - u0m) * scale, (p1[:, av] - v0m) * scale
        u2, v2 = (p2[:, au] - u0m) * scale, (p2[:, av] - v0m) * scale
        for i in range(len(tris)):
            x0, y0, x1, y1, x2, y2 = u0[i], v0[i], u1[i], v1[i], u2[i], v2[i]
            mx0, mx1 = max(0, int(math.floor(min(x0, x1, x2)))), min(res - 1, int(math.ceil(max(x0, x1, x2))))
            my0, my1 = max(0, int(math.floor(min(y0, y1, y2)))), min(res - 1, int(math.ceil(max(y0, y1, y2))))
            if mx1 < mx0 or my1 < my0:
                continue
            denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
            if abs(denom) < 1e-10:
                continue
            xs = np.arange(mx0, mx1 + 1, dtype=np.float32)[None, :] + 0.5
            ys = np.arange(my0, my1 + 1, dtype=np.float32)[:, None] + 0.5
            w0 = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / denom
            w1 = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / denom
            w2 = 1.0 - w0 - w1
            mask[my0 : my1 + 1, mx0 : mx1 + 1] |= (w0 >= -1e-3) & (w1 >= -1e-3) & (w2 >= -1e-3)
        return mask

    ious = []
    for ax in ((0, 2), (1, 2), (0, 1)):
        ma, mb = rast(verts_a, tris_a, ax), rast(verts_b, tris_b, ax)
        u = int(np.logical_or(ma, mb).sum())
        ious.append(int(np.logical_and(ma, mb).sum()) / u if u > 0 else 1.0)
    return round(min(ious), 5)


def extract_np_mesh(ob: bpy.types.Object) -> tuple[np.ndarray, np.ndarray]:
    ob.data.calc_loop_triangles()
    verts = np.array([v.co[:] for v in ob.data.vertices], dtype=np.float64)
    tris = np.array([t.vertices[:] for t in ob.data.loop_triangles], dtype=np.int64)
    return verts, tris


def pack_unreal_orm(tex_dir: Path, asset_name: str) -> Path | None:
    ao_p = next((p for p in tex_dir.glob("*AO*.png")), None)
    rgh_p = next((p for p in tex_dir.glob("*Roughness*.png")), None)
    ms_p = next((p for p in tex_dir.glob("*Metallic*.png")), None)
    if not (ao_p and rgh_p and ms_p):
        return None
    ao = load_rgb_u8(ao_p)[:, :, 0]
    rgh = load_rgb_u8(rgh_p)[:, :, 0]
    met = load_rgb_u8(ms_p)[:, :, 0]
    orm = np.stack([ao, rgh, met], axis=2)
    out_p = tex_dir / f"T_{asset_name}_ORM.png"
    write_png(out_p, orm)
    return out_p


def setup_pose_studio(scene: bpy.types.Scene, bmin: Vector, bmax: Vector, res: int, samples: int) -> bpy.types.Object:
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.cycles.use_denoising = True
    scene.render.resolution_x = scene.render.resolution_y = res
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    world = bpy.data.worlds.new("PoseWorld")
    scene.world = world
    bg = next(n for n in world.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs["Color"].default_value = (0.76, 0.78, 0.80, 1.0)
    bg.inputs["Strength"].default_value = 0.50

    dims = bmax - bmin
    center = (bmin + bmax) * 0.5
    md = max(dims.x, dims.y, dims.z, 0.1)
    ld = bpy.data.lights.new("Key", type="AREA")
    ld.size = md * 1.4
    ld.energy = 160.0 * (md ** 2)
    lo = bpy.data.objects.new("Key", ld)
    bpy.context.collection.objects.link(lo)
    lo.location = center + Vector((1.2, -1.5, 1.4)) * md
    lo.rotation_euler = (center - lo.location).to_track_quat("-Z", "Y").to_euler()

    cam_d = bpy.data.cameras.new("PoseCam")
    cam_d.lens = 55.0
    cam_o = bpy.data.objects.new("PoseCam", cam_d)
    bpy.context.collection.objects.link(cam_o)
    cam_o.location = center + Vector((0.65, -1.0, 0.25)).normalized() * (md * 1.95)
    cam_o.rotation_euler = (center - cam_o.location).to_track_quat("-Z", "Y").to_euler()
    scene.camera = cam_o
    return cam_o


def main() -> int:
    args = parse_args()
    model_path = Path(args.model).resolve()
    out_dir = Path(args.out_dir).resolve()
    models_dir = out_dir / "Models"
    preview_dir = out_dir / "Preview"
    tmp_dir = out_dir / "_tmp_rig"
    for d in (models_dir, preview_dir, tmp_dir):
        d.mkdir(parents=True, exist_ok=True)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    ext = model_path.suffix.lower()
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=str(model_path))
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(model_path))
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=str(model_path))
    else:
        raise RuntimeError(f"Unsupported model extension: {ext}")

    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        raise RuntimeError(f"No MESH imported from {model_path}")
    bpy.ops.object.select_all(action="DESELECT")
    for m in meshes:
        m.data.transform(m.matrix_world.copy())
        m.matrix_world = Matrix.Identity(4)
        m.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    ob = bpy.context.view_layer.objects.active
    ob.name = args.name
    for o in list(bpy.context.scene.objects):
        if o != ob:
            bpy.data.objects.remove(o, do_unlink=True)

    pts = [v.co for v in ob.data.vertices]
    bmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    bmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))

    report: dict[str, Any] = {
        "asset_name": args.name,
        "source_model": str(model_path),
        "rig_template": args.rig_template,
        "lods": [],
        "collision": None,
        "rigging": None,
        "orm_texture": None,
        "failures": [],
        "warnings": [],
    }

    # 1. Optional LOD0-LOD3 chain generation (from clean static mesh before rigging)
    if args.generate_lods:
        v0, t0 = extract_np_mesh(ob)
        for idx, ratio in enumerate((1.0, 0.50, 0.25, 0.10)):
            lod_ob = ob.copy()
            lod_ob.data = ob.data.copy()
            lod_ob.name = f"{args.name}_LOD{idx}"
            bpy.context.collection.objects.link(lod_ob)
            bpy.ops.object.select_all(action="DESELECT")
            lod_ob.select_set(True)
            bpy.context.view_layer.objects.active = lod_ob
            if ratio < 1.0:
                mod = lod_ob.modifiers.new("DecimateLOD", type="DECIMATE")
                mod.decimate_type = "COLLAPSE"
                mod.ratio = ratio
                mod.use_collapse_triangulate = True
                bpy.ops.object.modifier_apply(modifier=mod.name)
            vl, tl = extract_np_mesh(lod_ob)
            sil_iou = 1.0 if idx == 0 else _mesh_silhouette_iou(v0, t0, vl, tl)
            lod_glb = models_dir / f"{args.name}_LOD{idx}.glb"
            bpy.ops.export_scene.gltf(filepath=str(lod_glb), export_format="GLB", use_selection=True, export_yup=True)
            report["lods"].append(
                {
                    "level": f"LOD{idx}",
                    "target_ratio": ratio,
                    "triangles": int(len(tl)),
                    "silhouette_min_iou": sil_iou,
                    "glb": str(lod_glb),
                }
            )
            bpy.data.objects.remove(lod_ob, do_unlink=True)

    # 2. Optional Convex Hull Collision Proxy (UCX_<Name>)
    if args.generate_collision:
        col_me = bpy.data.meshes.new(f"UCX_{args.name}_Mesh")
        bm = bmesh.new()
        bm.from_mesh(ob.data)
        res = bmesh.ops.convex_hull(bm, input=bm.verts[:])
        hull_geom = set(res["geom"])
        for f in list(bm.faces):
            if f not in hull_geom:
                bm.faces.remove(f)
        for v in list(bm.verts):
            if len(v.link_faces) == 0:
                bm.verts.remove(v)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        bm.to_mesh(col_me)
        bm.free()
        col_ob = bpy.data.objects.new(f"UCX_{args.name}", col_me)
        bpy.context.collection.objects.link(col_ob)
        bpy.ops.object.select_all(action="DESELECT")
        col_ob.select_set(True)
        bpy.context.view_layer.objects.active = col_ob
        col_me.calc_loop_triangles()
        col_fbx = models_dir / f"UCX_{args.name}.fbx"
        bpy.ops.export_scene.fbx(filepath=str(col_fbx), use_selection=True, axis_forward="-Z", axis_up="Y")
        report["collision"] = {
            "name": col_ob.name,
            "triangles": len(col_me.loop_triangles),
            "fbx": str(col_fbx),
        }
        bpy.data.objects.remove(col_ob, do_unlink=True)

    # 3. Optional Auto-Rigging + Action Pose Volume QA
    if args.rig_template != "none":
        bones_spec, action_pose = build_rig_spec(args.rig_template, bmin, bmax)
        arm_data = bpy.data.armatures.new(f"{args.name}_Armature")
        arm_ob = bpy.data.objects.new(f"{args.name}_Rig", arm_data)
        bpy.context.collection.objects.link(arm_ob)
        bpy.ops.object.select_all(action="DESELECT")
        arm_ob.select_set(True)
        bpy.context.view_layer.objects.active = arm_ob
        bpy.ops.object.mode_set(mode="EDIT")
        created: dict[str, bpy.types.EditBone] = {}
        for bname, parent_name, head, tail in bones_spec:
            eb = arm_data.edit_bones.new(bname)
            eb.head = head
            eb.tail = tail if (tail - head).length > 1e-4 else head + Vector((0, 0, 0.05))
            if parent_name and parent_name in created:
                eb.parent = created[parent_name]
            created[bname] = eb
        bpy.ops.object.mode_set(mode="OBJECT")

        weight_stats = assign_robust_weights(ob, arm_ob, max_influences=args.max_influences)

        # Export Rigged FBX in clean Rest Pose
        bpy.ops.object.select_all(action="DESELECT")
        arm_ob.select_set(True)
        ob.select_set(True)
        bpy.context.view_layer.objects.active = arm_ob
        rigged_fbx = models_dir / f"{args.name}_Rigged.fbx"
        bpy.ops.export_scene.fbx(
            filepath=str(rigged_fbx),
            use_selection=True,
            object_types={"ARMATURE", "MESH"},
            add_leaf_bones=False,
            axis_forward="-Z",
            axis_up="Y",
            mesh_smooth_type="FACE",
            use_tspace=True,
        )

        # Render Rest vs Action Pose + measure deformation volume preservation
        setup_pose_studio(bpy.context.scene, bmin, bmax, args.qa_res, args.qa_samples)
        vol_rest = evaluated_volume(ob)
        rest_img = tmp_dir / "pose_rest.png"
        bpy.context.scene.render.filepath = str(rest_img)
        bpy.ops.render.render(write_still=True)

        for bname, degs in action_pose.items():
            pb = arm_ob.pose.bones.get(bname)
            if pb is not None:
                pb.rotation_mode = "XYZ"
                pb.rotation_euler = Euler(tuple(math.radians(d) for d in degs), "XYZ")
        bpy.context.view_layer.update()

        vol_pose = evaluated_volume(ob)
        vol_delta_pct = ((vol_pose - vol_rest) / max(vol_rest, 1e-8)) * 100.0
        pose_img = tmp_dir / "pose_action.png"
        bpy.context.scene.render.filepath = str(pose_img)
        bpy.ops.render.render(write_still=True)

        pose_sheet = preview_dir / "pose_compare_sheet.png"
        save_side_by_side(rest_img, pose_img, pose_sheet)

        if weight_stats["unassigned_vertices"] > 0:
            report["failures"].append(f"unassigned_vertices={weight_stats['unassigned_vertices']}")
        if weight_stats["vertices_over_influence_cap"] > 0:
            report["failures"].append(f"vertices_over_influence_cap={weight_stats['vertices_over_influence_cap']}")
        if abs(vol_delta_pct) > 12.0:
            report["warnings"].append(f"large pose volume delta ({vol_delta_pct:+.2f}%)")

        report["rigging"] = {
            **weight_stats,
            "volume_rest_m3": round(vol_rest, 6),
            "volume_pose_m3": round(vol_pose, 6),
            "deformation_volume_delta_pct": round(vol_delta_pct, 4),
            "rigged_fbx": str(rigged_fbx),
            "pose_compare_sheet": str(pose_sheet),
        }

    # 4. Optional Unreal ORM packing
    if args.pack_orm and args.textures_dir:
        orm = pack_unreal_orm(Path(args.textures_dir), args.name)
        if orm:
            report["orm_texture"] = str(orm)

    report["verdict"] = "FAIL" if report["failures"] else ("WARN" if report["warnings"] else "PASS")
    rep_path = preview_dir / "rig_lod_qa_report.json"
    rep_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("@@RIG_LOD@@" + json.dumps({"verdict": report["verdict"], "report": str(rep_path)}, ensure_ascii=False))
    return 2 if report["verdict"] == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
