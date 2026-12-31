"""Deterministic multi-agent consensus QA gate and state machine.

Implements:
- Shared strict blind ballot validation (default expected roster: A, B, C; distinct non-empty IDs,
  exact count & roster match, valid PASS/FAIL verdicts, order-independent)
- 3/3 unanimous blind panel + Geometry QA evaluation (Phase 2)
- 3+1 unanimous blind + Reference Fidelity evaluation (Phase 3)
- Invalid/incomplete ballots return INVALID_VOTES (prompting vote re-collection without triggering
  paid 3D regeneration)
- Explicit separation of PASS vs HUMAN_APPROVED / ESCALATED / BUDGET_EXCEEDED / INVALID_VOTES
- Persistent GateSession with atomic writes, session budget checking, and task_id double-count guard
"""

from __future__ import annotations

import json
import os
import shutil
from collections import Counter
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Sequence

DEFAULT_BLIND_AGENTS: tuple[str, ...] = ("A", "B", "C")


class GateStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    RETRY = "RETRY"
    REFERENCE_ISSUE = "REFERENCE_ISSUE"
    INVALID_VOTES = "INVALID_VOTES"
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


def _normalize_verdict(v: Any) -> str:
    if v is None or not isinstance(v, str):
        return "INVALID"
    u = v.strip().upper()
    if not u:
        return "INVALID"
    if u in ("OK", "PASS", "APPROVED"):
        return "PASS"
    if u in ("NG", "FAIL", "REJECTED"):
        return "FAIL"
    return "INVALID"


def extract_retry_targets(critic_reports: list[dict[str, Any]]) -> list[str]:
    """Collect specific view names/parts flagged by critics to guide targeted regeneration."""
    targets: list[str] = []
    for rep in critic_reports:
        if not isinstance(rep, dict):
            continue
        for key in ("failed_views", "target_views", "fix_targets"):
            vals = rep.get(key)
            if isinstance(vals, list):
                for item in vals:
                    s = str(item).strip()
                    if s and s not in targets:
                        targets.append(s)
    return targets


def _resolve_expected_roster(
    expected_agents: Sequence[str] | None,
    expected_blind_agents: int,
) -> tuple[str, ...]:
    if expected_agents is not None:
        roster = tuple(str(a).strip() for a in expected_agents)
        if not roster or any(not a for a in roster) or len(set(roster)) != len(roster):
            raise ValueError(f"expected_agents must contain non-empty unique IDs, got {expected_agents!r}")
        return roster
    if expected_blind_agents == 3:
        return DEFAULT_BLIND_AGENTS
    if expected_blind_agents <= 0:
        raise ValueError(f"expected_blind_agents must be positive, got {expected_blind_agents}")
    return tuple(chr(ord("A") + i) if i < 26 else f"AGENT_{i + 1}" for i in range(expected_blind_agents))


def validate_blind_panel(
    blind_reports: Any,
    *,
    expected_agents: Sequence[str] | None = None,
    expected_blind_agents: int = 3,
) -> dict[str, Any]:
    """Validate blind critic ballots against a fixed expected roster (never inferred from votes)."""
    roster = _resolve_expected_roster(expected_agents, expected_blind_agents)
    roster_set = set(roster)
    errors: list[str] = []

    if not isinstance(blind_reports, list):
        return {
            "valid": False,
            "expected_agents": list(roster),
            "received_agents": [],
            "missing_agents": list(roster),
            "unexpected_agents": [],
            "duplicate_agents": [],
            "invalid_verdicts": [],
            "pass_count": 0,
            "fail_count": 0,
            "unanimous_pass": False,
            "fail_reasons": [],
            "errors": ["blind_reports must be a list of critic report objects"],
        }

    if len(blind_reports) != len(roster):
        errors.append(f"Expected exactly {len(roster)} blind critic votes ({list(roster)}), got {len(blind_reports)}")

    received_agents: list[str] = []
    invalid_verdicts: list[dict[str, Any]] = []
    pass_count = 0
    fail_count = 0
    fail_reasons: list[str] = []

    for idx, rep in enumerate(blind_reports):
        if not isinstance(rep, dict):
            errors.append(f"Blind critic vote #{idx + 1} is not a JSON object")
            continue
        raw_agent = rep.get("agent")
        if not isinstance(raw_agent, str) or not raw_agent.strip():
            errors.append(f"Blind critic vote #{idx + 1} is missing a non-empty 'agent' ID")
            agent_id = ""
        else:
            agent_id = raw_agent.strip()
            received_agents.append(agent_id)

        norm_v = _normalize_verdict(rep.get("verdict"))
        if norm_v == "PASS":
            pass_count += 1
        elif norm_v == "FAIL":
            fail_count += 1
            fail_reasons.append(f"Blind critic {agent_id or f'#{idx + 1}'}: {rep.get('reason', 'FAIL')}")
        else:
            invalid_verdicts.append({"index": idx + 1, "agent": agent_id or None, "verdict": rep.get("verdict")})
            errors.append(
                f"Blind critic {agent_id or f'#{idx + 1}'} returned invalid/missing verdict={rep.get('verdict')!r}"
            )

    counts = Counter(received_agents)
    duplicate_agents = sorted(a for a, c in counts.items() if c > 1)
    if duplicate_agents:
        errors.append(f"Duplicate agent IDs in blind panel: {duplicate_agents}")

    received_set = set(received_agents)
    missing_agents = sorted(roster_set - received_set)
    unexpected_agents = sorted(received_set - roster_set)
    if missing_agents:
        errors.append(f"Missing expected blind critic votes: {missing_agents}")
    if unexpected_agents:
        errors.append(f"Unexpected blind critic agent IDs: {unexpected_agents}")

    valid = len(errors) == 0
    unanimous_pass = valid and (pass_count == len(roster)) and (fail_count == 0)

    return {
        "valid": valid,
        "expected_agents": list(roster),
        "received_agents": received_agents,
        "missing_agents": missing_agents,
        "unexpected_agents": unexpected_agents,
        "duplicate_agents": duplicate_agents,
        "invalid_verdicts": invalid_verdicts,
        "pass_count": pass_count,
        "fail_count": fail_count,
        "unanimous_pass": unanimous_pass,
        "fail_reasons": fail_reasons,
        "errors": errors,
    }


