"""Pure-Python assembly manifest validation, BVH mesh surface distance, and per-part geometry QA.

Separated from Blender (`bpy`) so headless unit tests, CLI manifest loaders, and CI can validate
all assembly rules without requiring a Blender runtime.
"""

from __future__ import annotations

import heapq
import math
from typing import Any, Mapping, Sequence

Vec3 = tuple[float, float, float]
AABB3 = tuple[Vec3, Vec3]
Box6 = tuple[float, float, float, float, float, float]
Tri3 = tuple[Vec3, Vec3, Vec3]

DEFAULT_GAP_EPS_M: float = 1e-7
_GEOM_EPS: float = 1e-12


def _as_vec3(v: Sequence[float]) -> Vec3:
    return (float(v[0]), float(v[1]), float(v[2]))


def _is_finite_vec3(v: Vec3) -> bool:
    return math.isfinite(v[0]) and math.isfinite(v[1]) and math.isfinite(v[2])


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dist_sq_pt(a: Vec3, b: Vec3) -> float:
    dx = a[0] - b[0]
    dy = a[1] - b[1]
    dz = a[2] - b[2]
    return dx * dx + dy * dy + dz * dz


def _box_dist_sq(a: Box6, b: Box6) -> float:
    dx = 0.0
    if a[3] < b[0]:
        dx = b[0] - a[3]
    elif b[3] < a[0]:
        dx = a[0] - b[3]
    dy = 0.0
    if a[4] < b[1]:
        dy = b[1] - a[4]
    elif b[4] < a[1]:
        dy = a[1] - b[4]
    dz = 0.0
    if a[5] < b[2]:
        dz = b[2] - a[5]
    elif b[5] < a[2]:
        dz = a[2] - b[5]
    return dx * dx + dy * dy + dz * dz


def _point_triangle_dist_sq(p: Vec3, a: Vec3, b: Vec3, c: Vec3) -> float:
    """Exact squared Euclidean distance from 3D point `p` to triangle `(a, b, c)` (Ericson §5.1.5)."""
    ab = _sub(b, a)
    ac = _sub(c, a)
    ap = _sub(p, a)
    d1 = _dot(ab, ap)
    d2 = _dot(ac, ap)
    if d1 <= 0.0 and d2 <= 0.0:
        return _dist_sq_pt(p, a)

    bp = _sub(p, b)
    d3 = _dot(ab, bp)
    d4 = _dot(ac, bp)
    if d3 >= 0.0 and d4 <= d3:
        return _dist_sq_pt(p, b)

    vc = d1 * d4 - d3 * d2
    if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
        denom = d1 - d3
        v = d1 / denom if denom > _GEOM_EPS else 0.0
        q = (a[0] + v * ab[0], a[1] + v * ab[1], a[2] + v * ab[2])
        return _dist_sq_pt(p, q)

    cp = _sub(p, c)
    d5 = _dot(ab, cp)
    d6 = _dot(ac, cp)
    if d6 >= 0.0 and d5 <= d6:
        return _dist_sq_pt(p, c)

    vb = d5 * d2 - d1 * d6
    if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
        denom = d2 - d6
        w = d2 / denom if denom > _GEOM_EPS else 0.0
        q = (a[0] + w * ac[0], a[1] + w * ac[1], a[2] + w * ac[2])
        return _dist_sq_pt(p, q)

    va = d3 * d6 - d5 * d4
    if va <= 0.0 and (d4 - d3) >= 0.0 and (d5 - d6) >= 0.0:
        denom = (d4 - d3) + (d5 - d6)
        w = (d4 - d3) / denom if denom > _GEOM_EPS else 0.0
        q = (b[0] + w * (c[0] - b[0]), b[1] + w * (c[1] - b[1]), b[2] + w * (c[2] - b[2]))
        return _dist_sq_pt(p, q)

    denom = va + vb + vc
    if denom <= _GEOM_EPS:
        # Degenerate triangle: fall back to minimum distance to its 3 edges
        return min(
            _point_segment_dist_sq(p, a, b),
            _point_segment_dist_sq(p, b, c),
            _point_segment_dist_sq(p, c, a),
        )
    v = vb / denom
    w = vc / denom
    q = (
        a[0] + ab[0] * v + ac[0] * w,
        a[1] + ab[1] * v + ac[1] * w,
        a[2] + ab[2] * v + ac[2] * w,
    )
    return _dist_sq_pt(p, q)


