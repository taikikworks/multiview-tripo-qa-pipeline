"""Deterministic multi-agent consensus QA gate and state machine.

Implements:
- 3/3 unanimous blind panel evaluation (Phase 2)
- 3+1 unanimous blind + reference fidelity evaluation (Phase 3)
- Explicit separation of PASS vs HUMAN_APPROVED / ESCALATED / BUDGET_EXCEEDED
- Mandatory critic response completeness checking
- Automated blind image anonymization staging
- Persistent gate session state with retry caps and budget enforcement
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any


class GateStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    RETRY = "RETRY"
    REFERENCE_ISSUE = "REFERENCE_ISSUE"
    ESCALATED = "ESCALATED"
    HUMAN_APPROVED = "HUMAN_APPROVED"
    HUMAN_REJECTED = "HUMAN_REJECTED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    ABORTED = "ABORTED"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def stage_blind_images(source_images: list[Path], staging_dir: Path) -> dict[str, Any]:
    """Copy images to anonymized filenames (blind_01..N) to strip subject hints from critics."""
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    mapping: list[dict[str, str]] = []
    staged_paths: list[str] = []
    for idx, src in enumerate(source_images, 1):
        ext = src.suffix.lower() or ".png"
        dst = staging_dir / f"blind_{idx:02d}{ext}"
        shutil.copy2(src, dst)
        mapping.append({"blind_file": dst.name, "source_file": str(src)})
        staged_paths.append(str(dst))
    return {"staging_dir": str(staging_dir), "staged_paths": staged_paths, "internal_mapping": mapping}


def _normalize_verdict(v: str | None) -> str:
    if not v:
        return "MISSING"
    u = str(v).strip().upper()
    if u in ("OK", "PASS", "APPROVED"):
        return "PASS"
    if u in ("NG", "FAIL", "REJECTED"):
        return "FAIL"
    return u


def extract_retry_targets(critic_reports: list[dict[str, Any]]) -> list[str]:
    """Collect specific view names/parts flagged by critics to guide targeted regeneration."""
    targets: list[str] = []
    for rep in critic_reports:
        for key in ("failed_views", "target_views", "fix_targets"):
            vals = rep.get(key)
            if isinstance(vals, list):
                for item in vals:
                    s = str(item).strip()
                    if s and s not in targets:
                        targets.append(s)
    return targets


def evaluate_phase2_round(
    *,
    geometry_report: dict[str, Any] | None,
    blind_reports: list[dict[str, Any]],
    round_num: int,
    max_rounds: int = 3,
    expected_blind_agents: int = 3,
) -> dict[str, Any]:
    """Evaluate Phase 2 (Geometry Critic + 3-agent unanimous blind panel)."""
    reasons: list[str] = []
    if geometry_report is None:
        reasons.append("Missing required geometry critic report")
        geo_ok = False
    else:
        geo_ok = _normalize_verdict(geometry_report.get("verdict")) == "PASS"
        if not geo_ok:
            reasons.append(f"Geometry critic verdict={geometry_report.get('verdict')}")

    if len(blind_reports) < expected_blind_agents:
        reasons.append(f"Incomplete blind panel: got {len(blind_reports)}/{expected_blind_agents} responses")

    blind_ok_count = 0
    for idx, rep in enumerate(blind_reports):
        if _normalize_verdict(rep.get("verdict")) == "PASS":
            blind_ok_count += 1
        else:
            reasons.append(f"Blind critic #{idx + 1} ({rep.get('agent', 'unknown')}): {rep.get('reason', 'FAIL')}")

    all_passed = geo_ok and (len(blind_reports) >= expected_blind_agents) and (blind_ok_count == expected_blind_agents)
    if all_passed:
        status = GateStatus.PASS
    elif round_num >= max_rounds:
        status = GateStatus.ESCALATED
    else:
        status = GateStatus.RETRY

    return {
        "phase": "phase2_multiview",
        "round": round_num,
        "max_rounds": max_rounds,
        "status": status.value,
        "geometry_passed": geo_ok,
        "blind_ok_count": blind_ok_count,
        "expected_blind_agents": expected_blind_agents,
        "retry_targets": extract_retry_targets(blind_reports),
        "reasons": reasons,
        "evaluated_at": utc_now(),
    }


def evaluate_phase3_attempt(
    *,
    blind_reports: list[dict[str, Any]],
    reference_report: dict[str, Any] | None,
    attempt_num: int,
    max_attempts: int = 3,
    expected_blind_agents: int = 3,
    credits_spent: float = 0.0,
    max_credits: float | None = None,
) -> dict[str, Any]:
    """Evaluate Phase 3 (3-agent blind panel + 1-agent reference fidelity critic)."""
    reasons: list[str] = []
    if max_credits is not None and credits_spent > max_credits:
        return {
            "phase": "phase3_tripo",
            "attempt": attempt_num,
            "max_attempts": max_attempts,
            "status": GateStatus.BUDGET_EXCEEDED.value,
            "reasons": [f"Credits spent ({credits_spent}) exceeded budget ({max_credits})"],
            "evaluated_at": utc_now(),
        }

    if len(blind_reports) < expected_blind_agents:
        reasons.append(f"Incomplete blind panel: got {len(blind_reports)}/{expected_blind_agents} responses")

    blind_ok_count = 0
    for idx, rep in enumerate(blind_reports):
        if _normalize_verdict(rep.get("verdict")) == "PASS":
            blind_ok_count += 1
        else:
            reasons.append(f"Blind critic #{idx + 1} ({rep.get('agent', 'unknown')}): {rep.get('reason', 'FAIL')}")

    if reference_report is None:
        ref_ok = False
        reasons.append("Missing required reference fidelity critic report")
    else:
        ref_ok = _normalize_verdict(reference_report.get("verdict")) == "PASS"
        if not ref_ok:
            reasons.append(f"Reference critic verdict={reference_report.get('verdict')}: {reference_report.get('reason', '')}")

    unanimous = (
        len(blind_reports) >= expected_blind_agents
        and blind_ok_count == expected_blind_agents
        and ref_ok
    )

    if unanimous:
        status = GateStatus.PASS
    elif attempt_num >= max_attempts:
        status = GateStatus.ESCALATED
    elif blind_ok_count == expected_blind_agents and not ref_ok:
        status = GateStatus.REFERENCE_ISSUE
    else:
        status = GateStatus.RETRY

    return {
        "phase": "phase3_tripo",
        "attempt": attempt_num,
        "max_attempts": max_attempts,
        "status": status.value,
        "blind_ok_count": blind_ok_count,
        "expected_blind_agents": expected_blind_agents,
        "reference_passed": ref_ok,
        "retry_targets": extract_retry_targets(blind_reports + ([reference_report] if reference_report else [])),
        "reasons": reasons,
        "evaluated_at": utc_now(),
    }


class GateSession:
    """Persistent QA gate state tracker supporting resume, audit logs, and human overrides."""

    def __init__(self, state_path: Path, asset_name: str, max_credits: float | None = None):
        self.state_path = state_path
        if state_path.is_file():
            self.data: dict[str, Any] = json.loads(state_path.read_text(encoding="utf-8"))
        else:
            self.data = {
                "asset_name": asset_name,
                "created_at": utc_now(),
                "status": GateStatus.RETRY.value,
                "max_credits": max_credits,
                "credits_spent": 0.0,
                "history": [],
                "human_decisions": [],
            }
            self.save()

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.state_path)

    def record_evaluation(self, result: dict[str, Any], *, credits_delta: float = 0.0) -> dict[str, Any]:
        self.data["credits_spent"] = round(float(self.data.get("credits_spent", 0.0)) + credits_delta, 3)
        self.data["status"] = result["status"]
        self.data["updated_at"] = utc_now()
        self.data["history"].append(result)
        self.save()
        return result

    def record_human_decision(self, *, approved: bool, reviewer: str, note: str) -> dict[str, Any]:
        status = GateStatus.HUMAN_APPROVED if approved else GateStatus.HUMAN_REJECTED
        entry = {
            "status": status.value,
            "reviewer": reviewer,
            "note": note,
            "decided_at": utc_now(),
        }
        self.data["status"] = status.value
        self.data["updated_at"] = utc_now()
        self.data["human_decisions"].append(entry)
        self.save()
        return entry
