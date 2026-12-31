"""Blender 5.2+ Part-Split Automated Assembler & Mechanical Clearance/Contact QA.

Assembles sub-parts defined in a YAML manifest (each sourced either from an
external GLB/FBX/OBJ mesh or a clean procedural Blender primitive fallback),
audits parent-child attachment gaps (floating part detection) and excessive
AABB interpenetration, exports assembled GLB + Static FBX, renders a 4-view
preview sheet, and writes Preview/assembly_qa_report.json.

Usage:
  blender -b --factory-startup --python-exit-code 1 -P scripts/blender_assemble_parts.py -- \
    --manifest presets/part_split/laptop_assembly.yaml --out-dir out/laptop_demo
"""

from __future__ import annotations

import argparse
import importlib.util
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

try:
    import yaml
except ImportError:
    yaml = None


def _load_assembly_qa_module():
    """Load pure-Python assembly QA helper directly so Blender's embedded Python needs no extra sys.path."""
    helper_path = Path(__file__).resolve().parent.parent / "qa" / "assembly.py"
    spec = importlib.util.spec_from_file_location("_multiview_qa_assembly", helper_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load assembly QA helper from {helper_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_asm_qa = _load_assembly_qa_module()
evaluate_assembly_geometry = _asm_qa.evaluate_assembly_geometry
validate_manifest_parts = _asm_qa.validate_manifest_parts
build_mesh_bvh = _asm_qa.build_mesh_bvh
evaluate_part_contact = _asm_qa.evaluate_part_contact


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Blender 5.2+ Part-Split Assembler & Mechanical QA")
    ap.add_argument("--manifest", required=True, help="Path to YAML or JSON part-split manifest")
    ap.add_argument("--out-dir", required=True, help="Output directory")
    ap.add_argument("--qa-res", type=int, default=448, help="Preview tile resolution (default: 448)")
    ap.add_argument("--qa-samples", type=int, default=16, help="Cycles preview samples (default: 16)")
    return ap.parse_args(argv)


def _parse_yaml_scalar(val: str) -> Any:
    s = val.strip()
    if s in ("null", "Null", "NULL", "~", ""):
        return None
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(part) for part in inner.split(",")]
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        return s


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    """Zero-dependency parser for structured YAML manifests (dicts, lists of dicts, inline lists)."""
    lines: list[tuple[int, str]] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        lines.append((indent, stripped))

    def parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(lines):
            return {}, idx
        if lines[idx][1].startswith("- "):
            arr: list[Any] = []
            while idx < len(lines) and lines[idx][0] >= min_indent and lines[idx][1].startswith("- "):
                item_indent = lines[idx][0]
                rest = lines[idx][1][2:].strip()
                idx += 1
                if ":" in rest:
                    k, v = rest.split(":", 1)
                    obj: dict[str, Any] = {k.strip(): _parse_yaml_scalar(v) if v.strip() else None}
                    while idx < len(lines) and lines[idx][0] > item_indent:
                        sub_ind, sub_txt = lines[idx]
                        if ":" in sub_txt:
                            sk, sv = sub_txt.split(":", 1)
                            idx += 1
                            if sv.strip():
                                obj[sk.strip()] = _parse_yaml_scalar(sv)
                            else:
                                child, idx = parse_block(idx, sub_ind + 1)
                                obj[sk.strip()] = child
                        else:
                            idx += 1
                    arr.append(obj)
                else:
                    arr.append(_parse_yaml_scalar(rest))
            return arr, idx

        out: dict[str, Any] = {}
        while idx < len(lines) and lines[idx][0] >= min_indent:
            ind, txt = lines[idx]
            if txt.startswith("- ") or ":" not in txt:
                break
            k, v = txt.split(":", 1)
            idx += 1
            if v.strip():
                out[k.strip()] = _parse_yaml_scalar(v)
            else:
                child, idx = parse_block(idx, ind + 1)
                out[k.strip()] = child
        return out, idx

    parsed, _ = parse_block(0, 0)
    return parsed if isinstance(parsed, dict) else {}


def load_manifest(path: Path) -> dict[str, Any]:
    resolved = path
    if not resolved.is_file():
        pkg_root = Path(__file__).resolve().parent.parent
        repo_root = pkg_root.parent.parent
        name = path.name if path.suffix else f"{path.name}.yaml"
        for cand in (
            pkg_root / "presets" / "part_split" / name,
            repo_root / path,
            repo_root / "src" / "multiview_qa" / "presets" / "part_split" / name,
        ):
            if cand.is_file():
                resolved = cand
                break
    text = resolved.read_text(encoding="utf-8")
    if resolved.suffix.lower() == ".json":
        return json.loads(text)
    if yaml is not None:
        return yaml.safe_load(text) or {}
    return _parse_simple_yaml(text)


def write_png(path: Path, arr: np.ndarray) -> None:
    arr = np.ascontiguousarray(arr, dtype=np.uint8)
    h, w, c = arr.shape
    stride = w * c + 1
    raw = bytearray(stride * h)
    for y in range(h):
        off = y * stride
        raw[off] = 0
        raw[off + 1 : off + stride] = arr[y].tobytes()

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6 if c == 4 else 2, 0, 0, 0)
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


