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
import shutil
import struct
import sys
import tempfile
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
validate_manifest_numeric_fields = _asm_qa.validate_manifest_numeric_fields
validate_manifest_meshes = _asm_qa.validate_manifest_meshes
validate_mesh_has_positive_area = _asm_qa.validate_mesh_has_positive_area
filter_positive_area_triangles = _asm_qa.filter_positive_area_triangles
imported_triangle_has_area = _asm_qa.imported_triangle_has_area
compute_local_assembly_frame = _asm_qa.compute_local_assembly_frame
compute_order_independent_frame = _asm_qa.compute_order_independent_frame
apply_float64_offset = _asm_qa.apply_float64_offset
aabb_from_vertices_and_triangles = _asm_qa.aabb_from_vertices_and_triangles
resolve_part_generator = _asm_qa.resolve_part_generator
commit_staged_outputs = _asm_qa.commit_staged_outputs
output_commit_lock = _asm_qa.output_commit_lock
OutputCommitLockError = _asm_qa.OutputCommitLockError
RollbackIncompleteError = _asm_qa.RollbackIncompleteError
build_mesh_bvh = _asm_qa.build_mesh_bvh
evaluate_part_contact = _asm_qa.evaluate_part_contact
BLENDER_MAX_UV_LAYERS = _asm_qa.BLENDER_MAX_UV_LAYERS
split_float32_translation = _asm_qa.split_float32_translation
compute_required_uv_layers = _asm_qa.compute_required_uv_layers
compute_preview_camera_framing = _asm_qa.compute_preview_camera_framing
strip_yaml_inline_comment = _asm_qa.strip_yaml_inline_comment
parse_yaml_scalar = _asm_qa.parse_yaml_scalar
parse_simple_yaml = _asm_qa.parse_simple_yaml


class MeshImportError(RuntimeError):
    """Raised when an explicitly requested external mesh cannot be imported into Blender."""


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(description="Blender 5.2+ Part-Split Assembler & Mechanical QA")
    ap.add_argument("--manifest", required=True, help="Path to YAML or JSON part-split manifest")
    ap.add_argument("--out-dir", required=True, help="Output directory")
    ap.add_argument("--qa-res", type=int, default=448, help="Preview tile resolution (default: 448)")
    ap.add_argument("--qa-samples", type=int, default=16, help="Cycles preview samples (default: 16)")
    return ap.parse_args(argv)


_parse_yaml_scalar = parse_yaml_scalar
_parse_simple_yaml = parse_simple_yaml


def resolve_manifest_path(path: Path) -> Path:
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
    return resolved.resolve()


def load_manifest(path: Path, *, use_simple_parser: bool = False) -> dict[str, Any]:
    resolved = resolve_manifest_path(path)
    text = resolved.read_text(encoding="utf-8")
    if resolved.suffix.lower() == ".json":
        return json.loads(text)
    if not use_simple_parser and yaml is not None:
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


def _bmesh_face_has_positive_area(face: bmesh.types.BMFace) -> bool:
    """Return True iff a bmesh polygon has area strictly above float32 coordinate ULP error."""
    pts = [(v.co.x, v.co.y, v.co.z) for v in face.verts]
    n = len(pts)
    if n < 3:
        return False
    if n == 3:
        return imported_triangle_has_area(pts[0], pts[1], pts[2])
    p0 = pts[0]
    for i in range(1, n - 1):
        if imported_triangle_has_area(p0, pts[i], pts[i + 1]):
            return True
    for i in range(n):
        if imported_triangle_has_area(pts[i], pts[(i + 1) % n], pts[(i + 2) % n]):
            return True
    return False


def _smart_project_uvs(ob: bpy.types.Object, *, uv_layer_name: str = "UVMap") -> None:
    """Generate Smart UV projection on `ob`, always restoring OBJECT mode even on error."""
    if len(ob.data.polygons) == 0:
        return
    if len(ob.data.uv_layers) == 0:
        ob.data.uv_layers.new(name=uv_layer_name)
    bpy.ops.object.select_all(action="DESELECT")
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob
    entered_edit = False
    try:
        bpy.ops.object.mode_set(mode="EDIT")
        entered_edit = True
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.uv.smart_project(angle_limit=math.radians(66.0), island_margin=0.01)
    finally:
        if entered_edit:
            bpy.ops.object.mode_set(mode="OBJECT")


def prune_degenerate_mesh_geometry(mesh_data: bpy.types.Mesh) -> tuple[int, int]:
    """Remove zero-area degenerate faces and orphaned loose edges/vertices via bmesh.

    Preserves UVs, materials, smooth shading, and customdata layers on all valid faces.
    Returns `(pruned_face_count, remaining_face_count)`. Leaves clean meshes untouched.
    """
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh_data)
        deg_faces = [f for f in bm.faces if not _bmesh_face_has_positive_area(f)]
        pruned_faces = len(deg_faces)
        if deg_faces:
            bmesh.ops.delete(bm, geom=deg_faces, context="FACES")
        loose_edges = [e for e in bm.edges if len(e.link_faces) == 0]
        if loose_edges:
            bmesh.ops.delete(bm, geom=loose_edges, context="EDGES")
        loose_verts = [v for v in bm.verts if len(v.link_faces) == 0]
        if loose_verts:
            bmesh.ops.delete(bm, geom=loose_verts, context="VERTS")
        remaining = len(bm.faces)
        if pruned_faces > 0 or loose_edges or loose_verts:
            bm.to_mesh(mesh_data)
            mesh_data.update()
        return pruned_faces, remaining
    finally:
        bm.free()


