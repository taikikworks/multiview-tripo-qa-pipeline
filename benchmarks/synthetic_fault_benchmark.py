"""Synthetic fault-injection benchmark for measuring quantitative mesh QA accuracy (zero API cost).

Generates controlled clean + defect-injected meshes (open holes, loose vertices,
degenerate faces, inverted winding, triangle budget overflow) and measures:
- Defect detection rate (TPR / Recall)
- False pass rate (FNR / defect leakage)
- False reject rate (FPR)
- F1 score
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from multiview_qa.qa.consensus import evaluate_ablation_experiment
from multiview_qa.qa.mesh import inspect_mesh


def _build_icosphere_like_obj(
    *,
    segs: int = 16,
    rings: int = 10,
    drop_faces: int = 0,
    add_loose: int = 0,
    add_degenerate: int = 0,
    invert_winding: bool = False,
) -> str:
    verts: list[tuple[float, float, float]] = [(0.0, 0.0, 0.0)]
    uvs: list[tuple[float, float]] = [(0.5, 0.0)]
    for ri in range(1, rings):
        phi = math.pi * ri / rings
        y = 0.5 * (1.0 - math.cos(phi))  # Y-up, ground_min = 0.0, height = 1.0
        r = 0.45 * math.sin(phi)
        for si in range(segs):
            theta = 2.0 * math.pi * si / segs
            verts.append((r * math.cos(theta), y, r * math.sin(theta)))
            uvs.append(((si + 0.5) / (segs + 1), ri / rings))
    top_idx = len(verts)
    verts.append((0.0, 1.0, 0.0))
    uvs.append((0.5, 1.0))

    faces: list[tuple[int, int, int]] = []
    # Bottom fan (outward facing for Y-up)
    for si in range(segs):
        a = 1 + si
        b = 1 + (si + 1) % segs
        faces.append((0, a, b))
    # Middle rings
    for ri in range(rings - 2):
        r0 = 1 + ri * segs
        r1 = 1 + (ri + 1) * segs
        for si in range(segs):
            sn = (si + 1) % segs
            v00, v01 = r0 + si, r0 + sn
            v10, v11 = r1 + si, r1 + sn
            faces.append((v00, v10, v11))
            faces.append((v00, v11, v01))
    # Top fan
    last_ring = 1 + (rings - 2) * segs
    for si in range(segs):
        a = last_ring + si
        b = last_ring + (si + 1) % segs
        faces.append((a, top_idx, b))

    if drop_faces > 0:
        faces = faces[drop_faces:]
    if invert_winding:
        faces = [(a, c, b) for (a, b, c) in faces]
    for _ in range(add_degenerate):
        faces.append((1, 1, 2))
    for i in range(add_loose):
        verts.append((2.0 + i * 0.1, 2.0, 2.0))
        uvs.append((0.0, 0.0))

    lines = [f"v {x:.6f} {y:.6f} {z:.6f}" for (x, y, z) in verts]
    lines += [f"vt {u:.6f} {v:.6f}" for (u, v) in uvs]
    lines += [f"f {a+1}/{a+1} {b+1}/{b+1} {c+1}/{c+1}" for (a, b, c) in faces]
    return "\n".join(lines) + "\n"


def run_synthetic_fault_benchmark() -> dict[str, Any]:
    cases = [
        {"name": "clean_baseline_01", "preset": "quadruped", "defective": False, "kwargs": {"segs": 16, "rings": 10}},
        {"name": "clean_baseline_02", "preset": "mobile", "defective": False, "kwargs": {"segs": 20, "rings": 12}},
        {"name": "fault_open_holes", "preset": "quadruped", "defective": True, "kwargs": {"segs": 16, "rings": 10, "drop_faces": 18}},
        {"name": "fault_loose_vertices", "preset": "quadruped", "defective": True, "kwargs": {"segs": 16, "rings": 10, "add_loose": 5}},
        {"name": "fault_degenerate_faces", "preset": "quadruped", "defective": True, "kwargs": {"segs": 16, "rings": 10, "add_degenerate": 80}},
        {"name": "fault_inverted_winding", "preset": "quadruped", "defective": True, "kwargs": {"segs": 16, "rings": 10, "invert_winding": True}},
        {"name": "fault_budget_overflow", "preset": "mobile", "defective": True, "kwargs": {"segs": 110, "rings": 55}},
    ]

    details: list[dict[str, Any]] = []
    ablation_records: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for case in cases:
            obj_p = root / f"{case['name']}.obj"
            obj_p.write_text(_build_icosphere_like_obj(**case["kwargs"]), encoding="utf-8")
            res = inspect_mesh(obj_p, preset=case["preset"])
            rejected = res["verdict"] == "FAIL"
            details.append(
                {
                    "case": case["name"],
                    "preset": case["preset"],
                    "ground_truth_defective": case["defective"],
                    "qa_verdict": res["verdict"],
                    "qa_rejected": rejected,
                    "correct": rejected == case["defective"],
                    "failures": res["failures"],
                }
            )
            ablation_records.append(
                {
                    "asset": case["name"],
                    "condition": "quantitative_mesh_qa",
                    "ground_truth_defective": case["defective"],
                    "gate_rejected": rejected,
                    "retries": 0,
                    "human_intervened": False,
                    "duration_s": 0.1,
                    "credits": 0.0,
                }
            )

    summary = evaluate_ablation_experiment(ablation_records)["conditions"]["quantitative_mesh_qa"]
    return {"summary": summary, "cases": details}


def main() -> int:
    res = run_synthetic_fault_benchmark()
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["summary"]["f1_score"] >= 0.99 else 1


if __name__ == "__main__":
    raise SystemExit(main())
