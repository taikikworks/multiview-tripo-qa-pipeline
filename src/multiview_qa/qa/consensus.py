"""Specialist critic routing, cross-model consensus analysis, and ablation experiment metrics."""

from __future__ import annotations

from collections import Counter
from typing import Any, Sequence

from multiview_qa.qa.gate import _normalize_verdict

CATEGORY_SPECIALISTS: dict[str, list[str]] = {
    "humanoid": ["anatomy-critic", "topology-critic", "texture-critic", "rigging-critic", "export-critic", "game-ready-critic"],
    "quadruped": ["anatomy-critic", "topology-critic", "texture-critic", "rigging-critic", "export-critic", "game-ready-critic"],
    "dinosaur": ["anatomy-critic", "topology-critic", "texture-critic", "rigging-critic", "export-critic", "game-ready-critic"],
    "insect": ["anatomy-critic", "topology-critic", "texture-critic", "rigging-critic", "export-critic", "game-ready-critic"],
    "bird": ["anatomy-critic", "topology-critic", "texture-critic", "rigging-critic", "export-critic"],
    "fish": ["anatomy-critic", "topology-critic", "texture-critic", "rigging-critic", "export-critic"],
    "weapon": ["mechanical-critic", "topology-critic", "texture-critic", "export-critic"],
    "furniture": ["mechanical-critic", "topology-critic", "texture-critic", "export-critic"],
    "vehicle": ["mechanical-critic", "topology-critic", "texture-critic", "export-critic", "game-ready-critic"],
    "hard_surface": ["mechanical-critic", "topology-critic", "texture-critic", "export-critic", "game-ready-critic"],
    "architecture": ["mechanical-critic", "topology-critic", "texture-critic", "export-critic"],
    "engine_unity": ["topology-critic", "texture-critic", "export-critic", "game-ready-critic"],
    "engine_unreal": ["topology-critic", "texture-critic", "export-critic", "game-ready-critic"],
    "engine_godot": ["topology-critic", "texture-critic", "export-critic", "game-ready-critic"],
    "engine_web": ["topology-critic", "texture-critic", "export-critic", "game-ready-critic"],
    "engine_mobile": ["topology-critic", "texture-critic", "export-critic", "game-ready-critic"],
}


def select_specialists(category: str, *, rigged: bool = False) -> list[str]:
    """Select only relevant specialist critics for the category to avoid unnecessary token cost."""
    base = list(CATEGORY_SPECIALISTS.get(category.lower(), ["topology-critic", "texture-critic", "export-critic"]))
    if rigged and "rigging-critic" not in base:
        base.append("rigging-critic")
    if not rigged and category.lower() in ("hard_surface", "engine_unity", "engine_unreal", "engine_mobile"):
        base = [c for c in base if c != "rigging-critic"]
    return base