def _unify_imported_uv_layers(valid_meshes: list[bpy.types.Object], pid: str) -> str | None:
    """Ensure all `valid_meshes` share the same active UV layer at index 0 before joining.

    Computes the union of all existing UV layer names plus any required unified layer BEFORE
    returning early, enforcing Blender's 8-UV-layer compatibility limit deterministically even
    when meshes share the same active UV name at index 0.
    """
    def _active_uv_layer(mesh_data: bpy.types.Mesh):
        return mesh_data.uv_layers.active or (mesh_data.uv_layers[0] if len(mesh_data.uv_layers) > 0 else None)

    mesh_uv_layers = [[l.name for l in m.data.uv_layers] for m in valid_meshes]
    active_uv_names = [
        (_active_uv_layer(m.data).name if _active_uv_layer(m.data) is not None else None)
        for m in valid_meshes
    ]
    required_count, needs_unified, existing_names_sorted = compute_required_uv_layers(
        mesh_uv_layers, active_uv_names
    )
    if required_count > BLENDER_MAX_UV_LAYERS:
        raise MeshImportError(
            f"uv_layer_limit_exceeded: part={pid} joined UV layers would require {required_count} channels "
            f"(Blender compatibility limit={BLENDER_MAX_UV_LAYERS}, needs_unified={needs_unified}, "
            f"existing={existing_names_sorted})"
        )

    if not needs_unified:
        return None

    existing_names = set(existing_names_sorted)
    if "UVMap" not in existing_names:
        unified_uv_name = "UVMap"
    else:
        suffix = 0
        while True:
            cand = "MVQA_ActiveUV" if suffix == 0 else f"MVQA_ActiveUV_{suffix}"
            if cand not in existing_names:
                unified_uv_name = cand
                break
            suffix += 1

    for m in valid_meshes:
        me = m.data
        act_layer = _active_uv_layer(me)
        active_uv_data = [(float(d.uv.x), float(d.uv.y)) for d in act_layer.data]
        orig_layers = [
            (l.name, [(float(d.uv.x), float(d.uv.y)) for d in l.data])
            for l in me.uv_layers
        ]
        while len(me.uv_layers) > 0:
            me.uv_layers.remove(me.uv_layers[0])
        common_layer = me.uv_layers.new(name=unified_uv_name, do_init=False)
        for idx, uv_val in enumerate(active_uv_data):
            common_layer.data[idx].uv = uv_val
        for lname, ldata in orig_layers:
            restored = me.uv_layers.new(name=lname, do_init=False)
            for idx, uv_val in enumerate(ldata):
                restored.data[idx].uv = uv_val
        me.uv_layers.active = common_layer
        me.uv_layers.active_index = 0
        common_layer.active_render = True
    return unified_uv_name


def import_required_mesh(pid: str, mesh_spec: str, resolved_path: Path) -> bpy.types.Object:
    """Import an explicitly specified external mesh file; never fall back to procedural primitives."""
    before = set(bpy.context.scene.objects)
    ext = resolved_path.suffix.lower()
    try:
        if ext in (".glb", ".gltf"):
            ret = bpy.ops.import_scene.gltf(filepath=str(resolved_path))
        elif ext == ".fbx":
            ret = bpy.ops.import_scene.fbx(filepath=str(resolved_path))
        elif ext == ".obj":
            ret = bpy.ops.wm.obj_import(filepath=str(resolved_path))
        else:
            raise MeshImportError(f"mesh_import_failed: part={pid} mesh={mesh_spec} reason=unsupported_extension({ext})")
    except MeshImportError:
        raise
    except Exception as exc:
        raise MeshImportError(f"mesh_import_failed: part={pid} mesh={mesh_spec} reason={exc}") from exc

    if not isinstance(ret, set) or "FINISHED" not in ret:
        raise MeshImportError(f"mesh_import_failed: part={pid} mesh={mesh_spec} reason=importer_returned({ret!r})")

    new_objects = [o for o in bpy.context.scene.objects if o not in before]
    new_meshes = [o for o in new_objects if o.type == "MESH"]
    if not new_meshes:
        raise MeshImportError(f"mesh_import_failed: part={pid} mesh={mesh_spec} reason=no_mesh_objects_imported")

    # Snapshot every imported mesh's full world matrix BEFORE decoupling shared datablocks or clearing parents
    bpy.context.view_layer.update()
    snapshots = [(m, m.matrix_world.copy()) for m in new_meshes]
    bpy.ops.object.select_all(action="DESELECT")
    total_pruned_deg = 0
    for m, world in snapshots:
        if m.data is not None and m.data.users > 1:
            m.data = m.data.copy()
        m.parent = None
        # Prune local-space zero-area faces BEFORE baking world/placement rotations so float32
        # rotation rounding can never turn a collinear zero-area triangle into a nonzero face,
        # and so exported GLB/FBX vertex bounds match effective QA geometry.
        pruned_pre, _ = prune_degenerate_mesh_geometry(m.data)
        total_pruned_deg += pruned_pre
        m.data.transform(world)
        # Re-check after baking world transform in case a singular scale collapsed valid faces.
        pruned_post, _ = prune_degenerate_mesh_geometry(m.data)
        total_pruned_deg += pruned_post
        # Negative-determinant transforms (e.g. mirrored scale [-1, 1, 1]) invert triangle winding.
        # Flip polygon loop order immediately so outward-facing meshes stay outward-facing.
        if world.to_3x3().determinant() < 0.0:
            bm = bmesh.new()
            bm.from_mesh(m.data)
            bmesh.ops.reverse_faces(bm, faces=bm.faces)
            bm.to_mesh(m.data)
            bm.free()
            m.data.update()
        m.matrix_world = Matrix.Identity(4)
        m.select_set(True)
    bpy.context.view_layer.update()

    # Remove auxiliary non-mesh parent empties imported alongside the meshes
    for extra in new_objects:
        if extra.type != "MESH":
            bpy.data.objects.remove(extra, do_unlink=True)

    # Discard any imported mesh object that became completely empty after degenerate pruning
    valid_meshes = [m for m in new_meshes if len(m.data.polygons) > 0]
    for m in new_meshes:
        if len(m.data.polygons) == 0:
            bpy.data.objects.remove(m, do_unlink=True)
    if not valid_meshes:
        raise MeshImportError(
            f"degenerate_mesh: part={pid} has 0 triangles with positive area "
            f"(pruned_degenerate_faces={total_pruned_deg})"
        )

    # Preserve existing UV layers on every imported mesh object; generate Smart UVs ONLY for
    # objects that have 0 UV layers BEFORE joining so mixed-UV imports never overwrite valid UVs.
    preferred_uv_name = "UVMap"
    first_with_uv: bpy.types.Object | None = None
    for m in valid_meshes:
        if len(m.data.uv_layers) > 0:
            if first_with_uv is None:
                first_with_uv = m
                act = m.data.uv_layers.active or m.data.uv_layers[0]
                preferred_uv_name = act.name
    for m in valid_meshes:
        if len(m.data.uv_layers) == 0:
            _smart_project_uvs(m, uv_layer_name=preferred_uv_name)

    unified_uv_name = _unify_imported_uv_layers(valid_meshes, pid)

    bpy.ops.object.select_all(action="DESELECT")
    for m in valid_meshes:
        m.select_set(True)
    bpy.context.view_layer.objects.active = first_with_uv if first_with_uv is not None else valid_meshes[0]
    if len(valid_meshes) > 1:
        bpy.ops.object.join()
    ob = bpy.context.view_layer.objects.active
    ob.name = pid
    if unified_uv_name is not None and unified_uv_name in ob.data.uv_layers:
        common_joined = ob.data.uv_layers[unified_uv_name]
        ob.data.uv_layers.active = common_joined
        ob.data.uv_layers.active_index = 0
        common_joined.active_render = True
    ob["__mvqa_pruned_degenerate_faces"] = int(total_pruned_deg)
    return ob