def save_grid(paths: list[Path], out_path: Path, cols: int, rows: int, pad: int = 12) -> None:
    tiles = [load_rgb_u8(p) for p in paths]
    th, tw, _ = tiles[0].shape
    canvas = np.full((rows * th + (rows + 1) * pad, cols * tw + (cols + 1) * pad, 3), 238, dtype=np.uint8)
    for idx, t in enumerate(tiles):
        r, c = divmod(idx, cols)
        y0, x0 = pad + r * (th + pad), pad + c * (tw + pad)
        canvas[y0 : y0 + th, x0 : x0 + tw] = t
    write_png(out_path, canvas)


def make_material(name: str, spec: dict[str, Any]) -> bpy.types.Material:
    mat = bpy.data.materials.new(name)
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    col = spec.get("base_color", [0.6, 0.6, 0.6])
    bsdf.inputs["Base Color"].default_value = (col[0], col[1], col[2], 1.0)
    bsdf.inputs["Metallic"].default_value = float(spec.get("metallic", 0.2))
    bsdf.inputs["Roughness"].default_value = float(spec.get("roughness", 0.4))
    return mat


def create_part_object(part: dict[str, Any], manifest_dir: Path) -> bpy.types.Object:
    pid = str(part["id"])
    mesh_file = part.get("mesh")
    sx, sy, sz = [float(v) for v in part.get("size_m", [0.1, 0.1, 0.1])]

    if mesh_file and (manifest_dir / mesh_file).is_file():
        src = (manifest_dir / mesh_file).resolve()
        before = set(bpy.context.scene.objects)
        ext = src.suffix.lower()
        if ext in (".glb", ".gltf"):
            bpy.ops.import_scene.gltf(filepath=str(src))
        elif ext == ".fbx":
            bpy.ops.import_scene.fbx(filepath=str(src))
        elif ext == ".obj":
            bpy.ops.wm.obj_import(filepath=str(src))
        new_meshes = [o for o in bpy.context.scene.objects if o not in before and o.type == "MESH"]
        if not new_meshes:
            raise RuntimeError(f"Part '{pid}' mesh file had no MESH objects: {src}")
        bpy.ops.object.select_all(action="DESELECT")
        for m in new_meshes:
            m.data.transform(m.matrix_world.copy())
            m.matrix_world = Matrix.Identity(4)
            m.select_set(True)
        bpy.context.view_layer.objects.active = new_meshes[0]
        if len(new_meshes) > 1:
            bpy.ops.object.join()
        ob = bpy.context.view_layer.objects.active
        ob.name = pid
    else:
        gen = str(part.get("generator", "procedural_box"))
        if gen == "procedural_cylinder":
            bpy.ops.mesh.primitive_cylinder_add(vertices=24, radius=0.5, depth=1.0, location=(0, 0, 0))
            ob = bpy.context.active_object
            ob.data.transform(Matrix.Diagonal((sx, sy, sz, 1.0)))
        else:
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0))
            ob = bpy.context.active_object
            ob.data.transform(Matrix.Diagonal((sx, sy, sz, 1.0)))
            bevel = float(part.get("bevel_m", 0.0))
            if bevel > 0.0:
                bm = bmesh.new()
                bm.from_mesh(ob.data)
                bmesh.ops.bevel(bm, geom=bm.edges[:], offset=bevel, segments=2, affect="EDGES", clamp_overlap=True)
                bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
                bm.to_mesh(ob.data)
                bm.free()
        ob.name = pid
        if "material" in part:
            ob.data.materials.clear()
            ob.data.materials.append(make_material(f"M_{pid}", part["material"]))

    # Bake placement transform deterministically into vertices
    loc = Vector(part.get("location_m", [0.0, 0.0, 0.0]))
    rot = Euler(tuple(math.radians(float(a)) for a in part.get("rotation_deg", [0.0, 0.0, 0.0])), "XYZ")
    xform = Matrix.Translation(loc) @ rot.to_matrix().to_4x4()
    ob.data.transform(xform)
    ob.matrix_world = Matrix.Identity(4)

    # Ensure clean UVs
    bpy.ops.object.select_all(action="DESELECT")
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob
    if len(ob.data.uv_layers) == 0:
        ob.data.uv_layers.new(name="UVMap")
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.01)
    bpy.ops.object.mode_set(mode="OBJECT")
    for p in ob.data.polygons:
        p.use_smooth = True
    return ob