def _point_segment_dist_sq(p: Vec3, a: Vec3, b: Vec3) -> float:
    ab = _sub(b, a)
    ap = _sub(p, a)
    e = _dot(ap, ab)
    if e <= 0.0:
        return _dot(ap, ap)
    f = _dot(ab, ab)
    if e >= f:
        bp = _sub(p, b)
        return _dot(bp, bp)
    return max(0.0, _dot(ap, ap) - (e * e) / f)


def _segment_segment_dist_sq(p1: Vec3, q1: Vec3, p2: Vec3, q2: Vec3) -> float:
    """Exact squared Euclidean distance between 3D line segments [p1, q1] and [p2, q2] (Ericson §5.1.9)."""
    d1 = _sub(q1, p1)
    d2 = _sub(q2, p2)
    r = _sub(p1, p2)
    a = _dot(d1, d1)
    e = _dot(d2, d2)
    f = _dot(d2, r)

    if a <= _GEOM_EPS and e <= _GEOM_EPS:
        return _dot(r, r)
    if a <= _GEOM_EPS:
        s = 0.0
        t = min(1.0, max(0.0, f / e))
    else:
        c = _dot(d1, r)
        if e <= _GEOM_EPS:
            t = 0.0
            s = min(1.0, max(0.0, -c / a))
        else:
            b = _dot(d1, d2)
            denom = a * e - b * b
            if denom > _GEOM_EPS:
                s = min(1.0, max(0.0, (b * f - c * e) / denom))
            else:
                s = 0.0
            t = (b * s + f) / e
            if t < 0.0:
                t = 0.0
                s = min(1.0, max(0.0, -c / a))
            elif t > 1.0:
                t = 1.0
                s = min(1.0, max(0.0, (b - c) / a))

    c1 = (p1[0] + d1[0] * s, p1[1] + d1[1] * s, p1[2] + d1[2] * s)
    c2 = (p2[0] + d2[0] * t, p2[1] + d2[1] * t, p2[2] + d2[2] * t)
    return _dist_sq_pt(c1, c2)


def _segment_triangle_intersects(p0: Vec3, p1: Vec3, a: Vec3, b: Vec3, c: Vec3) -> bool:
    """Return True if segment [p0, p1] pierces triangle (a, b, c) (Möller-Trumbore)."""
    d = _sub(p1, p0)
    e1 = _sub(b, a)
    e2 = _sub(c, a)
    h = _cross(d, e2)
    det = _dot(e1, h)
    if abs(det) <= _GEOM_EPS:
        return False
    inv_det = 1.0 / det
    s = _sub(p0, a)
    u = inv_det * _dot(s, h)
    if u < -1e-9 or u > 1.0 + 1e-9:
        return False
    q = _cross(s, e1)
    v = inv_det * _dot(d, q)
    if v < -1e-9 or (u + v) > 1.0 + 1e-9:
        return False
    t = inv_det * _dot(e2, q)
    return -1e-9 <= t <= 1.0 + 1e-9


def triangle_triangle_dist_sq(tri_a: Tri3, tri_b: Tri3) -> float:
    """Exact squared Euclidean distance between two 3D triangles (0.0 if intersecting/touching)."""
    a0, a1, a2 = tri_a
    b0, b1, b2 = tri_b

    # Non-coplanar intersection check: any edge of one triangle piercing the other triangle
    if (
        _segment_triangle_intersects(a0, a1, b0, b1, b2)
        or _segment_triangle_intersects(a1, a2, b0, b1, b2)
        or _segment_triangle_intersects(a2, a0, b0, b1, b2)
        or _segment_triangle_intersects(b0, b1, a0, a1, a2)
        or _segment_triangle_intersects(b1, b2, a0, a1, a2)
        or _segment_triangle_intersects(b2, b0, a0, a1, a2)
    ):
        return 0.0

    # Vertex-to-triangle distances (6 checks; also catches coplanar containment as 0.0)
    best = _point_triangle_dist_sq(a0, b0, b1, b2)
    if best <= 1e-18:
        return 0.0
    for pt, target in (
        (a1, tri_b),
        (a2, tri_b),
        (b0, tri_a),
        (b1, tri_a),
        (b2, tri_a),
    ):
        d = _point_triangle_dist_sq(pt, target[0], target[1], target[2])
        if d < best:
            best = d
            if best <= 1e-18:
                return 0.0

    # Edge-to-edge distances (9 checks; catches skew edges & coplanar edge crossings as 0.0)
    edges_a = ((a0, a1), (a1, a2), (a2, a0))
    edges_b = ((b0, b1), (b1, b2), (b2, b0))
    for p1, q1 in edges_a:
        for p2, q2 in edges_b:
            d = _segment_segment_dist_sq(p1, q1, p2, q2)
            if d < best:
                best = d
                if best <= 1e-18:
                    return 0.0

    return best