def generate_procedural_part(part: dict[str, Any]) -> bpy.types.Object:
    pid = str(part["id"]).strip()
    sx, sy, sz = [float(v) for v in part.get("size_m", [0.1, 0.1, 0.1])]
    gen = resolve_part_generator(part)
    if gen == "procedural_cylinder":
        bpy.ops.mesh.primitive_cylinder_add(vertices=24, radius=0.5, depth=1.0, location=(0, 0, 0))
        ob = bpy.context.active_object
        ob.data.transform(Matrix.Diagonal((sx, sy, sz, 1.0)))
    elif gen == "procedural_box":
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
    else:
        raise ValueError(f"Unsupported procedural generator for part '{pid}': {gen!r}")
    ob.name = pid
    if "material" in part and part["material"] is not None:
        ob.data.materials.clear()
        ob.data.materials.append(make_material(f"M_{pid}", part["material"]))
    return ob


def create_part_object(
    part: dict[str, Any],
    resolved_meshes: dict[str, Path],
    *,
    force_reproject_uv: bool = False,
    bake_location: bool = True,
) -> bpy.types.Object:
    pid = str(part["id"]).strip()
    is_external = "mesh" in part
    if is_external:
        resolved_path = resolved_meshes.get(pid)
        if resolved_path is None:
            raise MeshImportError(f"mesh_import_failed: part={pid} mesh={part.get('mesh')!r} reason=unresolved_mesh")
        ob = import_required_mesh(pid, str(part["mesh"]), resolved_path)
    else:
        ob = generate_procedural_part(part)

    # Bake placement rotation (and optionally location) deterministically into vertices.
    # main() passes bake_location=False and adds manifest `location_m` in Python float64 so
    # contact distances never depend on part order or suffer float32 coordinate truncation.
    rot = Euler(tuple(math.radians(float(a)) for a in part.get("rotation_deg", [0.0, 0.0, 0.0])), "XYZ")
    if bake_location:
        loc = Vector([float(v) for v in part.get("location_m", [0.0, 0.0, 0.0])])
        xform = Matrix.Translation(loc) @ rot.to_matrix().to_4x4()
    else:
        xform = rot.to_matrix().to_4x4()
    ob.data.transform(xform)
    ob.matrix_world = Matrix.Identity(4)

    # Procedural parts always receive Smart UVs & smooth shading.
    # External meshes keep their imported UVs, seams, materials, and shading by default
    # (UV-less imported meshes already received UVs per-object in import_required_mesh);
    # re-projection runs only when boolean `True` is explicitly supplied.
    if not is_external:
        _smart_project_uvs(ob)
        for p in ob.data.polygons:
            p.use_smooth = True
    elif force_reproject_uv is True or part.get("reproject_uv", False) is True:
        _smart_project_uvs(ob)
    return ob