def world_aabb(ob: bpy.types.Object) -> tuple[Vector, Vector]:
    pts = [ob.matrix_world @ v.co for v in ob.data.vertices]
    return (
        Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts))),
        Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts))),
    )


def aabb_gap_and_overlap(a_min: Vector, a_max: Vector, b_min: Vector, b_max: Vector) -> tuple[float, float]:
    """Return (euclidean_gap_m, overlap_volume_ratio_of_smaller_aabb)."""
    dx = max(0.0, max(a_min.x - b_max.x, b_min.x - a_max.x))
    dy = max(0.0, max(a_min.y - b_max.y, b_min.y - a_max.y))
    dz = max(0.0, max(a_min.z - b_max.z, b_min.z - a_max.z))
    gap = math.sqrt(dx * dx + dy * dy + dz * dz)

    ox = max(0.0, min(a_max.x, b_max.x) - max(a_min.x, b_min.x))
    oy = max(0.0, min(a_max.y, b_max.y) - max(a_min.y, b_min.y))
    oz = max(0.0, min(a_max.z, b_max.z) - max(a_min.z, b_min.z))
    ov_vol = ox * oy * oz
    vol_a = max(1e-12, (a_max.x - a_min.x) * (a_max.y - a_min.y) * (a_max.z - a_min.z))
    vol_b = max(1e-12, (b_max.x - b_min.x) * (b_max.y - b_min.y) * (b_max.z - b_min.z))
    return gap, ov_vol / min(vol_a, vol_b)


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


def extract_world_mesh(ob: bpy.types.Object) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """Return world-space vertices and triangle vertex index triples for a mesh object."""
    ob.data.calc_loop_triangles()
    mw = ob.matrix_world
    verts = [(p.x, p.y, p.z) for p in (mw @ v.co for v in ob.data.vertices)]
    tris = [(int(t.vertices[0]), int(t.vertices[1]), int(t.vertices[2])) for t in ob.data.loop_triangles]
    return verts, tris