class _BVHNode:
    __slots__ = ("box", "left", "right", "tri_indices")

    def __init__(
        self,
        box: Box6,
        left: _BVHNode | None = None,
        right: _BVHNode | None = None,
        tri_indices: tuple[int, ...] = (),
    ) -> None:
        self.box = box
        self.left = left
        self.right = right
        self.tri_indices = tri_indices


class MeshBVH:
    """Bounding Volume Hierarchy over a triangle mesh for exact surface-to-surface distance queries."""

    def __init__(self, triangles: list[Tri3], tri_boxes: list[Box6], root: _BVHNode) -> None:
        self.triangles = triangles
        self.tri_boxes = tri_boxes
        self.root = root

    @property
    def triangle_count(self) -> int:
        return len(self.triangles)


def build_mesh_bvh(
    vertices: Sequence[Sequence[float]],
    triangles: Sequence[Sequence[int]],
    *,
    leaf_size: int = 4,
) -> MeshBVH:
    """Build a reusable BVH from world-space vertices and triangle index triples."""
    if not vertices or not triangles:
        raise ValueError("Cannot build MeshBVH from an empty mesh (0 vertices or 0 triangles)")

    verts: list[Vec3] = []
    for idx, v in enumerate(vertices):
        vec = _as_vec3(v)
        if not _is_finite_vec3(vec):
            raise ValueError(f"Non-finite vertex coordinate at index {idx}: {vec}")
        verts.append(vec)

    n_verts = len(verts)
    tri_list: list[Tri3] = []
    tri_boxes: list[Box6] = []
    centroids: list[Vec3] = []
    for t_idx, tri in enumerate(triangles):
        i0, i1, i2 = int(tri[0]), int(tri[1]), int(tri[2])
        if not (0 <= i0 < n_verts and 0 <= i1 < n_verts and 0 <= i2 < n_verts):
            raise ValueError(f"Triangle {t_idx} index out of range: {(i0, i1, i2)} (n_verts={n_verts})")
        v0, v1, v2 = verts[i0], verts[i1], verts[i2]
        tri_list.append((v0, v1, v2))
        tri_boxes.append(
            (
                min(v0[0], v1[0], v2[0]),
                min(v0[1], v1[1], v2[1]),
                min(v0[2], v1[2], v2[2]),
                max(v0[0], v1[0], v2[0]),
                max(v0[1], v1[1], v2[1]),
                max(v0[2], v1[2], v2[2]),
            )
        )
        centroids.append(
            (
                (v0[0] + v1[0] + v2[0]) / 3.0,
                (v0[1] + v1[1] + v2[1]) / 3.0,
                (v0[2] + v1[2] + v2[2]) / 3.0,
            )
        )

    def _union_box(indices: list[int]) -> Box6:
        b0 = tri_boxes[indices[0]]
        x0, y0, z0, x1, y1, z1 = b0
        for i in indices[1:]:
            b = tri_boxes[i]
            if b[0] < x0:
                x0 = b[0]
            if b[1] < y0:
                y0 = b[1]
            if b[2] < z0:
                z0 = b[2]
            if b[3] > x1:
                x1 = b[3]
            if b[4] > y1:
                y1 = b[4]
            if b[5] > z1:
                z1 = b[5]
        return (x0, y0, z0, x1, y1, z1)

    def _build(indices: list[int]) -> _BVHNode:
        box = _union_box(indices)
        if len(indices) <= leaf_size:
            return _BVHNode(box=box, tri_indices=tuple(indices))
        spans = (box[3] - box[0], box[4] - box[1], box[5] - box[2])
        axis = 0 if (spans[0] >= spans[1] and spans[0] >= spans[2]) else (1 if spans[1] >= spans[2] else 2)
        indices.sort(key=lambda idx: centroids[idx][axis])
        mid = len(indices) // 2
        return _BVHNode(box=box, left=_build(indices[:mid]), right=_build(indices[mid:]))

    root = _build(list(range(len(tri_list))))
    return MeshBVH(triangles=tri_list, tri_boxes=tri_boxes, root=root)