def world_aabb(ob: bpy.types.Object) -> tuple[Vector, Vector]:
    """Compute world-space AABB over vertices belonging to positive-area triangles (fallback: all vertices)."""
    verts, tris = extract_world_mesh(ob)
    if verts and tris:
        try:
            pos_tris, _ = filter_positive_area_triangles(verts, tris)
        except Exception:
            pos_tris = []
        if pos_tris:
            used_idx = {i for t in pos_tris for i in t}
            pts = [verts[i] for i in used_idx]
            return (
                Vector((min(p[0] for p in pts), min(p[1] for p in pts), min(p[2] for p in pts))),
                Vector((max(p[0] for p in pts), max(p[1] for p in pts), max(p[2] for p in pts))),
            )
    pts_v = [ob.matrix_world @ v.co for v in ob.data.vertices]
    return (
        Vector((min(p.x for p in pts_v), min(p.y for p in pts_v), min(p.z for p in pts_v))),
        Vector((max(p.x for p in pts_v), max(p.y for p in pts_v), max(p.z for p in pts_v))),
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


def _mat4_to_f64(mat: Matrix) -> list[list[float]]:
    return [[float(mat[r][c]) for c in range(4)] for r in range(4)]


def _matmul4_f64(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [
        [sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)]
        for r in range(4)
    ]


def _object_world_matrix_f64(ob: bpy.types.Object) -> list[list[float]]:
    """Compose an object's world transform in Python float64 to avoid float32 matrix_world rounding."""
    chain: list[bpy.types.Object] = []
    cur: bpy.types.Object | None = ob
    while cur is not None:
        chain.append(cur)
        cur = cur.parent
    chain.reverse()
    if len(chain) == 1:
        return _mat4_to_f64(ob.matrix_world)
    acc = _mat4_to_f64(chain[0].matrix_world)
    for node in chain[1:]:
        acc = _matmul4_f64(acc, _mat4_to_f64(node.matrix_parent_inverse))
        acc = _matmul4_f64(acc, _mat4_to_f64(node.matrix_basis))
    return acc


def extract_world_mesh_f64(ob: bpy.types.Object) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """Transform local vertices by the hierarchy transform in Python float64 (no float32 world sum truncation)."""
    ob.data.calc_loop_triangles()
    m = _object_world_matrix_f64(ob)
    m00, m01, m02, m03 = m[0]
    m10, m11, m12, m13 = m[1]
    m20, m21, m22, m23 = m[2]
    verts: list[tuple[float, float, float]] = []
    for v in ob.data.vertices:
        vx, vy, vz = float(v.co[0]), float(v.co[1]), float(v.co[2])
        verts.append(
            (
                m00 * vx + m01 * vy + m02 * vz + m03,
                m10 * vx + m11 * vy + m12 * vz + m13,
                m20 * vx + m21 * vy + m22 * vz + m23,
            )
        )
    tris = [(int(t.vertices[0]), int(t.vertices[1]), int(t.vertices[2])) for t in ob.data.loop_triangles]
    return verts, tris


def _verify_exported_assembly_reimport(
    *,
    fmt: str,
    filepath: Path,
    manifest_parts: list[dict[str, Any]],
    qa_cfg: dict[str, Any],
    expected_contacts: dict[tuple[str, str], float],
    expected_world_aabbs: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]],
    expected_local_extents: dict[str, float],
    expected_uv_counts: dict[str, int],
    expected_contact_count: int,
) -> dict[str, Any]:
    """Re-import a staged GLB or FBX into a clean empty Blender scene and re-verify contacts/bounds in float64."""
    failures: list[str] = []
    warnings: list[str] = []
    contacts_summary: list[dict[str, Any]] = []

    bpy.ops.wm.read_factory_settings(use_empty=True)
    try:
        if fmt == "glb":
            ret = bpy.ops.import_scene.gltf(filepath=str(filepath))
        elif fmt == "fbx":
            ret = bpy.ops.import_scene.fbx(filepath=str(filepath))
        else:
            raise ValueError(f"Unsupported export verification format: {fmt}")
    except Exception as exc:
        failures.append(f"export_reimport_failed: format={fmt} file={filepath.name} reason={exc}")
        return {"format": fmt, "passed": False, "contacts": [], "failures": failures, "warnings": warnings}

    if not isinstance(ret, set) or "FINISHED" not in ret:
        failures.append(f"export_reimport_failed: format={fmt} file={filepath.name} importer_returned={ret!r}")
        return {"format": fmt, "passed": False, "contacts": [], "failures": failures, "warnings": warnings}

    bpy.context.view_layer.update()

    expected_ids = [str(p["id"]).strip() for p in manifest_parts]
    expected_id_set = set(expected_ids)
    mesh_objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]

    reimp_by_id: dict[str, bpy.types.Object] = {}
    for o in mesh_objs:
        name = o.name
        if name in reimp_by_id:
            failures.append(f"export_duplicate_part: format={fmt} part={name}")
            continue
        if name not in expected_id_set:
            failures.append(f"export_unexpected_part: format={fmt} part={name}")
            continue
        reimp_by_id[name] = o

    for pid in expected_ids:
        if pid not in reimp_by_id:
            failures.append(f"export_missing_part: format={fmt} part={pid}")

    reimp_bvhs: dict[str, Any] = {}
    reimp_aabbs: dict[str, tuple[tuple[float, float, float], tuple[float, float, float]]] = {}
    bvh_errors: dict[str, str] = {}

    for pid, ob in reimp_by_id.items():
        try:
            verts, tris = extract_world_mesh_f64(ob)
            area_ok, area_err = validate_mesh_has_positive_area(verts, tris, pid)
            if not area_ok and area_err is not None:
                msg = f"export_reimport_geometry: format={fmt} {area_err}"
                failures.append(msg)
                bvh_errors[pid] = msg
                continue
            pos_tris, _ = filter_positive_area_triangles(verts, tris)
            reimp_bvhs[pid] = build_mesh_bvh(verts, pos_tris)
            reimp_aabbs[pid] = aabb_from_vertices_and_triangles(verts, pos_tris)

            # Verify UV layers were not silently truncated on export/re-import
            exp_uv = expected_uv_counts.get(pid, 0)
            got_uv = len(ob.data.uv_layers)
            if exp_uv > 0 and got_uv < exp_uv:
                failures.append(
                    f"export_uv_layer_loss: format={fmt} part={pid} expected={exp_uv} actual={got_uv}"
                )

            # Verify part world bounds match expected pre-export placement without drift
            exp_min, exp_max = expected_world_aabbs[pid]
            got_min, got_max = reimp_aabbs[pid]
            pos_tol = max(1e-4, 2e-5 * expected_local_extents.get(pid, 0.0))
            max_err = max(
                max(abs(got_min[i] - exp_min[i]), abs(got_max[i] - exp_max[i]))
                for i in range(3)
            )
            if max_err > pos_tol:
                failures.append(
                    f"export_precision_mismatch: format={fmt} part={pid} bounds_drift={max_err:.6f}m > "
                    f"tol={pos_tol:.6f}m"
                )
        except Exception as exc:
            msg = f"export_reimport_unmeasurable: format={fmt} part={pid} reason={exc}"
            bvh_errors[pid] = msg
            failures.append(msg)

    max_gap_m = qa_cfg["max_parent_gap_m"]
    max_ov_ratio = qa_cfg["max_part_overlap_ratio"]

    for part in manifest_parts:
        pid = str(part["id"]).strip()
        raw_parent = part.get("parent")
        if raw_parent is None:
            continue
        parent_id = str(raw_parent).strip()
        if pid not in reimp_bvhs or parent_id not in reimp_bvhs:
            failures.append(
                f"export_unmeasurable_contact: format={fmt} part={pid} parent={parent_id}"
            )
            continue
        cres = evaluate_part_contact(
            part_id=pid,
            parent_id=parent_id,
            child_bvh=reimp_bvhs[pid],
            parent_bvh=reimp_bvhs[parent_id],
            child_aabb=reimp_aabbs[pid],
            parent_aabb=reimp_aabbs[parent_id],
            max_parent_gap_m=max_gap_m,
            max_part_overlap_ratio=max_ov_ratio,
        )
        c_entry = dict(cres["contact"])
        exp_gap = expected_contacts.get((pid, parent_id))
        actual_gap = c_entry.get("mesh_gap_m")
        drift_m: float | None = None
        if exp_gap is not None and actual_gap is not None:
            drift_m = abs(float(actual_gap) - float(exp_gap))
            c_entry["drift_m"] = round(drift_m, 7)
        contacts_summary.append(c_entry)

        for cf in cres["failures"]:
            failures.append(f"export_precision_mismatch: format={fmt} part={pid} parent={parent_id} ({cf})")
        warnings.extend([f"export_reimport:{fmt}:{w}" for w in cres["warnings"]])

        if drift_m is not None:
            local_scale = max(expected_local_extents.get(pid, 0.0), expected_local_extents.get(parent_id, 0.0))
            drift_tol = max(1e-4, 2e-5 * local_scale)
            if drift_m > drift_tol:
                failures.append(
                    f"export_precision_mismatch: format={fmt} part={pid} parent={parent_id} "
                    f"expected_gap={exp_gap:.7f}m actual_gap={actual_gap:.7f}m "
                    f"drift={drift_m:.7f}m > tol={drift_tol:.7f}m"
                )

    if len(contacts_summary) != expected_contact_count and not bvh_errors and len(reimp_by_id) == len(expected_ids):
        failures.append(
            f"export_contact_count_mismatch: format={fmt} measured={len(contacts_summary)} expected={expected_contact_count}"
        )

    if len(reimp_aabbs) == len(expected_ids):
        reimp_geom = evaluate_assembly_geometry(reimp_aabbs, qa_cfg)
        for gf in reimp_geom["failures"]:
            failures.append(f"export_geometry_mismatch: format={fmt} ({gf})")

    return {
        "format": fmt,
        "passed": len(failures) == 0,
        "part_count": len(reimp_by_id),
        "contacts": contacts_summary,
        "failures": failures,
        "warnings": warnings,
    }


