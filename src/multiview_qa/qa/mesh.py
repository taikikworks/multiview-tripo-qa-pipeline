"""Quantitative 3D mesh QA inspector (Pure-Python GLB/OBJ + optional Blender bmesh backend).

Enables `multiview-qa inspect model.glb --preset unity` even without Blender installed,
while automatically using Blender headless bmesh + BVHTree for FBX or deep inspection.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import struct
import subprocess
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

import numpy as np

from multiview_qa.config import load_preset

_GLTF_COMPONENT_FMT = {
    5120: ("b", 1),
    5121: ("B", 1),
    5122: ("h", 2),
    5123: ("H", 2),
    5125: ("I", 4),
    5126: ("f", 4),
}
_GLTF_TYPE_COUNT = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def _read_glb_accessor(gltf: dict[str, Any], bin_blob: bytes, acc_idx: int) -> np.ndarray:
    acc = gltf["accessors"][acc_idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    comp_type = acc["componentType"]
    fmt_char, comp_bytes = _GLTF_COMPONENT_FMT[comp_type]
    num_comps = _GLTF_TYPE_COUNT[acc["type"]]
    count = acc["count"]
    byte_offset = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = bv.get("byteStride") or (comp_bytes * num_comps)
    dtype = np.dtype("<" + fmt_char)

    if stride == comp_bytes * num_comps:
        arr = np.frombuffer(bin_blob, dtype=dtype, count=count * num_comps, offset=byte_offset)
        return arr.reshape((count, num_comps)) if num_comps > 1 else arr.copy()

    out = np.empty((count, num_comps), dtype=dtype)
    for i in range(count):
        off = byte_offset + i * stride
        out[i] = np.frombuffer(bin_blob, dtype=dtype, count=num_comps, offset=off)
    return out[:, 0] if num_comps == 1 else out


def _quat_to_mat4(q: list[float]) -> np.ndarray:
    x, y, z, w = q
    m = np.eye(4, dtype=np.float64)
    m[0, 0] = 1 - 2 * (y * y + z * z)
    m[0, 1] = 2 * (x * y - z * w)
    m[0, 2] = 2 * (x * z + y * w)
    m[1, 0] = 2 * (x * y + z * w)
    m[1, 1] = 1 - 2 * (x * x + z * z)
    m[1, 2] = 2 * (y * z - x * w)
    m[2, 0] = 2 * (x * z - y * w)
    m[2, 1] = 2 * (y * z + x * w)
    m[2, 2] = 1 - 2 * (x * x + y * y)
    return m


def _node_local_matrix(node: dict[str, Any]) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], dtype=np.float64).reshape((4, 4), order="F")
    t = np.eye(4, dtype=np.float64)
    if "translation" in node:
        t[:3, 3] = node["translation"]
    r = _quat_to_mat4(node["rotation"]) if "rotation" in node else np.eye(4, dtype=np.float64)
    s = np.eye(4, dtype=np.float64)
    if "scale" in node:
        s[0, 0], s[1, 1], s[2, 2] = node["scale"]
    return t @ r @ s


def load_glb_geometry(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise ValueError(f"Not a valid binary GLB file: {path}")
    _, version, total_len = struct.unpack_from("<4sII", raw, 0)
    if version != 2 or total_len > len(raw):
        raise ValueError(f"Unsupported or truncated GLB v{version}: {path}")

    off = 12
    gltf_json: dict[str, Any] | None = None
    bin_blob = b""
    while off + 8 <= total_len:
        chunk_len, chunk_type = struct.unpack_from("<II", raw, off)
        off += 8
        chunk_data = raw[off : off + chunk_len]
        off += chunk_len
        if chunk_type == 0x4E4F534A:  # JSON
            gltf_json = json.loads(chunk_data.decode("utf-8"))
        elif chunk_type == 0x004E4942:  # BIN
            bin_blob = chunk_data
    if gltf_json is None:
        raise ValueError(f"GLB missing JSON chunk: {path}")

    nodes = gltf_json.get("nodes", [])
    parent_map: dict[int, int] = {}
    for idx, nd in enumerate(nodes):
        for ch in nd.get("children", []):
            parent_map[ch] = idx

    world_mats: dict[int, np.ndarray] = {}

    def get_world(idx: int) -> np.ndarray:
        if idx in world_mats:
            return world_mats[idx]
        loc = _node_local_matrix(nodes[idx])
        if idx in parent_map:
            loc = get_world(parent_map[idx]) @ loc
        world_mats[idx] = loc
        return loc

    all_verts: list[np.ndarray] = []
    all_tris: list[np.ndarray] = []
    all_uvs: list[np.ndarray] = []
    uv_present = True
    vert_offset = 0

    mesh_instances: list[tuple[int, np.ndarray]] = []
    for idx, nd in enumerate(nodes):
        if "mesh" in nd:
            mesh_instances.append((nd["mesh"], get_world(idx)))
    if not mesh_instances:
        for midx in range(len(gltf_json.get("meshes", []))):
            mesh_instances.append((midx, np.eye(4, dtype=np.float64)))

    for midx, wmat in mesh_instances:
        mesh_def = gltf_json["meshes"][midx]
        for prim in mesh_def.get("primitives", []):
            attrs = prim.get("attributes", {})
            if "POSITION" not in attrs:
                continue
            pos = _read_glb_accessor(gltf_json, bin_blob, attrs["POSITION"]).astype(np.float64)
            hom = np.concatenate([pos, np.ones((len(pos), 1), dtype=np.float64)], axis=1)
            wpos = (hom @ wmat.T)[:, :3]
            all_verts.append(wpos)

            if "TEXCOORD_0" in attrs:
                uv = _read_glb_accessor(gltf_json, bin_blob, attrs["TEXCOORD_0"]).astype(np.float64)
                all_uvs.append(uv)
            else:
                uv_present = False
                all_uvs.append(np.zeros((len(pos), 2), dtype=np.float64))

            if "indices" in prim:
                idx_arr = _read_glb_accessor(gltf_json, bin_blob, prim["indices"]).astype(np.int64)
            else:
                idx_arr = np.arange(len(pos), dtype=np.int64)
            n_tri = len(idx_arr) // 3
            if n_tri > 0:
                all_tris.append(idx_arr[: n_tri * 3].reshape((n_tri, 3)) + vert_offset)
            vert_offset += len(pos)

    verts = np.vstack(all_verts) if all_verts else np.zeros((0, 3), dtype=np.float64)
    tris = np.vstack(all_tris) if all_tris else np.zeros((0, 3), dtype=np.int64)
    uvs = np.vstack(all_uvs) if all_uvs else np.zeros((0, 2), dtype=np.float64)
    return {
        "verts": verts,
        "tris": tris,
        "uvs": uvs if uv_present and len(verts) > 0 else None,
        "up_axis": "Y",
        "materials_count": len(gltf_json.get("materials", [])),
        "textures_count": len(gltf_json.get("images", [])),
    }


def load_obj_geometry(path: Path) -> dict[str, Any]:
    verts = []
    uv_pool = []
    tris = []
    tri_uvs = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        if parts[0] == "v" and len(parts) >= 4:
            verts.append([float(parts[1]), float(parts[2]), float(parts[3])])
        elif parts[0] == "vt" and len(parts) >= 3:
            uv_pool.append([float(parts[1]), float(parts[2])])
        elif parts[0] == "f" and len(parts) >= 4:
            face_v = []
            face_vt = []
            for tok in parts[1:]:
                sp = tok.split("/")
                face_v.append(int(sp[0]) - 1)
                face_vt.append(int(sp[1]) - 1 if len(sp) > 1 and sp[1] else -1)
            for i in range(1, len(face_v) - 1):
                tris.append([face_v[0], face_v[i], face_v[i + 1]])
                tri_uvs.append([face_vt[0], face_vt[i], face_vt[i + 1]])

    v_arr = np.array(verts, dtype=np.float64) if verts else np.zeros((0, 3), dtype=np.float64)
    t_arr = np.array(tris, dtype=np.int64) if tris else np.zeros((0, 3), dtype=np.int64)
    uv_arr = None
    if uv_pool and tri_uvs and all(u >= 0 for t in tri_uvs for u in t):
        uv_arr = np.zeros((len(v_arr), 2), dtype=np.float64)
        for tv, tu in zip(tris, tri_uvs):
            for vi, ui in zip(tv, tu):
                if 0 <= vi < len(uv_arr) and 0 <= ui < len(uv_pool):
                    uv_arr[vi] = uv_pool[ui]
    return {
        "verts": v_arr,
        "tris": t_arr,
        "uvs": uv_arr,
        "up_axis": "Y",
        "materials_count": 0,
        "textures_count": 0,
    }


def _compute_uv_stats(verts: np.ndarray, tris: np.ndarray, uvs: np.ndarray | None, grid_res: int = 256) -> dict[str, Any]:
    if uvs is None or len(tris) == 0:
        return {
            "uv_present": False,
            "uv_coverage_ratio": 0.0,
            "uv_overlap_ratio": 0.0,
            "texel_density_cv": None,
        }
    counts = np.zeros((grid_res, grid_res), dtype=np.int32)
    ratios: list[float] = []
    # 3D & UV triangle areas
    v0 = verts[tris[:, 0]]
    v1 = verts[tris[:, 1]]
    v2 = verts[tris[:, 2]]
    area3d = 0.5 * np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)

    uv0 = uvs[tris[:, 0]]
    uv1 = uvs[tris[:, 1]]
    uv2 = uvs[tris[:, 2]]
    area2d = 0.5 * np.abs((uv1[:, 0] - uv0[:, 0]) * (uv2[:, 1] - uv0[:, 1]) - (uv2[:, 0] - uv0[:, 0]) * (uv1[:, 1] - uv0[:, 1]))
    valid = (area3d > 1e-10) & (area2d > 1e-10)
    if valid.any():
        td = np.sqrt(area2d[valid] / area3d[valid])
        mean_td = float(td.mean())
        cv = float(td.std() / mean_td) if mean_td > 1e-9 else 0.0
    else:
        cv = None

    for i in range(len(tris)):
        x0, y0 = uv0[i, 0] * (grid_res - 1), (1.0 - uv0[i, 1]) * (grid_res - 1)
        x1, y1 = uv1[i, 0] * (grid_res - 1), (1.0 - uv1[i, 1]) * (grid_res - 1)
        x2, y2 = uv2[i, 0] * (grid_res - 1), (1.0 - uv2[i, 1]) * (grid_res - 1)
        min_x = max(0, int(math.floor(min(x0, x1, x2))))
        max_x = min(grid_res - 1, int(math.ceil(max(x0, x1, x2))))
        min_y = max(0, int(math.floor(min(y0, y1, y2))))
        max_y = min(grid_res - 1, int(math.ceil(max(y0, y1, y2))))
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
    return {
        "uv_present": True,
        "uv_coverage_ratio": round(occ / float(grid_res * grid_res), 5),
        "uv_overlap_ratio": round(ov / float(max(1, occ)), 5),
        "texel_density_cv": round(cv, 4) if cv is not None else None,
    }


def analyze_geometry_pure_python(geom: dict[str, Any]) -> dict[str, Any]:
    verts: np.ndarray = geom["verts"]
    tris: np.ndarray = geom["tris"]
    uvs: np.ndarray | None = geom["uvs"]
    n_verts = len(verts)
    n_tris = len(tris)

    if n_verts == 0 or n_tris == 0:
        return {
            "vertices": n_verts,
            "triangles": n_tris,
            "empty": True,
        }

    # Raw index-level boundary count (includes glTF UV/normal seam splits)
    raw_edge_counts: dict[tuple[int, int], int] = defaultdict(int)
    used_verts = np.zeros(n_verts, dtype=bool)
    for a, b, c in tris.tolist():
        used_verts[a] = used_verts[b] = used_verts[c] = True
        for u, v in ((a, b), (b, c), (c, a)):
            e = (u, v) if u < v else (v, u)
            raw_edge_counts[e] += 1
    raw_split_edges = sum(1 for c in raw_edge_counts.values() if c == 1)
    loose_verts = int((~used_verts).sum())

    # Spatial-welded geometric topology (eliminates glTF UV/normal seam false positives)
    quant = np.rint(verts * 100000.0).astype(np.int64)
    pos_to_wid: dict[tuple[int, int, int], int] = {}
    vid_to_wid = np.empty(n_verts, dtype=np.int64)
    for i, key in enumerate(map(tuple, quant.tolist())):
        wid = pos_to_wid.get(key)
        if wid is None:
            wid = len(pos_to_wid)
            pos_to_wid[key] = wid
        vid_to_wid[i] = wid

    wtris = vid_to_wid[tris]
    edge_counts: dict[tuple[int, int], int] = defaultdict(int)
    adj_tris: dict[tuple[int, int], list[int]] = defaultdict(list)
    for ti, (a, b, c) in enumerate(wtris.tolist()):
        if a == b or b == c or c == a:
            continue
        for u, v in ((a, b), (b, c), (c, a)):
            e = (u, v) if u < v else (v, u)
            edge_counts[e] += 1
            adj_tris[e].append(ti)

    total_edges = len(edge_counts)
    boundary_edges = sum(1 for c in edge_counts.values() if c == 1)
    non_manifold_gt2_edges = sum(1 for c in edge_counts.values() if c > 2)
    non_manifold_edges = boundary_edges + non_manifold_gt2_edges

    # Degenerate faces & outward normal orientation estimate
    v0 = verts[tris[:, 0]]
    v1 = verts[tris[:, 1]]
    v2 = verts[tris[:, 2]]
    cross = np.cross(v1 - v0, v2 - v0)
    areas = 0.5 * np.linalg.norm(cross, axis=1)
    degenerate_faces = int((areas < 1e-10).sum())

    # Signed volume test (meaningful for mostly-closed meshes)
    signed_vol = float(np.sum(np.einsum("ij,ij->i", v0, cross)) / 6.0)
    inverted_winding_suspected = (boundary_edges / max(1, total_edges) < 0.05) and (signed_vol < -1e-6)

    # Disconnected islands via BFS over welded geometric edge adjacency
    visited_tri = np.zeros(n_tris, dtype=bool)
    islands = 0
    for start in range(n_tris):
        if visited_tri[start]:
            continue
        islands += 1
        q = deque([start])
        visited_tri[start] = True
        while q:
            cur = q.popleft()
            a, b, c = wtris[cur].tolist()
            for u, v in ((a, b), (b, c), (c, a)):
                if u == v:
                    continue
                e = (u, v) if u < v else (v, u)
                for nxt in adj_tris[e]:
                    if not visited_tri[nxt]:
                        visited_tri[nxt] = True
                        q.append(nxt)

    bmin = verts.min(axis=0)
    bmax = verts.max(axis=0)
    dims = bmax - bmin
    if geom.get("up_axis") == "Y":
        ground_min = float(bmin[1])
        height_m = float(dims[1])
        dims_xyz = [round(float(dims[0]), 5), round(float(dims[2]), 5), round(float(dims[1]), 5)]
    else:
        ground_min = float(bmin[2])
        height_m = float(dims[2])
        dims_xyz = [round(float(dims[0]), 5), round(float(dims[1]), 5), round(float(dims[2]), 5)]

    uv_stats = _compute_uv_stats(verts, tris, uvs)

    return {
        "backend": "pure_python",
        "vertices": n_verts,
        "welded_vertices": len(pos_to_wid),
        "triangles": n_tris,
        "edges": total_edges,
        "raw_split_edges": raw_split_edges,
        "boundary_edges": boundary_edges,
        "non_manifold_gt2_edges": non_manifold_gt2_edges,
        "non_manifold_edges": non_manifold_edges,
        "non_manifold_ratio": round(non_manifold_edges / max(1, total_edges), 5),
        "degenerate_faces": degenerate_faces,
        "loose_vertices": loose_verts,
        "loose_edges": 0,
        "disconnected_islands": islands,
        "inverted_winding_suspected": bool(inverted_winding_suspected),
        "self_intersecting_faces": None,
        "dimensions_m": dims_xyz,
        "height_m": round(height_m, 5),
        "ground_min_m": round(ground_min, 6),
        "materials_count": geom.get("materials_count", 0),
        "textures_count": geom.get("textures_count", 0),
        **uv_stats,
    }


def _find_blender(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit if Path(explicit).is_file() else None
    env_b = os.environ.get("BLENDER_EXE", "").strip()
    if env_b and Path(env_b).is_file():
        return env_b
    return shutil.which("blender")


def _run_blender_worker(model_path: Path, blender_exe: str) -> dict[str, Any]:
    worker = Path(__file__).resolve().parent.parent / "blender" / "mesh_inspect_worker.py"
    cmd = [
        blender_exe,
        "-b",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "-P",
        str(worker),
        "--",
        "--model",
        str(model_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise RuntimeError(f"Blender mesh_inspect_worker failed (rc={proc.returncode}):\n{proc.stderr[-800:]}")
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("@@MESH_QA@@"):
            return json.loads(line[len("@@MESH_QA@@") :])
    raise RuntimeError(f"Blender mesh_inspect_worker did not emit @@MESH_QA@@ JSON:\n{proc.stdout[-500:]}")


def evaluate_mesh_metrics(metrics: dict[str, Any], preset_cfg: dict[str, Any]) -> dict[str, Any]:
    qa = preset_cfg.get("qa", {})
    geo = preset_cfg.get("geometry", {})
    target_tris = int(preset_cfg.get("target_tris", 35000))
    allow_open = bool(geo.get("allow_open_boundaries", True))

    checks: list[dict[str, Any]] = []
    failures: list[str] = []
    warnings: list[str] = []

    def check(name: str, passed: bool, detail: str, severity: str = "FAIL") -> None:
        checks.append({"name": name, "passed": passed, "severity": severity, "detail": detail})
        if not passed:
            (failures if severity == "FAIL" else warnings).append(f"{name}: {detail}")

    if metrics.get("empty"):
        check("non_empty_mesh", False, "Mesh contains 0 vertices or 0 triangles")
        return {"verdict": "FAIL", "score_10": 0.0, "checks": checks, "failures": failures, "warnings": warnings}

    check("triangle_budget", metrics["triangles"] <= int(target_tris * 1.05), f"{metrics['triangles']} <= {target_tris}")

    # Separate open boundary allowance from strict >2-face non-manifold errors
    strict_nm = metrics.get("non_manifold_gt2_edges", 0)
    nm_ratio = metrics["non_manifold_ratio"]
    max_nm_ratio = float(qa.get("max_non_manifold_ratio", 0.15))
    if allow_open:
        check("non_manifold_ratio", nm_ratio <= max_nm_ratio, f"ratio={nm_ratio:.4f} (max={max_nm_ratio:.2f}), gt2={strict_nm}")
    else:
        check("watertight_manifold", nm_ratio <= max_nm_ratio, f"non_manifold={metrics['non_manifold_edges']} (ratio={nm_ratio:.4f})")

    check("degenerate_faces", metrics["degenerate_faces"] <= int(qa.get("max_degenerate_faces", 50)), f"count={metrics['degenerate_faces']}")
    check("loose_vertices", metrics["loose_vertices"] <= int(qa.get("max_loose_verts", 0)), f"count={metrics['loose_vertices']}")
    check("face_orientation", not metrics.get("inverted_winding_suspected", False), f"inverted={metrics.get('inverted_winding_suspected')}")
    check(
        "ground_contact",
        abs(metrics["ground_min_m"]) <= float(qa.get("max_z_min_abs_m", 0.015)),
        f"ground_min={metrics['ground_min_m']}m",
        severity="WARN",
    )

    if metrics.get("uv_present"):
        check(
            "uv_overlap",
            metrics["uv_overlap_ratio"] <= float(qa.get("max_uv_overlap_ratio", 0.05)),
            f"overlap={metrics['uv_overlap_ratio']:.4f}",
            severity="WARN",
        )
        check(
            "uv_coverage",
            metrics["uv_coverage_ratio"] >= float(qa.get("min_uv_coverage", 0.30)),
            f"coverage={metrics['uv_coverage_ratio']:.4f}",
            severity="WARN",
        )
    else:
        check("uv_present", False, "No UV coordinates found", severity="WARN")

    if metrics.get("self_intersecting_faces") is not None:
        check(
            "self_intersection",
            metrics["self_intersecting_faces"] == 0,
            f"intersecting_pairs={metrics['self_intersecting_faces']}",
            severity="WARN",
        )

    # Score out of 10
    score = 10.0 - len(failures) * 2.2 - len(warnings) * 0.6
    score = round(max(0.0, min(10.0, score)), 2)
    verdict = "FAIL" if failures else ("WARN" if warnings else "PASS")
    return {"verdict": verdict, "score_10": score, "checks": checks, "failures": failures, "warnings": warnings}


def inspect_mesh(
    model_path: Path,
    *,
    preset: str | Path | dict[str, Any] | None = "unity",
    blender_exe: str | None = None,
    prefer_blender: bool = False,
) -> dict[str, Any]:
    path = Path(model_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Model file not found: {path}")
    cfg = load_preset(preset) if not isinstance(preset, dict) else preset
    ext = path.suffix.lower()

    resolved_blender = _find_blender(blender_exe)
    if (ext == ".fbx" or prefer_blender) and resolved_blender:
        metrics = _run_blender_worker(path, resolved_blender)
    elif ext == ".glb":
        metrics = analyze_geometry_pure_python(load_glb_geometry(path))
    elif ext == ".obj":
        metrics = analyze_geometry_pure_python(load_obj_geometry(path))
    elif resolved_blender:
        metrics = _run_blender_worker(path, resolved_blender)
    else:
        raise RuntimeError(
            f"Format '{ext}' requires Blender for inspection (install Blender or pass --blender). "
            "Pure-Python mode supports .glb and .obj directly."
        )

    eval_res = evaluate_mesh_metrics(metrics, cfg)
    return {
        "model": str(path),
        "preset": cfg.get("name", "default"),
        "verdict": eval_res["verdict"],
        "score_10": eval_res["score_10"],
        "metrics": metrics,
        "checks": eval_res["checks"],
        "failures": eval_res["failures"],
        "warnings": eval_res["warnings"],
    }