def mesh_surface_distance(bvh_a: MeshBVH, bvh_b: MeshBVH) -> float:
    """Compute exact minimum Euclidean distance between two triangle mesh surfaces using BVH pruning.

    Returns 0.0 when surfaces intersect or touch. Never allocates all triangle pairs at once.
    """
    if bvh_a.triangle_count == 0 or bvh_b.triangle_count == 0:
        raise ValueError("Cannot compute mesh_surface_distance on an empty MeshBVH")

    tris_a, boxes_a = bvh_a.triangles, bvh_a.tri_boxes
    tris_b, boxes_b = bvh_b.triangles, bvh_b.tri_boxes

    best_sq = math.inf
    counter = 0
    heap: list[tuple[float, int, _BVHNode, _BVHNode]] = [
        (_box_dist_sq(bvh_a.root.box, bvh_b.root.box), counter, bvh_a.root, bvh_b.root)
    ]

    while heap:
        lb_sq, _, na, nb = heapq.heappop(heap)
        if lb_sq >= best_sq:
            break

        a_leaf = na.left is None
        b_leaf = nb.left is None
        if a_leaf and b_leaf:
            for ia in na.tri_indices:
                ba = boxes_a[ia]
                ta = tris_a[ia]
                for ib in nb.tri_indices:
                    if _box_dist_sq(ba, boxes_b[ib]) >= best_sq:
                        continue
                    d_sq = triangle_triangle_dist_sq(ta, tris_b[ib])
                    if d_sq < best_sq:
                        best_sq = d_sq
                        if best_sq == 0.0:
                            return 0.0
            continue

        # Decide which internal node to descend (prefer the non-leaf, or larger volume)
        if a_leaf:
            split_a = False
        elif b_leaf:
            split_a = True
        else:
            vol_a = (na.box[3] - na.box[0]) + (na.box[4] - na.box[1]) + (na.box[5] - na.box[2])
            vol_b = (nb.box[3] - nb.box[0]) + (nb.box[4] - nb.box[1]) + (nb.box[5] - nb.box[2])
            split_a = vol_a >= vol_b

        if split_a:
            assert na.left is not None and na.right is not None
            for child in (na.left, na.right):
                d_sq = _box_dist_sq(child.box, nb.box)
                if d_sq < best_sq:
                    counter += 1
                    heapq.heappush(heap, (d_sq, counter, child, nb))
        else:
            assert nb.left is not None and nb.right is not None
            for child in (nb.left, nb.right):
                d_sq = _box_dist_sq(na.box, child.box)
                if d_sq < best_sq:
                    counter += 1
                    heapq.heappush(heap, (d_sq, counter, na, child))

    if not math.isfinite(best_sq):
        raise ValueError("Failed to compute finite mesh surface distance")
    return math.sqrt(max(0.0, best_sq))


def aabb_gap_and_overlap_tuples(a_min: Sequence[float], a_max: Sequence[float], b_min: Sequence[float], b_max: Sequence[float]) -> tuple[float, float]:
    """Pure-Python AABB gap (m) and overlap volume ratio of the smaller AABB."""
    dx = max(0.0, max(float(a_min[0]) - float(b_max[0]), float(b_min[0]) - float(a_max[0])))
    dy = max(0.0, max(float(a_min[1]) - float(b_max[1]), float(b_min[1]) - float(a_max[1])))
    dz = max(0.0, max(float(a_min[2]) - float(b_max[2]), float(b_min[2]) - float(a_max[2])))
    gap = math.sqrt(dx * dx + dy * dy + dz * dz)

    ox = max(0.0, min(float(a_max[0]), float(b_max[0])) - max(float(a_min[0]), float(b_min[0])))
    oy = max(0.0, min(float(a_max[1]), float(b_max[1])) - max(float(a_min[1]), float(b_min[1])))
    oz = max(0.0, min(float(a_max[2]), float(b_max[2])) - max(float(a_min[2]), float(b_min[2])))
    ov_vol = ox * oy * oz
    vol_a = max(1e-12, (float(a_max[0]) - float(a_min[0])) * (float(a_max[1]) - float(a_min[1])) * (float(a_max[2]) - float(a_min[2])))
    vol_b = max(1e-12, (float(b_max[0]) - float(b_min[0])) * (float(b_max[1]) - float(b_min[1])) * (float(b_max[2]) - float(b_min[2])))
    return gap, ov_vol / min(vol_a, vol_b)