def _write_strict_report(preview_dir: Path, report: dict[str, Any]) -> int:
    """Serialize report with strict RFC 8259 JSON (allow_nan=False) and emit @@ASSEMBLY@@ line."""
    preview_dir.mkdir(parents=True, exist_ok=True)
    rep_path = preview_dir / "assembly_qa_report.json"
    try:
        serialized = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        verdict = str(report.get("verdict", "FAIL"))
    except ValueError as exc:
        verdict = "FAIL"
        fallback = {
            "verdict": "FAIL",
            "asset_name": str(report.get("asset_name", "Unknown")),
            "manifest": str(report.get("manifest", "")),
            "part_count": 0,
            "total_triangles": 0,
            "dimensions_m": [0.0, 0.0, 0.0],
            "z_min_m": 0.0,
            "parts": {},
            "part_qa_checks": {},
            "contacts": [],
            "outputs": {"glb": None, "fbx": None, "preview_sheet": None},
            "failures": [f"json_serialization_error: non-finite number detected ({exc})"],
            "warnings": [],
        }
        serialized = json.dumps(fallback, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    tmp_rep: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=preview_dir,
            prefix=".assembly_qa_report.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_rep = Path(fh.name)
            fh.write(serialized)
            fh.flush()
        _asm_qa._replace_with_retry(tmp_rep, rep_path)
        tmp_rep = None
    finally:
        if tmp_rep is not None:
            try:
                tmp_rep.unlink(missing_ok=True)
            except OSError:
                pass
    print("@@ASSEMBLY@@" + json.dumps({"verdict": verdict, "report": str(rep_path)}, ensure_ascii=False, allow_nan=False))
    return 2 if verdict == "FAIL" else 0


def _emit_lock_failure(exc: Exception) -> int:
    """Report lock-acquisition failure without writing any output or report files."""
    print(f"ERROR: output publish lock unavailable: {exc}", file=sys.stderr, flush=True)
    print("@@ASSEMBLY@@" + json.dumps({"verdict": "FAIL", "report": None}, ensure_ascii=False, allow_nan=False))
    return 2


def _write_locked_report(out_dir: Path, preview_dir: Path, report: dict[str, Any]) -> int:
    """Acquire the destination publish lock before writing a standalone QA report."""
    try:
        with output_commit_lock(out_dir):
            return _write_strict_report(preview_dir, report)
    except OutputCommitLockError as exc:
        return _emit_lock_failure(exc)


def _write_preflight_failure(
    out_dir: Path, preview_dir: Path, asset_name: str, manifest_path: Path, failures: list[str]
) -> int:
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
        "failures": list(failures),
        "warnings": [],
    }
    return _write_locked_report(out_dir, preview_dir, report)