def main() -> int:
    args = parse_args()
    manifest_path = Path(args.manifest).resolve()
    manifest = load_manifest(manifest_path)
    out_dir = Path(args.out_dir).resolve()
    models_dir = out_dir / "Models"
    preview_dir = out_dir / "Preview"
    tmp_dir = out_dir / "_tmp_asm"
    for d in (models_dir, preview_dir, tmp_dir):
        d.mkdir(parents=True, exist_ok=True)

    asset_name = str(manifest.get("name", manifest_path.stem))
    qa_cfg = manifest.get("qa", {})
    max_gap_m = float(qa_cfg.get("max_parent_gap_m", 0.01))
    max_ov_ratio = float(qa_cfg.get("max_part_overlap_ratio", 0.35))

    # Validate manifest part IDs & parent references BEFORE creating meshes or reporting outputs
    manifest_check = validate_manifest_parts(manifest)
    if not manifest_check["ok"]:
        report = {
            "verdict": "FAIL",
            "asset_name": asset_name,
            "manifest": str(manifest_path),
            "part_count": 0,
            "total_triangles": 0,
            "dimensions_m": [0.0, 0.0, 0.0],
            "z_min_m": 0.0,
            "parts": {},
            "part_qa_checks": {},
            "contacts": [],
            "outputs": {
                "glb": None,
                "fbx": None,
                "preview_sheet": None,
            },
            "failures": manifest_check["errors"],
            "warnings": [],
        }
        rep_path = preview_dir / "assembly_qa_report.json"
        rep_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print("@@ASSEMBLY@@" + json.dumps({"verdict": "FAIL", "report": str(rep_path)}, ensure_ascii=False))
        return 2

    bpy.ops.wm.read_factory_settings(use_empty=True)
    parts_by_id: dict[str, bpy.types.Object] = {}
    aabbs: dict[str, tuple[Vector, Vector]] = {}
    part_bvhs: dict[str, Any] = {}

    for part in manifest.get("parts", []):
        pid = str(part["id"]).strip()
        ob = create_part_object(part, manifest_path.parent)
        parts_by_id[pid] = ob
        aabbs[pid] = world_aabb(ob)

    if not parts_by_id:
        raise RuntimeError("Manifest defined 0 parts")

    # Ground entire assembly cleanly to Z_min = 0.000m, then recompute world AABBs & BVHs from actual meshes
    all_mins = [a[0] for a in aabbs.values()]
    pre_z_min = min(v.z for v in all_mins)
    if abs(pre_z_min) > 1e-6:
        for ob in parts_by_id.values():
            ob.data.transform(Matrix.Translation((0.0, 0.0, -pre_z_min)))
    bpy.context.view_layer.update()

    post_aabbs: dict[str, tuple[Vector, Vector]] = {pid: world_aabb(ob) for pid, ob in parts_by_id.items()}
    post_mins = [a[0] for a in post_aabbs.values()]
    post_maxs = [a[1] for a in post_aabbs.values()]
    g_min = Vector((min(v.x for v in post_mins), min(v.y for v in post_mins), min(v.z for v in post_mins)))
    g_max = Vector((max(v.x for v in post_maxs), max(v.y for v in post_maxs), max(v.z for v in post_maxs)))

    failures: list[str] = []
    warnings: list[str] = []
    contacts: list[dict[str, Any]] = []

    # Build reusable per-part triangle BVH once from final world-space vertices
    bvh_errors: dict[str, str] = {}
    for pid, ob in parts_by_id.items():
        try:
            verts, tris = extract_world_mesh(ob)
            part_bvhs[pid] = build_mesh_bvh(verts, tris)
        except Exception as exc:
            bvh_errors[pid] = str(exc)
            failures.append(f"unmeasurable_mesh: part={pid} reason={exc}")

    # Audit parent-child real mesh surface gaps & AABB overlap warnings
    for part in manifest.get("parts", []):
        pid = str(part["id"]).strip()
        raw_parent = part.get("parent")
        if raw_parent is None:
            continue
        parent_id = str(raw_parent).strip()
        if parent_id not in parts_by_id:
            failures.append(f"missing_parent: part={pid} parent={parent_id}")
            continue
        if pid in bvh_errors or parent_id in bvh_errors:
            failures.append(
                f"unmeasurable_contact:{pid}->{parent_id} reason=missing_mesh_bvh "
                f"({bvh_errors.get(pid) or bvh_errors.get(parent_id)})"
            )
            continue
        child_bb = post_aabbs[pid]
        parent_bb = post_aabbs[parent_id]
        cres = evaluate_part_contact(
            part_id=pid,
            parent_id=parent_id,
            child_bvh=part_bvhs[pid],
            parent_bvh=part_bvhs[parent_id],
            child_aabb=((child_bb[0].x, child_bb[0].y, child_bb[0].z), (child_bb[1].x, child_bb[1].y, child_bb[1].z)),
            parent_aabb=((parent_bb[0].x, parent_bb[0].y, parent_bb[0].z), (parent_bb[1].x, parent_bb[1].y, parent_bb[1].z)),
            max_parent_gap_m=max_gap_m,
            max_part_overlap_ratio=max_ov_ratio,
        )
        contacts.append(cres["contact"])
        failures.extend(cres["failures"])
        warnings.extend(cres["warnings"])

    if len(contacts) != manifest_check["expected_contact_count"] and not bvh_errors:
        failures.append(
            f"contact_count_mismatch: measured={len(contacts)} expected={manifest_check['expected_contact_count']}"
        )

    post_aabbs_tuples = {
        pid: ((a_min.x, a_min.y, a_min.z), (a_max.x, a_max.y, a_max.z))
        for pid, (a_min, a_max) in post_aabbs.items()
    }
    geom_qa = evaluate_assembly_geometry(post_aabbs_tuples, qa_cfg)
    failures.extend(geom_qa["failures"])

    # Export assembled GLB & Static FBX
    bpy.ops.object.select_all(action="DESELECT")
    total_tris = 0
    for ob in parts_by_id.values():
        ob.select_set(True)
        ob.data.calc_loop_triangles()
        total_tris += len(ob.data.loop_triangles)
    bpy.context.view_layer.objects.active = next(iter(parts_by_id.values()))

    glb_out = models_dir / f"{asset_name}_Assembled.glb"
    fbx_out = models_dir / f"{asset_name}_Assembled.fbx"
    bpy.ops.export_scene.gltf(filepath=str(glb_out), export_format="GLB", use_selection=True, export_yup=True)
    bpy.ops.export_scene.fbx(filepath=str(fbx_out), use_selection=True, axis_forward="-Z", axis_up="Y")

    # Render 4-view assembly preview
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = args.qa_samples
    scene.cycles.use_denoising = True
    scene.render.resolution_x = scene.render.resolution_y = args.qa_res
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    world = bpy.data.worlds.new("AsmWorld")
    scene.world = world
    bg = next(n for n in world.node_tree.nodes if n.type == "BACKGROUND")
    bg.inputs["Color"].default_value = (0.82, 0.84, 0.86, 1.0)
    bg.inputs["Strength"].default_value = 0.55

    dims = g_max - g_min
    center = (g_min + g_max) * 0.5
    md = max(dims.x, dims.y, dims.z, 0.05)
    for lname, dv, e_mul in [("Key", (1.2, -1.4, 1.5), 140.0), ("Fill", (-1.4, -1.0, 1.1), 80.0)]:
        ld = bpy.data.lights.new(lname, type="AREA")
        ld.size = md * 1.3
        ld.energy = e_mul * (md ** 2)
        lo = bpy.data.objects.new(lname, ld)
        bpy.context.collection.objects.link(lo)
        lo.location = center + Vector(dv) * md
        lo.rotation_euler = (center - lo.location).to_track_quat("-Z", "Y").to_euler()

    cam_d = bpy.data.cameras.new("AsmCam")
    cam_d.clip_start = 0.001
    cam_o = bpy.data.objects.new("AsmCam", cam_d)
    bpy.context.collection.objects.link(cam_o)
    scene.camera = cam_o

    tiles: list[Path] = []
    for vn, ct, dv in [
        ("front", "ORTHO", Vector((0, -1, 0))),
        ("side", "ORTHO", Vector((1, 0, 0))),
        ("top", "ORTHO", Vector((0, 0, 1))),
        ("hero", "PERSP", Vector((0.75, -1.0, 0.55)).normalized()),
    ]:
        cam_d.type = ct
        if ct == "ORTHO":
            cam_d.ortho_scale = md * 1.22
            loc = center + dv * (md * 2.5)
        else:
            cam_d.lens = 50.0
            loc = center + dv * (md * 1.85)
        up = Vector((0, 1, 0)) if vn == "top" else Vector((0, 0, 1))
        aim_cam(cam_o, loc, center, up)
        out_p = tmp_dir / f"asm_{vn}.png"
        scene.render.filepath = str(out_p)
        bpy.ops.render.render(write_still=True)
        tiles.append(out_p)
    preview_sheet = preview_dir / "assembly_4view.png"
    save_grid(tiles, preview_sheet, cols=2, rows=2)

    verdict = "FAIL" if failures else ("WARN" if warnings else "PASS")
    report = {
        "verdict": verdict,
        "asset_name": asset_name,
        "manifest": str(manifest_path),
        "part_count": len(parts_by_id),
        "total_triangles": total_tris,
        "dimensions_m": geom_qa["dimensions_m"],
        "z_min_m": geom_qa["z_min_m"],
        "parts": geom_qa["parts"],
        "part_qa_checks": geom_qa["checks"],
        "contacts": contacts,
        "outputs": {
            "glb": str(glb_out),
            "fbx": str(fbx_out),
            "preview_sheet": str(preview_sheet),
        },
        "failures": failures,
        "warnings": warnings,
    }
    rep_path = preview_dir / "assembly_qa_report.json"
    rep_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("@@ASSEMBLY@@" + json.dumps({"verdict": verdict, "report": str(rep_path)}, ensure_ascii=False))
    return 2 if verdict == "FAIL" else 0


if __name__ == "__main__":
    raise SystemExit(main())