def evaluate_part_contact(
    *,
    part_id: str,
    parent_id: str,
    child_bvh: MeshBVH,
    parent_bvh: MeshBVH,
    child_aabb: tuple[Sequence[float], Sequence[float]],
    parent_aabb: tuple[Sequence[float], Sequence[float]],
    max_parent_gap_m: float,
    max_part_overlap_ratio: float,
    gap_eps_m: float = DEFAULT_GAP_EPS_M,
) -> dict[str, Any]:
    """Audit a single parent-child pair using exact mesh surface distance + AABB overlap warning."""
    aabb_gap_m, ov_ratio = aabb_gap_and_overlap_tuples(child_aabb[0], child_aabb[1], parent_aabb[0], parent_aabb[1])
    tol = float(max_parent_gap_m)
    failures: list[str] = []
    warnings: list[str] = []

    try:
        mesh_gap_m = mesh_surface_distance(child_bvh, parent_bvh)
    except Exception as exc:
        reason = f"unmeasurable_contact:{part_id}->{parent_id} reason={exc}"
        failures.append(reason)
        return {
            "contact": {
                "part": part_id,
                "parent": parent_id,
                "gap_m": None,
                "mesh_gap_m": None,
                "aabb_gap_m": round(aabb_gap_m, 7),
                "max_parent_gap_m": tol,
                "measurement_method": "mesh_triangle_bvh_distance",
                "overlap_ratio": round(ov_ratio, 4),
            },
            "failures": failures,
            "warnings": warnings,
        }

    if mesh_gap_m > tol + gap_eps_m:
        failures.append(
            f"floating_part:{part_id}->{parent_id} mesh_gap={mesh_gap_m:.6f}m > "
            f"max_parent_gap={tol:.6f}m (aabb_gap={aabb_gap_m:.6f}m)"
        )
    if ov_ratio > float(max_part_overlap_ratio):
        warnings.append(
            f"high_overlap:{part_id}->{parent_id} overlap_ratio={ov_ratio:.3f} > {max_part_overlap_ratio}"
        )

    return {
        "contact": {
            "part": part_id,
            "parent": parent_id,
            "gap_m": round(mesh_gap_m, 7),
            "mesh_gap_m": round(mesh_gap_m, 7),
            "aabb_gap_m": round(aabb_gap_m, 7),
            "max_parent_gap_m": tol,
            "measurement_method": "mesh_triangle_bvh_distance",
            "overlap_ratio": round(ov_ratio, 4),
        },
        "failures": failures,
        "warnings": warnings,
    }


