"""Headless Blender 5.2+ bmesh + BVHTree mesh QA inspector worker."""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import deque
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    return ap.parse_args(argv)


def main() -> int:
    args = parse_args()
    path = Path(args.model).resolve()
    ext = path.suffix.lower()

    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext == ".glb" or ext == ".gltf":
        bpy.ops.import_scene.gltf(filepath=str(path))
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(path))
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=str(path))
    else:
        raise RuntimeError(f"Unsupported model extension: {ext}")

    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    if not meshes:
        print("@@MESH_QA@@" + json.dumps({"backend": "blender_bmesh", "empty": True, "vertices": 0, "triangles": 0}))
        return 0

    bpy.ops.object.select_all(action="DESELECT")
    for m in meshes:
        m.data.transform(m.matrix_world.copy())
        m.matrix_world = Matrix.Identity(4)
        m.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    ob = bpy.context.view_layer.objects.active
    me = ob.data

    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.triangulate(bm, faces=bm.faces[:])
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()

    n_verts_raw = len(bm.verts)
    raw_split_edges = sum(1 for e in bm.edges if e.is_boundary)
    loose_verts = sum(1 for v in bm.verts if len(v.link_faces) == 0)
    loose_edges = sum(1 for e in bm.edges if len(e.link_faces) == 0)

    # Weld spatial duplicates on a temporary topology copy so glTF UV seam splits don't masquerade as holes
    bm_geo = bm.copy()
    bmesh.ops.remove_doubles(bm_geo, verts=bm_geo.verts[:], dist=1e-5)
    bm_geo.verts.ensure_lookup_table()
    bm_geo.edges.ensure_lookup_table()
    bm_geo.faces.ensure_lookup_table()

    n_verts_welded = len(bm_geo.verts)
    n_edges = len(bm_geo.edges)
    n_tris = len(bm_geo.faces)
    boundary_edges = sum(1 for e in bm_geo.edges if e.is_boundary)
    gt2_edges = sum(1 for e in bm_geo.edges if len(e.link_faces) > 2)
    nm_edges = sum(1 for e in bm_geo.edges if not e.is_manifold)
    degen_faces = sum(1 for f in bm_geo.faces if f.calc_area() < 1e-10)
    signed_vol = bm_geo.calc_volume(signed=True)
    inverted = (boundary_edges / max(1, n_edges) < 0.05) and (signed_vol < -1e-6)

    # Disconnected face islands on welded geometric topology
    visited = set()
    islands = 0
    for f in bm_geo.faces:
        if f.index in visited:
            continue
        islands += 1
        q = deque([f])
        visited.add(f.index)
        while q:
            cur = q.popleft()
            for e in cur.edges:
                for lf in e.link_faces:
                    if lf.index not in visited:
                        visited.add(lf.index)
                        q.append(lf)

    # Self-intersection check (exact BVHTree overlap excluding adjacent faces)
    self_intersections = 0
    if n_tris <= 60000:
        bvh = BVHTree.FromBMesh(bm_geo, epsilon=1e-6)
        pairs = bvh.overlap(bvh)
        for f1_i, f2_i in pairs:
            if f1_i >= f2_i:
                continue
            f1 = bm_geo.faces[f1_i]
            f2 = bm_geo.faces[f2_i]
            vset1 = {v.index for v in f1.verts}
            if any(v.index in vset1 for v in f2.verts):
                continue
            self_intersections += 1
    else:
        self_intersections = None
    bm_geo.free()

    # Bounds
    pts = [v.co for v in bm.verts]
    bmin = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    bmax = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    dims = bmax - bmin

    # UV coverage / overlap / texel density CV
    uv_layer = bm.loops.layers.uv.active
    uv_present = uv_layer is not None
    uv_cov = 0.0
    uv_ov = 0.0
    td_cv = None
    if uv_layer is not None:
        res = 256
        counts = np.zeros((res, res), dtype=np.int32)
        tds = []
        for f in bm.faces:
            if len(f.loops) != 3:
                continue
            u0, v0 = f.loops[0][uv_layer].uv
            u1, v1 = f.loops[1][uv_layer].uv
            u2, v2 = f.loops[2][uv_layer].uv
            a3 = f.calc_area()
            a2 = 0.5 * abs((u1 - u0) * (v2 - v0) - (u2 - u0) * (v1 - v0))
            if a3 > 1e-10 and a2 > 1e-10:
                tds.append(math.sqrt(a2 / a3))
            x0, y0 = u0 * (res - 1), (1.0 - v0) * (res - 1)
            x1, y1 = u1 * (res - 1), (1.0 - v1) * (res - 1)
            x2, y2 = u2 * (res - 1), (1.0 - v2) * (res - 1)
            min_x, max_x = max(0, int(math.floor(min(x0, x1, x2)))), min(res - 1, int(math.ceil(max(x0, x1, x2))))
            min_y, max_y = max(0, int(math.floor(min(y0, y1, y2)))), min(res - 1, int(math.ceil(max(y0, y1, y2))))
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
            counts[min_y : max_y + 1, min_x : max_x + 1][inside] += 1
        occ = int((counts > 0).sum())
        ov = int((counts > 1).sum())
        uv_cov = round(occ / float(res * res), 5)
        uv_ov = round(ov / float(max(1, occ)), 5)
        if tds:
            arr = np.array(tds, dtype=np.float64)
            m = float(arr.mean())
            td_cv = round(float(arr.std() / m), 4) if m > 1e-9 else 0.0

    bm.free()

    mats_cnt = len([m for m in me.materials if m is not None])
    tex_cnt = len(bpy.data.images)
    out = {
        "backend": "blender_bmesh",
        "vertices": n_verts_raw,
        "welded_vertices": n_verts_welded,
        "triangles": n_tris,
        "edges": n_edges,
        "raw_split_edges": raw_split_edges,
        "boundary_edges": boundary_edges,
        "non_manifold_gt2_edges": gt2_edges,
        "non_manifold_edges": nm_edges,
        "non_manifold_ratio": round(nm_edges / max(1, n_edges), 5),
        "degenerate_faces": degen_faces,
        "loose_vertices": loose_verts,
        "loose_edges": loose_edges,
        "disconnected_islands": islands,
        "inverted_winding_suspected": bool(inverted),
        "self_intersecting_faces": self_intersections,
        "dimensions_m": [round(dims.x, 5), round(dims.y, 5), round(dims.z, 5)],
        "height_m": round(dims.z, 5),
        "ground_min_m": round(bmin.z, 6),
        "materials_count": mats_cnt,
        "textures_count": tex_cnt,
        "uv_present": uv_present,
        "uv_coverage_ratio": uv_cov,
        "uv_overlap_ratio": uv_ov,
        "texel_density_cv": td_cv,
    }
    print("@@MESH_QA@@" + json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