def main() -> int:
    args = parse_args()
    manifest_path = resolve_manifest_path(Path(args.manifest))
    out_dir = Path(args.out_dir).resolve()
    models_dir = out_dir / "Models"
    preview_dir = out_dir / "Preview"

    try:
        manifest = load_manifest(manifest_path)
    except Exception as exc:
        return _write_preflight_failure(
            out_dir, preview_dir, manifest_path.stem, manifest_path, [f"manifest_load_error: {exc}"]
        )

    asset_name = str(manifest.get("name", manifest_path.stem)) if isinstance(manifest, dict) else manifest_path.stem

    # Pre-flight validation BEFORE touching Models/ or generating/importing any meshes
    manifest_check = validate_manifest_parts(manifest)
    numeric_check = validate_manifest_numeric_fields(manifest)
    mesh_check = validate_manifest_meshes(manifest, manifest_path.parent)
    preflight_errors = manifest_check["errors"] + numeric_check["errors"] + mesh_check["errors"]
    if preflight_errors:
        return _write_preflight_failure(out_dir, preview_dir, asset_name, manifest_path, preflight_errors)

    qa_cfg = numeric_check["qa"]
    max_gap_m = qa_cfg["max_parent_gap_m"]
    max_ov_ratio = qa_cfg["max_part_overlap_ratio"]
    resolved_meshes = mesh_check["resolved_meshes"]

    bpy.ops.wm.read_factory_settings(use_empty=True)
    parts_by_id: dict[str, bpy.types.Object] = {}
    local_meshes: dict[str, tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]] = {}
    part_bvhs: dict[str, Any] = {}

    # Compute an order-independent float64 frame origin & per-part offsets before creating meshes.
    # Each part keeps rotation baked in local vertices while `location_m` offsets are added in
    # Python float64 (never rounded through Blender float32 vertices), making contact QA strictly
    # invariant to part declaration order and distant world offsets.
    _origin, part_locations, part_offsets = compute_order_independent_frame(manifest.get("parts", []))

    try:
        for part in manifest.get("parts", []):
            pid = str(part["id"]).strip()
            ob = create_part_object(part, resolved_meshes, bake_location=False)
            parts_by_id[pid] = ob
            if len(ob.data.vertices) == 0:
                raise MeshImportError(f"empty_mesh: part={pid} has 0 vertices")
            local_meshes[pid] = extract_world_mesh(ob)
    except MeshImportError as exc:
        # Abort before exporting so existing Models/ artifacts are never overwritten
        return _write_preflight_failure(out_dir, preview_dir, asset_name, manifest_path, [str(exc)])

    if not parts_by_id:
        return _write_preflight_failure(out_dir, preview_dir, asset_name, manifest_path, ["empty_manifest: defined 0 parts"])

    # Compute pre-grounding float64 AABBs & a single shared grounding shift across all parts
    pre_aabbs = {
        pid: aabb_from_vertices_and_triangles(apply_float64_offset(verts, part_offsets[pid]), tris)
        for pid, (verts, tris) in local_meshes.items()
    }
    pre_z_min = min(bb[0][2] for bb in pre_aabbs.values())

    grounded_offsets = {
        pid: (off[0], off[1], off[2] - pre_z_min)
        for pid, off in part_offsets.items()
    }
    qa_verts_by_id = {
        pid: apply_float64_offset(verts, grounded_offsets[pid])
        for pid, (verts, _tris) in local_meshes.items()
    }
    post_aabbs_tuples = {
        pid: aabb_from_vertices_and_triangles(qa_verts_by_id[pid], local_meshes[pid][1])
        for pid in parts_by_id
    }
    post_mins = [a[0] for a in post_aabbs_tuples.values()]
    post_maxs = [a[1] for a in post_aabbs_tuples.values()]
    g_min = Vector((min(v[0] for v in post_mins), min(v[1] for v in post_mins), min(v[2] for v in post_mins)))
    g_max = Vector((max(v[0] for v in post_maxs), max(v[1] for v in post_maxs), max(v[2] for v in post_maxs)))

    failures: list[str] = []
    warnings: list[str] = []
    contacts: list[dict[str, Any]] = []
    total_tris = 0

    # Verify positive area and build reusable per-part BVH from grounded float64 vertices
    # strictly over positive-area triangles so zero-area stray triangles cannot forge false contact.
    bvh_errors: dict[str, str] = {}
    for pid, ob in parts_by_id.items():
        try:
            verts = qa_verts_by_id[pid]
            tris = local_meshes[pid][1]
            total_tris += len(tris)
            area_ok, area_err = validate_mesh_has_positive_area(verts, tris, pid)
            if not area_ok and area_err is not None:
                failures.append(area_err)
                bvh_errors[pid] = area_err
                continue
            pos_tris, deg_count = filter_positive_area_triangles(verts, tris)
            pruned_pre = int(ob.get("__mvqa_pruned_degenerate_faces", 0))
            total_excluded = pruned_pre + deg_count
            if total_excluded > 0:
                warnings.append(
                    f"degenerate_triangles_excluded: part={pid} excluded={total_excluded} positive={len(pos_tris)}"
                )
            part_bvhs[pid] = build_mesh_bvh(verts, pos_tris)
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
        cres = evaluate_part_contact(
            part_id=pid,
            parent_id=parent_id,
            child_bvh=part_bvhs[pid],
            parent_bvh=part_bvhs[parent_id],
            child_aabb=post_aabbs_tuples[pid],
            parent_aabb=post_aabbs_tuples[parent_id],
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

    geom_qa = evaluate_assembly_geometry(post_aabbs_tuples, qa_cfg)
    failures.extend(geom_qa["failures"])

    # Determine final QA verdict BEFORE exporting or touching any accepted Models/ / Preview/ outputs
    verdict = "FAIL" if failures else ("WARN" if warnings else "PASS")
    report: dict[str, Any] = {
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
            "glb": None,
            "fbx": None,
            "preview_sheet": None,
        },
        "failures": failures,
        "warnings": warnings,
    }
    if verdict == "FAIL":
        # Preserve any previously accepted Models/ and Preview/ outputs; write only the new QA report under lock
        return _write_locked_report(out_dir, preview_dir, report)

    # Export GLB, FBX & 4-view preview into a same-filesystem staging dir, then commit atomically with rollback
    glb_out = models_dir / f"{asset_name}_Assembled.glb"
    fbx_out = models_dir / f"{asset_name}_Assembled.fbx"
    preview_sheet = preview_dir / "assembly_4view.png"

    out_dir.mkdir(parents=True, exist_ok=True)
    stage_root = Path(tempfile.mkdtemp(prefix="_stage_asm_", dir=out_dir))
    stage_models = stage_root / "Models"
    stage_preview = stage_root / "Preview"
    stage_tmp = stage_root / "tiles"
    stage_backup = stage_root / "backup"
    for d in (stage_models, stage_preview, stage_tmp):
        d.mkdir(parents=True, exist_ok=True)

    stage_glb = stage_models / f"{asset_name}_Assembled.glb"
    stage_fbx = stage_models / f"{asset_name}_Assembled.fbx"
    stage_sheet = stage_preview / "assembly_4view.png"

    preserved_backup_dir: Path | None = None
    try:
        bpy.ops.object.select_all(action="DESELECT")
        for ob in parts_by_id.values():
            ob.select_set(True)
        bpy.context.view_layer.objects.active = next(iter(parts_by_id.values()))

        # Decompose each part's float64 target translation (wx, wy, gz) into an exact float32
        # node translation plus a float64 residual applied to a temporary export mesh copy,
        # preventing float32 node rounding from distorting gaps at distant coordinates (+/-4,096 m).
        saved_world_mats = {pid: ob.matrix_world.copy() for pid, ob in parts_by_id.items()}
        saved_mesh_data: dict[str, bpy.types.Mesh] = {}
        temp_export_meshes: list[bpy.types.Mesh] = []
        expected_uv_counts = {pid: len(ob.data.uv_layers) for pid, ob in parts_by_id.items()}
        expected_local_extents: dict[str, float] = {}
        for pid, (lverts, _ltris) in local_meshes.items():
            expected_local_extents[pid] = max(
                (max(abs(v[0]), abs(v[1]), abs(v[2])) for v in lverts),
                default=0.0,
            )
        expected_world_aabbs = {
            pid: (
                (
                    post_aabbs_tuples[pid][0][0] + _origin[0],
                    post_aabbs_tuples[pid][0][1] + _origin[1],
                    post_aabbs_tuples[pid][0][2],
                ),
                (
                    post_aabbs_tuples[pid][1][0] + _origin[0],
                    post_aabbs_tuples[pid][1][1] + _origin[1],
                    post_aabbs_tuples[pid][1][2],
                ),
            )
            for pid in parts_by_id
        }
        expected_contacts = {
            (str(c["part"]), str(c["parent"])): float(c["mesh_gap_m"])
            for c in contacts
            if c.get("mesh_gap_m") is not None
        }
        try:
            for pid, ob in parts_by_id.items():
                wx, wy, _wz = part_locations[pid]
                gz = grounded_offsets[pid][2]
                node_f32, residual = split_float32_translation((wx, wy, gz))
                ob.matrix_world = Matrix.Translation(Vector(node_f32))
                if any(r != 0.0 for r in residual):
                    rx, ry, rz = residual
                    orig_me = ob.data
                    saved_mesh_data[pid] = orig_me
                    scratch_me = orig_me.copy()
                    for v in scratch_me.vertices:
                        v.co = Vector((float(v.co.x) + rx, float(v.co.y) + ry, float(v.co.z) + rz))
                    scratch_me.update()
                    ob.data = scratch_me
                    temp_export_meshes.append(scratch_me)
            bpy.context.view_layer.update()

            ret_glb = bpy.ops.export_scene.gltf(
                filepath=str(stage_glb), export_format="GLB", use_selection=True, export_yup=True
            )
            if not isinstance(ret_glb, set) or "FINISHED" not in ret_glb:
                raise RuntimeError(f"GLB exporter did not finish cleanly: {ret_glb!r}")

            ret_fbx = bpy.ops.export_scene.fbx(
                filepath=str(stage_fbx), use_selection=True, axis_forward="-Z", axis_up="Y"
            )
            if not isinstance(ret_fbx, set) or "FINISHED" not in ret_fbx:
                raise RuntimeError(f"FBX exporter did not finish cleanly: {ret_fbx!r}")
        finally:
            for pid, orig_me in saved_mesh_data.items():
                parts_by_id[pid].data = orig_me
            for scratch_me in temp_export_meshes:
                bpy.data.meshes.remove(scratch_me)
            for pid, ob in parts_by_id.items():
                ob.matrix_world = saved_world_mats[pid]
            bpy.context.view_layer.update()

        # Place parts in the grounded local frame matching g_min/g_max for 4-view Cycles preview
        preview_failures: list[str] = []
        try:
            for pid, ob in parts_by_id.items():
                ob.matrix_world = Matrix.Translation(Vector(grounded_offsets[pid]))
            bpy.context.view_layer.update()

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
            md = max(dims.x, dims.y, dims.z, 1e-3)
            for lname, dv, e_mul in [("Key", (1.2, -1.4, 1.5), 140.0), ("Fill", (-1.4, -1.0, 1.1), 80.0)]:
                ld = bpy.data.lights.new(lname, type="AREA")
                ld.size = md * 1.3
                ld.energy = e_mul * (md ** 2)
                lo = bpy.data.objects.new(lname, ld)
                bpy.context.collection.objects.link(lo)
                lo.location = center + Vector(dv) * md
                lo.rotation_euler = (center - lo.location).to_track_quat("-Z", "Y").to_euler()

            cam_d = bpy.data.cameras.new("AsmCam")
            cam_d.sensor_width = 36.0
            cam_d.sensor_fit = "AUTO"
            cam_o = bpy.data.objects.new("AsmCam", cam_d)
            bpy.context.collection.objects.link(cam_o)
            scene.camera = cam_o

            g_min_t = (float(g_min.x), float(g_min.y), float(g_min.z))
            g_max_t = (float(g_max.x), float(g_max.y), float(g_max.z))
            tiles: list[Path] = []
            for vn, ct, dv in [
                ("front", "ORTHO", (0.0, -1.0, 0.0)),
                ("side", "ORTHO", (1.0, 0.0, 0.0)),
                ("top", "ORTHO", (0.0, 0.0, 1.0)),
                ("hero", "PERSP", (0.75, -1.0, 0.55)),
            ]:
                up_t = (0.0, 1.0, 0.0) if vn == "top" else (0.0, 0.0, 1.0)
                framing = compute_preview_camera_framing(
                    g_min_t,
                    g_max_t,
                    dv,
                    up_t,
                    is_ortho=(ct == "ORTHO"),
                    fill=0.88,
                    lens_mm=50.0,
                    sensor_mm=36.0,
                    aspect=1.0,
                )
                if not framing["in_frustum"]:
                    preview_failures.append(
                        f"preview_framing_clipped: view={vn} clip=({framing['clip_start']:.6g},{framing['clip_end']:.6g}) "
                        f"depth=({framing['min_depth']:.6g},{framing['max_depth']:.6g}) "
                        f"ndc_max=({framing['ndc_x_max']:.4f},{framing['ndc_y_max']:.4f})"
                    )
                cam_d.type = ct
                cam_d.clip_start = float(framing["clip_start"])
                cam_d.clip_end = float(framing["clip_end"])
                if ct == "ORTHO":
                    cam_d.ortho_scale = float(framing["ortho_scale"])
                else:
                    cam_d.lens = 50.0
                aim_cam(cam_o, Vector(framing["location"]), Vector(framing["target"]), Vector(framing["up"]))
                out_p = stage_tmp / f"asm_{vn}.png"
                scene.render.filepath = str(out_p)
                bpy.ops.render.render(write_still=True)
                tiles.append(out_p)
            save_grid(tiles, stage_sheet, cols=2, rows=2)
        finally:
            for pid, ob in parts_by_id.items():
                ob.matrix_world = saved_world_mats[pid]
            bpy.context.view_layer.update()

        # Mandatory pre-publish re-import QA on BOTH staged GLB and staged FBX in isolated empty scenes.
        # Any precision drift, missing/shifted part, or single-format export fault fails closed BEFORE
        # touching any previously accepted Models/ or Preview/ outputs.
        reimport_glb = _verify_exported_assembly_reimport(
            fmt="glb",
            filepath=stage_glb,
            manifest_parts=list(manifest.get("parts", [])),
            qa_cfg=qa_cfg,
            expected_contacts=expected_contacts,
            expected_world_aabbs=expected_world_aabbs,
            expected_local_extents=expected_local_extents,
            expected_uv_counts=expected_uv_counts,
            expected_contact_count=manifest_check["expected_contact_count"],
        )
        reimport_fbx = _verify_exported_assembly_reimport(
            fmt="fbx",
            filepath=stage_fbx,
            manifest_parts=list(manifest.get("parts", [])),
            qa_cfg=qa_cfg,
            expected_contacts=expected_contacts,
            expected_world_aabbs=expected_world_aabbs,
            expected_local_extents=expected_local_extents,
            expected_uv_counts=expected_uv_counts,
            expected_contact_count=manifest_check["expected_contact_count"],
        )
        report["export_reimport_qa"] = {
            "glb": reimport_glb,
            "fbx": reimport_fbx,
        }
        post_export_failures = list(preview_failures) + reimport_glb["failures"] + reimport_fbx["failures"]
        if post_export_failures:
            report["verdict"] = "FAIL"
            report["failures"].extend(post_export_failures)
            report["outputs"] = {"glb": None, "fbx": None, "preview_sheet": None}
            return _write_locked_report(out_dir, preview_dir, report)

        # Stage the success QA report alongside GLB, FBX & preview sheet so all 4 files
        # commit together under one rollback transaction; if saving the report fails, all
        # pre-existing Models/ and Preview/ files are restored before recording a FAIL report.
        rep_out = preview_dir / "assembly_qa_report.json"
        stage_report = stage_preview / "assembly_qa_report.json"
        report["outputs"] = {
            "glb": str(glb_out),
            "fbx": str(fbx_out),
            "preview_sheet": str(preview_sheet),
        }
        serialized_ok = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        stage_report.write_text(serialized_ok, encoding="utf-8")

        # Separate lock acquisition failure from post-lock commit failure:
        # - Lock denial / timeout never retries the lock and never touches any shared final file.
        # - Post-lock commit, rollback, and failure-report writing complete within ONE held lock.
        try:
            with output_commit_lock(out_dir):
                try:
                    commit_staged_outputs(
                        {
                            "glb": (stage_glb, glb_out),
                            "fbx": (stage_fbx, fbx_out),
                            "preview_sheet": (stage_sheet, preview_sheet),
                            "qa_report": (stage_report, rep_out),
                        },
                        backup_dir=stage_backup,
                        acquire_lock=False,
                    )
                    print(
                        "@@ASSEMBLY@@"
                        + json.dumps({"verdict": report["verdict"], "report": str(rep_out)}, ensure_ascii=False, allow_nan=False)
                    )
                    return 0
                except RollbackIncompleteError as exc:
                    preserved_backup_dir = exc.preserved_backup_dir
                    report["verdict"] = "FAIL"
                    report["failures"].append(f"export_rollback_incomplete: {exc}")
                    report["outputs"] = {"glb": None, "fbx": None, "preview_sheet": None}
                    return _write_strict_report(preview_dir, report)
                except Exception as exc:
                    report["verdict"] = "FAIL"
                    report["failures"].append(f"export_commit_failed: {exc}")
                    report["outputs"] = {"glb": None, "fbx": None, "preview_sheet": None}
                    return _write_strict_report(preview_dir, report)
        except OutputCommitLockError as exc:
            return _emit_lock_failure(exc)
    except Exception as exc:
        report["verdict"] = "FAIL"
        report["failures"].append(f"export_commit_failed: {exc}")
        report["outputs"] = {"glb": None, "fbx": None, "preview_sheet": None}
        return _write_locked_report(out_dir, preview_dir, report)
    finally:
        if preserved_backup_dir is None:
            shutil.rmtree(stage_root, ignore_errors=True)
        else:
            for d in (stage_models, stage_preview, stage_tmp):
                shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