def _validate_required_report(report: dict[str, Any] | None, label: str) -> tuple[bool, bool, str | None]:
    """Return (valid_input, passed, message)."""
    if report is None or not isinstance(report, dict):
        return False, False, f"Missing required {label} report"
    norm = _normalize_verdict(report.get("verdict"))
    if norm == "INVALID":
        return False, False, f"Invalid/missing verdict in {label} report: {report.get('verdict')!r}"
    if norm == "PASS":
        return True, True, None
    return True, False, f"{label} verdict={report.get('verdict')}: {report.get('reason', 'FAIL')}"


def evaluate_phase2_round(
    *,
    geometry_report: dict[str, Any] | None,
    blind_reports: list[dict[str, Any]],
    round_num: int,
    max_rounds: int = 3,
    expected_blind_agents: int = 3,
    expected_agents: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Evaluate Phase 2 (Geometry Critic + distinct 3-agent unanimous blind panel)."""
    reasons: list[str] = []
    geo_valid, geo_ok, geo_msg = _validate_required_report(geometry_report, "Geometry critic")
    if geo_msg:
        reasons.append(geo_msg)

    panel = validate_blind_panel(
        blind_reports,
        expected_agents=expected_agents,
        expected_blind_agents=expected_blind_agents,
    )
    reasons.extend(panel["errors"])
    reasons.extend(panel["fail_reasons"])

    input_valid = geo_valid and panel["valid"]
    all_passed = input_valid and geo_ok and panel["unanimous_pass"]

    if not input_valid:
        status = GateStatus.INVALID_VOTES
        action = "recollect_critic_responses"
    elif all_passed:
        status = GateStatus.PASS
        action = "proceed_to_phase3"
    elif round_num >= max_rounds:
        status = GateStatus.ESCALATED
        action = "escalate_to_human"
    else:
        status = GateStatus.RETRY
        action = "regenerate_targeted_views"

    return {
        "phase": "phase2_multiview",
        "round": round_num,
        "max_rounds": max_rounds,
        "status": status.value,
        "action": action,
        "do_not_regenerate_asset": not input_valid,
        "geometry_passed": geo_ok,
        "blind_ok_count": panel["pass_count"],
        "expected_blind_agents": len(panel["expected_agents"]),
        "expected_agents": panel["expected_agents"],
        "vote_validation": panel,
        "retry_targets": extract_retry_targets(blind_reports) if isinstance(blind_reports, list) else [],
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
    expected_agents: Sequence[str] | None = None,
    credits_spent: float = 0.0,
    max_credits: float | None = None,
    next_attempt_estimated_credits: float = 0.0,
) -> dict[str, Any]:
    """Evaluate Phase 3 (distinct 3-agent blind panel + 1-agent reference fidelity critic)."""
    reasons: list[str] = []
    if max_credits is not None and credits_spent > max_credits:
        return {
            "phase": "phase3_tripo",
            "attempt": attempt_num,
            "max_attempts": max_attempts,
            "status": GateStatus.BUDGET_EXCEEDED.value,
            "action": "halt_budget_exceeded",
            "do_not_regenerate_asset": True,
            "credits_spent": credits_spent,
            "max_credits": max_credits,
            "reasons": [f"Credits spent ({credits_spent}) exceeded session budget ({max_credits})"],
            "evaluated_at": utc_now(),
        }

    panel = validate_blind_panel(
        blind_reports,
        expected_agents=expected_agents,
        expected_blind_agents=expected_blind_agents,
    )
    ref_valid, ref_ok, ref_msg = _validate_required_report(reference_report, "Reference fidelity critic")

    reasons.extend(panel["errors"])
    reasons.extend(panel["fail_reasons"])
    if ref_msg:
        reasons.append(ref_msg)

    input_valid = panel["valid"] and ref_valid
    unanimous = input_valid and panel["unanimous_pass"] and ref_ok

    if not input_valid:
        status = GateStatus.INVALID_VOTES
        action = "recollect_critic_responses"
    elif unanimous:
        status = GateStatus.PASS
        action = "proceed_to_blender"
    elif attempt_num >= max_attempts:
        status = GateStatus.ESCALATED
        action = "escalate_to_human"
    elif max_credits is not None and next_attempt_estimated_credits > 0 and (
        credits_spent + next_attempt_estimated_credits > max_credits
    ):
        status = GateStatus.BUDGET_EXCEEDED
        action = "halt_budget_exceeded"
        reasons.append(
            f"Next retry estimated cost ({next_attempt_estimated_credits}) plus spent ({credits_spent}) "
            f"would exceed session budget ({max_credits})"
        )
    elif panel["unanimous_pass"] and not ref_ok:
        status = GateStatus.REFERENCE_ISSUE
        action = "retry_tripo_or_fix_reference"
    else:
        status = GateStatus.RETRY
        action = "retry_tripo_generation"

    all_reps = (list(blind_reports) if isinstance(blind_reports, list) else []) + (
        [reference_report] if isinstance(reference_report, dict) else []
    )
    return {
        "phase": "phase3_tripo",
        "attempt": attempt_num,
        "max_attempts": max_attempts,
        "status": status.value,
        "action": action,
        "do_not_regenerate_asset": status in (GateStatus.INVALID_VOTES, GateStatus.BUDGET_EXCEEDED, GateStatus.ESCALATED),
        "blind_ok_count": panel["pass_count"],
        "expected_blind_agents": len(panel["expected_agents"]),
        "expected_agents": panel["expected_agents"],
        "reference_passed": ref_ok,
        "vote_validation": panel,
        "credits_spent": credits_spent,
        "max_credits": max_credits,
        "retry_targets": extract_retry_targets(all_reps),
        "reasons": reasons,
        "evaluated_at": utc_now(),
    }


class GateSession:
    """Persistent QA gate state tracker supporting resume, audit logs, budget caps, and human overrides."""

    def __init__(self, state_path: Path, asset_name: str, max_credits: float | None = None):
        self.state_path = state_path
        if state_path.is_file():
            self.data: dict[str, Any] = json.loads(state_path.read_text(encoding="utf-8"))
            self.data.setdefault("accounted_task_ids", [])
        else:
            self.data = {
                "asset_name": asset_name,
                "created_at": utc_now(),
                "status": GateStatus.RETRY.value,
                "max_credits": max_credits,
                "credits_spent": 0.0,
                "accounted_task_ids": [],
                "history": [],
                "human_decisions": [],
            }
            self.save()

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.state_path)

    def remaining_budget(self) -> float | None:
        cap = self.data.get("max_credits")
        if cap is None:
            return None
        return round(float(cap) - float(self.data.get("credits_spent", 0.0)), 3)

    def can_afford(self, estimated_credits: float | None) -> tuple[bool, str | None]:
        cap = self.data.get("max_credits")
        if cap is None:
            return True, None
        if estimated_credits is None:
            return False, f"Session budget cap ({cap}) active but task credit estimate is unavailable"
        rem = self.remaining_budget()
        assert rem is not None
        if float(estimated_credits) > rem:
            return (
                False,
                f"Estimated cost ({estimated_credits}) exceeds remaining session budget ({rem}; "
                f"spent={self.data.get('credits_spent', 0.0)}, max_credits={cap})",
            )
        return True, None

    def record_evaluation(
        self,
        result: dict[str, Any],
        *,
        credits_delta: float = 0.0,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        accounted = self.data.setdefault("accounted_task_ids", [])
        if task_id and task_id in accounted:
            applied_delta = 0.0
        else:
            applied_delta = float(credits_delta)
            if task_id and applied_delta != 0.0:
                accounted.append(task_id)

        self.data["credits_spent"] = round(float(self.data.get("credits_spent", 0.0)) + applied_delta, 3)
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