def validate_manifest_parts(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Validate part IDs and parent references before mesh generation (order-independent).

    Allows parentless roots (parent omitted or None) and child-before-parent declarations.
    Rejects empty/non-string IDs, duplicate IDs, self-references, and undefined parent IDs.
    """
    errors: list[str] = []
    if not isinstance(manifest, Mapping):
        return {
            "ok": False,
            "errors": ["invalid_manifest: manifest root must be a mapping/object"],
            "part_ids": [],
            "expected_contact_count": 0,
        }

    raw_parts = manifest.get("parts")
    if not isinstance(raw_parts, list) or len(raw_parts) == 0:
        return {
            "ok": False,
            "errors": ["empty_manifest: 'parts' must be a non-empty list"],
            "part_ids": [],
            "expected_contact_count": 0,
        }

    defined_ids: set[str] = set()
    ordered_ids: list[str] = []
    valid_entries: list[tuple[str, Any]] = []

    # Pass 1: collect all valid unique IDs (supports child declared before parent)
    for idx, part in enumerate(raw_parts):
        if not isinstance(part, Mapping):
            errors.append(f"invalid_part: entry #{idx + 1} must be a mapping/object")
            continue
        raw_id = part.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            errors.append(f"invalid_part_id: entry #{idx + 1} has missing/empty id={raw_id!r}")
            continue
        pid = raw_id.strip()
        if pid in defined_ids:
            errors.append(f"duplicate_part_id: part={pid}")
            continue
        defined_ids.add(pid)
        ordered_ids.append(pid)
        valid_entries.append((pid, part.get("parent")))

    # Pass 2: validate all parent references against defined_ids
    expected_contacts = 0
    for pid, raw_parent in valid_entries:
        if raw_parent is None:
            continue
        if not isinstance(raw_parent, str) or not raw_parent.strip():
            errors.append(f"invalid_parent_id: part={pid} parent={raw_parent!r}")
            continue
        parent_id = raw_parent.strip()
        if parent_id == pid:
            errors.append(f"self_parent: part={pid} parent={parent_id}")
            continue
        if parent_id not in defined_ids:
            errors.append(f"missing_parent: part={pid} parent={parent_id}")
            continue
        expected_contacts += 1

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "part_ids": ordered_ids,
        "expected_contact_count": expected_contacts,
    }


def evaluate_assembly_geometry(
    part_aabbs: Mapping[str, tuple[Sequence[float], Sequence[float]]],
    qa_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate post-grounding world-space AABBs against overall and per-part QA rules.

    All numeric comparisons use full floating-point precision; rounding is applied only
    when formatting display strings and serializable report fields.
    """
    cfg = dict(qa_cfg or {})
    if not part_aabbs:
        return {
            "overall_min_m": [0.0, 0.0, 0.0],
            "overall_max_m": [0.0, 0.0, 0.0],
            "dimensions_m": [0.0, 0.0, 0.0],
            "z_min_m": 0.0,
            "parts": {},
            "checks": {},
            "failures": ["empty_assembly: no parts provided for geometry QA"],
        }

    normalized: dict[str, AABB3] = {}
    parts_report: dict[str, dict[str, Any]] = {}
    for pid, (raw_min, raw_max) in part_aabbs.items():
        p_min = _as_vec3(raw_min)
        p_max = _as_vec3(raw_max)
        normalized[str(pid)] = (p_min, p_max)
        size_raw = (p_max[0] - p_min[0], p_max[1] - p_min[1], p_max[2] - p_min[2])
        parts_report[str(pid)] = {
            "z_min_m": round(p_min[2], 6),
            "z_max_m": round(p_max[2], 6),
            "world_size_m": [round(size_raw[0], 6), round(size_raw[1], 6), round(size_raw[2], 6)],
        }

    all_mins = [a[0] for a in normalized.values()]
    all_maxs = [a[1] for a in normalized.values()]
    g_min = (
        min(v[0] for v in all_mins),
        min(v[1] for v in all_mins),
        min(v[2] for v in all_mins),
    )
    g_max = (
        max(v[0] for v in all_maxs),
        max(v[1] for v in all_maxs),
        max(v[2] for v in all_maxs),
    )
    dims = (g_max[0] - g_min[0], g_max[1] - g_min[1], g_max[2] - g_min[2])

    failures: list[str] = []
    checks: dict[str, Any] = {}

    # 1. Overall assembly ground check (measured from post-grounding world AABBs)
    max_z_abs = float(cfg.get("max_z_min_abs_m", 0.015))
    overall_ok = math.isfinite(g_min[2]) and abs(g_min[2]) <= max_z_abs
    overall_reason: str | None = None
    if not overall_ok:
        overall_reason = (
            f"ground_contact: overall z_min={g_min[2]:.6f}m expected=0.000000m "
            f"(tolerance={max_z_abs:.6f}m)"
        )
        failures.append(overall_reason)
    checks["overall_ground"] = {
        "passed": overall_ok,
        "measured_z_min_m": round(g_min[2], 6),
        "expected_z_min_m": 0.0,
        "tolerance_m": max_z_abs,
        "reason": overall_reason,
    }

    # 2. Optional part-specific ground contact check (e.g., ground_part: keyboard_base)
    if "ground_part" in cfg and cfg.get("ground_part") is not None:
        ground_part = str(cfg["ground_part"]).strip()
        ground_tol = float(cfg.get("ground_tolerance_m", 0.001))
        if not ground_part or ground_part not in normalized:
            reason = (
                f"missing_ground_part: part='{ground_part}' not found in assembled parts "
                f"{sorted(normalized.keys())}"
            )
            failures.append(reason)
            checks["ground_part"] = {
                "passed": False,
                "part": ground_part,
                "measured_z_min_m": None,
                "expected_z_min_m": 0.0,
                "tolerance_m": ground_tol,
                "reason": reason,
            }
        else:
            measured_z = normalized[ground_part][0][2]
            part_ground_ok = math.isfinite(measured_z) and abs(measured_z) <= ground_tol
            reason = None
            if not part_ground_ok:
                reason = (
                    f"part_ground_contact: part={ground_part} measured_z_min={measured_z:.6f}m "
                    f"expected=0.000000m (tolerance={ground_tol:.6f}m)"
                )
                failures.append(reason)
            checks["ground_part"] = {
                "passed": part_ground_ok,
                "part": ground_part,
                "measured_z_min_m": round(measured_z, 6),
                "expected_z_min_m": 0.0,
                "tolerance_m": ground_tol,
                "reason": reason,
            }

    # 3. Optional part-specific world-axis dimension check (e.g., dimension_part: hinge)
    if "dimension_part" in cfg and cfg.get("dimension_part") is not None:
        dim_part = str(cfg["dimension_part"]).strip()
        expected_raw = cfg.get("expected_world_size_m")
        size_tol = float(cfg.get("size_tolerance_m", 0.001))
        if not dim_part or dim_part not in normalized:
            reason = (
                f"missing_dimension_part: part='{dim_part}' not found in assembled parts "
                f"{sorted(normalized.keys())}"
            )
            failures.append(reason)
            checks["dimension_part"] = {
                "passed": False,
                "part": dim_part,
                "measured_world_size_m": None,
                "expected_world_size_m": expected_raw,
                "tolerance_m": size_tol,
                "reason": reason,
            }
        elif not (isinstance(expected_raw, (list, tuple)) and len(expected_raw) == 3):
            reason = (
                f"invalid_expected_world_size: part={dim_part} "
                f"expected_world_size_m={expected_raw!r} (expected 3 numbers [X, Y, Z])"
            )
            failures.append(reason)
            checks["dimension_part"] = {
                "passed": False,
                "part": dim_part,
                "measured_world_size_m": parts_report[dim_part]["world_size_m"],
                "expected_world_size_m": expected_raw,
                "tolerance_m": size_tol,
                "reason": reason,
            }
        else:
            p_min, p_max = normalized[dim_part]
            measured_size = (p_max[0] - p_min[0], p_max[1] - p_min[1], p_max[2] - p_min[2])
            expected_size = _as_vec3(expected_raw)
            bad_axes: list[str] = []
            if not _is_finite_vec3(measured_size) or not _is_finite_vec3(expected_size):
                bad_axes.append("non_finite")
            else:
                for axis_label, m_val, e_val in zip(("X", "Y", "Z"), measured_size, expected_size):
                    if abs(m_val - e_val) > size_tol:
                        bad_axes.append(f"{axis_label}={m_val:.6f}m!=expected {e_val:.6f}m")
            dim_ok = len(bad_axes) == 0
            reason = None
            if not dim_ok:
                reason = (
                    f"part_world_size: part={dim_part} "
                    f"measured={[round(v, 6) for v in measured_size]}m "
                    f"expected={[round(v, 6) for v in expected_size]}m "
                    f"mismatched=[{', '.join(bad_axes)}] (tolerance={size_tol:.6f}m)"
                )
                failures.append(reason)
            checks["dimension_part"] = {
                "passed": dim_ok,
                "part": dim_part,
                "measured_world_size_m": [round(v, 6) for v in measured_size],
                "expected_world_size_m": [round(v, 6) for v in expected_size],
                "tolerance_m": size_tol,
                "reason": reason,
            }

    return {
        "overall_min_m": [round(g_min[0], 6), round(g_min[1], 6), round(g_min[2], 6)],
        "overall_max_m": [round(g_max[0], 6), round(g_max[1], 6), round(g_max[2], 6)],
        "dimensions_m": [round(dims[0], 5), round(dims[1], 5), round(dims[2], 5)],
        "z_min_m": round(g_min[2], 6),
        "parts": parts_report,
        "checks": checks,
        "failures": failures,
    }
