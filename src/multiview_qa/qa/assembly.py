"""Pure-Python part-level grounding & world-dimension QA for assembled multi-part models.

Separated from Blender (`bpy`) so unit tests and headless CI can validate all
assembly QA rules without requiring a Blender runtime.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

AABB3 = tuple[tuple[float, float, float], tuple[float, float, float]]


def _as_vec3(v: Sequence[float]) -> tuple[float, float, float]:
    return (float(v[0]), float(v[1]), float(v[2]))


def _is_finite_vec3(v: tuple[float, float, float]) -> bool:
    return all(math.isfinite(c) for c in v)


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
