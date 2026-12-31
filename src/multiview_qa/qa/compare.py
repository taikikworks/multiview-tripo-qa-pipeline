"""Deep mesh comparison & geometric diagnostics (surface deviation, silhouette IoU, thin geometry)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np

from multiview_qa.qa.mesh import load_glb_geometry, load_obj_geometry


def _load_any_pure(path: Path) -> dict[str, Any]:
    ext = path.suffix.lower()
    if ext == ".glb":
        return load_glb_geometry(path)
    if ext == ".obj":
        return load_obj_geometry(path)
    raise ValueError(f"Pure-Python comparator supports .glb and .obj (got {ext})")


def _sample_surface_points(verts: np.ndarray, tris: np.ndarray, max_points: int = 3000) -> np.ndarray:
    """Deterministic surface sampling (vertices + edge midpoints + triangle centroids)."""
    if len(tris) == 0:
        return verts[:max_points]
    v0 = verts[tris[:, 0]]
    v1 = verts[tris[:, 1]]
    v2 = verts[tris[:, 2]]
    centroids = (v0 + v1 + v2) / 3.0
    m01 = 0.5 * (v0 + v1)
    m12 = 0.5 * (v1 + v2)
    m20 = 0.5 * (v2 + v0)
    pts = np.vstack([verts, centroids, m01, m12, m20])
    if len(pts) <= max_points:
        return pts
    idx = np.linspace(0, len(pts) - 1, max_points, dtype=np.int64)
    return pts[idx]


def _nearest_distances(src: np.ndarray, dst: np.ndarray, chunk: int = 512) -> np.ndarray:
    if len(src) == 0 or len(dst) == 0:
        return np.zeros((0,), dtype=np.float64)
    out = np.empty(len(src), dtype=np.float64)
    for i in range(0, len(src), chunk):
        s = src[i : i + chunk]
        diff = s[:, None, :] - dst[None, :, :]
        d2 = np.einsum("ijk,ijk->ij", diff, diff)
        out[i : i + chunk] = np.sqrt(np.min(d2, axis=1))
    return out


def _rasterize_ortho_silhouette(
    verts: np.ndarray,
    tris: np.ndarray,
    bmin: np.ndarray,
    bmax: np.ndarray,
    axes: tuple[int, int],
    res: int = 160,
) -> np.ndarray:
    """Project triangles orthographically onto a 2D plane (axes=(ax_u, ax_v))."""
    mask = np.zeros((res, res), dtype=bool)
    if len(tris) == 0:
        return mask
    au, av = axes
    span = float(max(bmax[au] - bmin[au], bmax[av] - bmin[av], 1e-6))
    pad = span * 0.05
    u0_min = float(bmin[au]) - pad
    v0_min = float(bmin[av]) - pad
    scale = (res - 1) / (span + 2.0 * pad)

    p0 = verts[tris[:, 0]]
    p1 = verts[tris[:, 1]]
    p2 = verts[tris[:, 2]]
    u0, v0 = (p0[:, au] - u0_min) * scale, (p0[:, av] - v0_min) * scale
    u1, v1 = (p1[:, au] - u0_min) * scale, (p1[:, av] - v0_min) * scale
    u2, v2 = (p2[:, au] - u0_min) * scale, (p2[:, av] - v0_min) * scale

    for i in range(len(tris)):
        x0, y0, x1, y1, x2, y2 = u0[i], v0[i], u1[i], v1[i], u2[i], v2[i]
        min_x = max(0, int(math.floor(min(x0, x1, x2))))
        max_x = min(res - 1, int(math.ceil(max(x0, x1, x2))))
        min_y = max(0, int(math.floor(min(y0, y1, y2))))
        max_y = min(res - 1, int(math.ceil(max(y0, y1, y2))))
        if max_x < min_x or max_y < min_y:
            continue
        denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(denom) < 1e-10:
            mask[min_y, min_x] = True
            continue
        xs = np.arange(min_x, max_x + 1, dtype=np.float32)[None, :] + 0.5
        ys = np.arange(min_y, max_y + 1, dtype=np.float32)[:, None] + 0.5
        w0 = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / denom
        w1 = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / denom
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-3) & (w1 >= -1e-3) & (w2 >= -1e-3)
        mask[min_y : max_y + 1, min_x : max_x + 1] |= inside
    return mask


def compute_thin_geometry_metrics(verts: np.ndarray, tris: np.ndarray) -> dict[str, Any]:
    """Detect needle/sliver triangles and thin cross-section regions."""
    if len(tris) == 0:
        return {"sliver_triangle_ratio": 0.0, "sliver_triangles": 0, "min_bbox_aspect_ratio": 1.0}
    v0 = verts[tris[:, 0]]
    v1 = verts[tris[:, 1]]
    v2 = verts[tris[:, 2]]
    e0 = np.linalg.norm(v1 - v0, axis=1)
    e1 = np.linalg.norm(v2 - v1, axis=1)
    e2 = np.linalg.norm(v0 - v2, axis=1)
    max_e = np.maximum(np.maximum(e0, e1), e2)
    area = 0.5 * np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
    # Altitude to longest edge: h = 2*area / max_e; aspect = max_e / h
    alt = (2.0 * area) / np.maximum(max_e, 1e-12)
    aspect = max_e / np.maximum(alt, 1e-12)
    slivers = int((aspect > 25.0).sum())

    dims = verts.max(axis=0) - verts.min(axis=0)
    max_dim = float(max(dims.max(), 1e-6))
    min_dim = float(dims.min())
    return {
        "sliver_triangles": slivers,
        "sliver_triangle_ratio": round(slivers / float(len(tris)), 5),
        "min_bbox_aspect_ratio": round(min_dim / max_dim, 5),
        "thin_sheet_warning": (min_dim / max_dim) < 0.04,
    }


def compare_meshes(
    reference_path: Path,
    candidate_path: Path,
    *,
    max_points: int = 2000,
    max_p95_pct: float = 1.5,
    min_silhouette_iou: float = 0.90,
) -> dict[str, Any]:
    """Compare high-poly reference vs decimated/LOD candidate for surface deviation & silhouette preservation."""
    ref = _load_any_pure(Path(reference_path))
    cand = _load_any_pure(Path(candidate_path))

    ref_pts = _sample_surface_points(ref["verts"], ref["tris"], max_points=max_points)
    cand_pts = _sample_surface_points(cand["verts"], cand["tris"], max_points=max_points)

    bmin = np.minimum(ref["verts"].min(axis=0), cand["verts"].min(axis=0))
    bmax = np.maximum(ref["verts"].max(axis=0), cand["verts"].max(axis=0))
    diag = float(np.linalg.norm(bmax - bmin))
    diag = max(diag, 1e-6)

    d_ref_to_cand = _nearest_distances(ref_pts, cand_pts)
    d_cand_to_ref = _nearest_distances(cand_pts, ref_pts)
    both = np.concatenate([d_ref_to_cand, d_cand_to_ref])

    hausdorff_m = float(both.max()) if len(both) else 0.0
    rms_m = float(np.sqrt(np.mean(both ** 2))) if len(both) else 0.0
    p95_m = float(np.percentile(both, 95)) if len(both) else 0.0

    hausdorff_pct = (hausdorff_m / diag) * 100.0
    rms_pct = (rms_m / diag) * 100.0
    p95_pct = (p95_m / diag) * 100.0

    # 3-axis orthographic silhouette IoU
    ious: dict[str, float] = {}
    for name, axes in [("xy", (0, 1)), ("yz", (1, 2)), ("xz", (0, 2))]:
        m_ref = _rasterize_ortho_silhouette(ref["verts"], ref["tris"], bmin, bmax, axes)
        m_cand = _rasterize_ortho_silhouette(cand["verts"], cand["tris"], bmin, bmax, axes)
        inter = int(np.logical_and(m_ref, m_cand).sum())
        union = int(np.logical_or(m_ref, m_cand).sum())
        ious[name] = round(inter / union, 5) if union > 0 else 1.0
    min_iou = min(ious.values())
    mean_iou = round(sum(ious.values()) / len(ious), 5)

    thin = compute_thin_geometry_metrics(cand["verts"], cand["tris"])

    failures: list[str] = []
    warnings: list[str] = []
    if p95_pct > max_p95_pct:
        failures.append(f"p95 surface deviation {p95_pct:.3f}% > {max_p95_pct:.2f}% of bbox diagonal")
    if min_iou < min_silhouette_iou:
        failures.append(f"min silhouette IoU {min_iou:.4f} < {min_silhouette_iou:.2f}")
    if thin["thin_sheet_warning"]:
        warnings.append(f"thin geometry detected (min/max bbox ratio={thin['min_bbox_aspect_ratio']})")
    if thin["sliver_triangle_ratio"] > 0.05:
        warnings.append(f"high sliver triangle ratio ({thin['sliver_triangle_ratio']:.3f})")

    verdict = "FAIL" if failures else ("WARN" if warnings else "PASS")
    return {
        "verdict": verdict,
        "reference": str(reference_path),
        "candidate": str(candidate_path),
        "reference_triangles": int(len(ref["tris"])),
        "candidate_triangles": int(len(cand["tris"])),
        "reduction_ratio": round(len(cand["tris"]) / max(1, len(ref["tris"])), 4),
        "surface_deviation": {
            "bbox_diagonal_m": round(diag, 5),
            "hausdorff_m": round(hausdorff_m, 6),
            "hausdorff_pct": round(hausdorff_pct, 4),
            "p95_m": round(p95_m, 6),
            "p95_pct": round(p95_pct, 4),
            "rms_m": round(rms_m, 6),
            "rms_pct": round(rms_pct, 4),
        },
        "silhouette_preservation": {
            "xy_iou": ious["xy"],
            "yz_iou": ious["yz"],
            "xz_iou": ious["xz"],
            "mean_iou": mean_iou,
            "min_iou": min_iou,
        },
        "thin_geometry": thin,
        "failures": failures,
        "warnings": warnings,
    }