def evaluate_cross_model_panel(
    votes: list[dict[str, Any]],
    *,
    expected_agents: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Analyze agreement and ballot integrity across homogeneous or heterogeneous model panels.

    Each vote dict: {"agent": "A", "model": "gemini-2.5-pro", "verdict": "PASS"|"FAIL", "reason": "..."}
    """
    if not votes:
        return {
            "valid": False,
            "unanimous_pass": False,
            "pass_count": 0,
            "fail_count": 0,
            "invalid_count": 0,
            "panel_size": 0,
            "unique_models": [],
            "heterogeneous": False,
            "agreement_rate": 0.0,
            "dissenting_models": [],
            "validation_errors": ["Empty vote list"],
        }

    errors: list[str] = []
    passes: list[dict[str, Any]] = []
    fails: list[dict[str, Any]] = []
    invalids: list[dict[str, Any]] = []
    agent_ids: list[str] = []

    for idx, v in enumerate(votes):
        aid = v.get("agent")
        if not isinstance(aid, str) or not aid.strip():
            errors.append(f"Vote #{idx + 1} missing non-empty 'agent' ID")
        else:
            agent_ids.append(aid.strip())
        nv = _normalize_verdict(v.get("verdict"))
        if nv == "PASS":
            passes.append(v)
        elif nv == "FAIL":
            fails.append(v)
        else:
            invalids.append(v)
            errors.append(f"Vote #{idx + 1} ({aid or 'unknown'}) has invalid verdict={v.get('verdict')!r}")

    dups = sorted(a for a, c in Counter(agent_ids).items() if c > 1)
    if dups:
        errors.append(f"Duplicate agent IDs in panel: {dups}")

    if expected_agents is not None:
        exp_set = {str(a).strip() for a in expected_agents}
        if len(votes) != len(expected_agents):
            errors.append(f"Expected {len(expected_agents)} votes, got {len(votes)}")
        missing = sorted(exp_set - set(agent_ids))
        extra = sorted(set(agent_ids) - exp_set)
        if missing:
            errors.append(f"Missing expected agents: {missing}")
        if extra:
            errors.append(f"Unexpected agents: {extra}")

    models = sorted({str(v.get("model", "unknown")) for v in votes})
    majority_is_pass = len(passes) >= len(fails)
    agreement = max(len(passes), len(fails)) / float(len(votes))
    dissent = [str(v.get("model", v.get("agent", "unknown"))) for v in (fails if majority_is_pass else passes)]
    valid = len(errors) == 0

    return {
        "valid": valid,
        "unanimous_pass": valid and len(fails) == 0 and len(invalids) == 0 and len(passes) == len(votes),
        "pass_count": len(passes),
        "fail_count": len(fails),
        "invalid_count": len(invalids),
        "panel_size": len(votes),
        "unique_models": models,
        "heterogeneous": len(models) > 1,
        "agreement_rate": round(agreement, 4),
        "dissenting_models": dissent,
        "validation_errors": errors,
    }


def evaluate_ablation_experiment(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate Condition A-F benchmark records against independent ground-truth labels."""
    by_cond: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        by_cond.setdefault(str(rec["condition"]), []).append(rec)

    summary: dict[str, dict[str, Any]] = {}
    for cond, items in sorted(by_cond.items()):
        tp = sum(1 for r in items if r["ground_truth_defective"] and r["gate_rejected"])
        fn = sum(1 for r in items if r["ground_truth_defective"] and not r["gate_rejected"])
        fp = sum(1 for r in items if (not r["ground_truth_defective"]) and r["gate_rejected"])
        tn = sum(1 for r in items if (not r["ground_truth_defective"]) and not r["gate_rejected"])

        n = len(items)
        tpr = tp / (tp + fn) if (tp + fn) > 0 else 1.0
        fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
        fnr = fn / (tp + fn) if (tp + fn) > 0 else 0.0
        prec = tp / (tp + fp) if (tp + fp) > 0 else 1.0
        f1 = (2 * prec * tpr / (prec + tpr)) if (prec + tpr) > 0 else 0.0

        passed_good = tn
        total_credits = sum(float(r.get("credits", 0.0)) for r in items)
        summary[cond] = {
            "samples": n,
            "tp": tp,
            "fp": fp,
            "tn": tn,
            "fn": fn,
            "defect_detection_rate": round(tpr, 4),
            "false_pass_rate": round(fnr, 4),
            "false_reject_rate": round(fpr, 4),
            "f1_score": round(f1, 4),
            "pass_rate": round((tn + fn) / max(1, n), 4),
            "avg_retries": round(sum(float(r.get("retries", 0)) for r in items) / max(1, n), 3),
            "human_intervention_rate": round(sum(1 for r in items if r.get("human_intervened")) / max(1, n), 4),
            "avg_duration_s": round(sum(float(r.get("duration_s", 0.0)) for r in items) / max(1, n), 2),
            "avg_credits": round(total_credits / max(1, n), 2),
            "credits_per_good_pass": round(total_credits / passed_good, 2) if passed_good > 0 else None,
        }
    return {"conditions": summary}
