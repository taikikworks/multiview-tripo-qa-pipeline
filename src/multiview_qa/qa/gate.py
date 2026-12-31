"""Deterministic multi-agent consensus QA gate and state machine.

Implements:
- Safe per-run blind image staging (never deletes existing parent directory or sibling files)
- Shared strict blind ballot validation (default expected roster: A, B, C; distinct non-empty IDs,
  exact count & roster match, valid PASS/FAIL verdicts, order-independent)
- 3/3 unanimous blind panel + Geometry QA evaluation (Phase 2)
- 3+1 unanimous blind + Reference Fidelity evaluation (Phase 3) with unified session budget checks
- Invalid/incomplete ballots return INVALID_VOTES (prompting vote re-collection without triggering
  paid 3D regeneration)
- Explicit separation of PASS vs HUMAN_APPROVED / ESCALATED / BUDGET_EXCEEDED / INVALID_VOTES
- Persistent GateSession with atomic writes, strict budget enforcement, corruption protection,
  and task_id double-count guard
"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
import warnings
from collections import Counter
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Sequence

from multiview_qa.validation import validate_finite_sum, validate_non_negative_number

DEFAULT_BLIND_AGENTS: tuple[str, ...] = ("A", "B", "C")


class CorruptedStateError(ValueError):
    """Raised when an existing GateSession state file is unreadable, malformed, or missing required fields."""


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
    """Copy images to anonymized filenames (blind_01..N) inside an exclusive per-run subdirectory.

    `staging_dir` is treated as the parent directory; existing files and previous runs under
    `staging_dir` are never deleted or overwritten. `internal_mapping` is for internal audit
    only and must not be forwarded to blind critic agents.
    """
    parent = Path(staging_dir)
    if parent.exists() and not parent.is_dir():
        raise NotADirectoryError(f"staging_dir '{parent}' exists and is not a directory")

    # Pre-validate all source files before creating any output files
    resolved_sources: list[Path] = []
    for src in source_images:
        sp = Path(src)
        if not sp.is_file():
            raise FileNotFoundError(f"Source image does not exist or is not a file: {sp}")
        with sp.open("rb") as fh:
            fh.read(1)
        resolved_sources.append(sp)

    parent.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="blind_", dir=parent))

    mapping: list[dict[str, str]] = []
    staged_paths: list[str] = []
    created_files: list[Path] = []
    try:
        for idx, src in enumerate(resolved_sources, 1):
            ext = src.suffix.lower() or ".png"
            dst = run_dir / f"blind_{idx:02d}{ext}"
            created_files.append(dst)
            shutil.copy2(src, dst)
            mapping.append({"blind_file": dst.name, "source_file": str(src)})
            staged_paths.append(str(dst))
    except Exception:
        # Clean up ONLY files registered for this aborted run inside run_dir;
        # never scan parent or run recursive deletes. Preserve original exception.
        for cf in created_files:
            try:
                cf.unlink(missing_ok=True)
            except OSError as cleanup_exc:
                warnings.warn(
                    f"Failed to remove partial staged file '{cf}' during rollback: {cleanup_exc}",
                    RuntimeWarning,
                    stacklevel=2,
                )
        try:
            run_dir.rmdir()
        except OSError as cleanup_exc:
            warnings.warn(
                f"Failed to remove temporary staging directory '{run_dir}' during rollback: {cleanup_exc}",
                RuntimeWarning,
                stacklevel=2,
            )
        raise

    return {
        "staging_dir": str(run_dir),
        "parent_staging_dir": str(parent),
        "staged_paths": staged_paths,
        "internal_mapping": mapping,
    }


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


def compute_effective_credit_charge(
    *,
    prior_spent: float,
    credits_delta: float = 0.0,
    task_id: str | None = None,
    accounted_task_ids: Sequence[str] = (),
) -> tuple[float, float, bool]:
    """Shared credit accounting helper for both evaluation and persistence.

    Validates `prior_spent` and `credits_delta` BEFORE duplicate task_id checks and
    verifies finiteness of the accumulated total.
    Returns (applied_delta, effective_total_spent, duplicate_task_skipped).
    """
    prior = validate_non_negative_number(prior_spent, "credits_spent", allow_none=False)
    applied = validate_non_negative_number(credits_delta, "credits_delta", allow_none=False)
    assert prior is not None and applied is not None

    tid = str(task_id).strip() if task_id is not None and str(task_id).strip() else None
    if tid is not None and tid in set(accounted_task_ids):
        return 0.0, round(prior, 3), True
    total = validate_finite_sum(prior, applied, "credits_spent + credits_delta")
    return applied, round(total, 3), False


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
    credits_delta: float = 0.0,
    task_id: str | None = None,
    accounted_task_ids: Sequence[str] = (),
    max_credits: float | None = None,
    next_attempt_estimated_credits: float | None = None,
) -> dict[str, Any]:
    """Evaluate Phase 3 (distinct 3-agent blind panel + 1-agent reference fidelity critic).

    `credits_spent` is cumulative spend PRIOR to the current charge, and `credits_delta` is the
    current attempt's newly incurred charge (skipped automatically if `task_id` is already in
    `accounted_task_ids`). `max_credits` is treated as the session total credit budget.
    `next_attempt_estimated_credits` defaults to `None` (unknown cost), distinct from explicit `0`.
    """
    cap = validate_non_negative_number(max_credits, "max_credits", allow_none=True)
    next_est = validate_non_negative_number(
        next_attempt_estimated_credits, "next_attempt_estimated_credits", allow_none=True
    )
    applied_delta, effective_spent, dup_skipped = compute_effective_credit_charge(
        prior_spent=credits_spent,
        credits_delta=credits_delta,
        task_id=task_id,
        accounted_task_ids=accounted_task_ids,
    )
    remaining_budget = round(cap - effective_spent, 3) if cap is not None else None

    reasons: list[str] = []
    if cap is not None and effective_spent > cap:
        return {
            "phase": "phase3_tripo",
            "attempt": attempt_num,
            "max_attempts": max_attempts,
            "status": GateStatus.BUDGET_EXCEEDED.value,
            "action": "halt_budget_exceeded",
            "do_not_regenerate_asset": True,
            "credits_spent": effective_spent,
            "credits_delta_applied": applied_delta,
            "duplicate_task_skipped": dup_skipped,
            "max_credits": cap,
            "remaining_budget": remaining_budget,
            "next_attempt_estimated_credits": next_est,
            "reasons": [f"Credits spent ({effective_spent}) exceeded session budget ({cap})"],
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
        # Invalid votes must NEVER reserve next-attempt credits or trigger paid regeneration
        status = GateStatus.INVALID_VOTES
        action = "recollect_critic_responses"
    elif unanimous:
        # Passing does not incur additional generation spend
        status = GateStatus.PASS
        action = "proceed_to_blender"
    elif attempt_num >= max_attempts:
        status = GateStatus.ESCALATED
        action = "escalate_to_human"
    elif cap is not None and next_est is None:
        status = GateStatus.BUDGET_EXCEEDED
        action = "halt_budget_unknown_cost"
        reasons.append(
            f"Session budget ({cap}) is active, but next_attempt_estimated_credits is unknown; "
            "halting automatic paid retry."
        )
    elif (
        cap is not None
        and next_est is not None
        and validate_finite_sum(effective_spent, next_est, "credits_spent + next_attempt_estimated_credits") > cap
    ):
        status = GateStatus.BUDGET_EXCEEDED
        action = "halt_budget_exceeded"
        projected = validate_finite_sum(effective_spent, next_est, "credits_spent + next_attempt_estimated_credits")
        shortfall = round(projected - cap, 3)
        reasons.append(
            f"Next retry estimated cost ({next_est}) plus spent ({effective_spent}) "
            f"exceeds session budget ({cap}) by {shortfall} credits (remaining={remaining_budget})"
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
        "credits_spent": effective_spent,
        "credits_delta_applied": applied_delta,
        "duplicate_task_skipped": dup_skipped,
        "max_credits": cap,
        "remaining_budget": remaining_budget,
        "next_attempt_estimated_credits": next_est,
        "retry_targets": extract_retry_targets(all_reps),
        "reasons": reasons,
        "evaluated_at": utc_now(),
    }


def _validate_persisted_state(loaded: Any, state_path: Path) -> dict[str, Any]:
    """Validate an existing GateSession state file strictly without mutating or defaulting credits_spent."""
    if not isinstance(loaded, dict):
        raise CorruptedStateError(
            f"Corrupted GateSession state file '{state_path}': top-level JSON is not an object."
        )
    if "credits_spent" not in loaded:
        raise CorruptedStateError(
            f"Corrupted GateSession state file '{state_path}': missing required field 'credits_spent'. "
            "Refusing to default credits_spent to 0."
        )
    try:
        saved_spent = validate_non_negative_number(loaded["credits_spent"], "state.credits_spent", allow_none=False)
    except ValueError as exc:
        raise CorruptedStateError(f"Corrupted GateSession state file '{state_path}': {exc}") from exc
    assert saved_spent is not None

    if "max_credits" in loaded and loaded["max_credits"] is not None:
        try:
            saved_cap = validate_non_negative_number(loaded["max_credits"], "state.max_credits", allow_none=True)
        except ValueError as exc:
            raise CorruptedStateError(f"Corrupted GateSession state file '{state_path}': {exc}") from exc
    else:
        saved_cap = None

    if "accounted_task_ids" in loaded:
        tids = loaded["accounted_task_ids"]
        if not isinstance(tids, list) or not all(isinstance(x, str) for x in tids):
            raise CorruptedStateError(
                f"Corrupted GateSession state file '{state_path}': 'accounted_task_ids' must be a list of strings."
            )

    if "history" in loaded:
        hist = loaded["history"]
        if not isinstance(hist, list) or not all(isinstance(x, dict) for x in hist):
            raise CorruptedStateError(
                f"Corrupted GateSession state file '{state_path}': 'history' must be a list of objects."
            )

    if "human_decisions" in loaded:
        hdec = loaded["human_decisions"]
        if not isinstance(hdec, list) or not all(isinstance(x, dict) for x in hdec):
            raise CorruptedStateError(
                f"Corrupted GateSession state file '{state_path}': 'human_decisions' must be a list of objects."
            )

    validated = dict(loaded)
    validated["credits_spent"] = saved_spent
    validated["max_credits"] = saved_cap
    validated.setdefault("accounted_task_ids", [])
    validated.setdefault("history", [])
    validated.setdefault("human_decisions", [])
    return validated


class GateSession:
    """Persistent QA gate state tracker supporting resume, audit logs, budget caps, and human overrides."""

    def __init__(self, state_path: Path, asset_name: str, max_credits: float | None = None):
        self.state_path = Path(state_path)
        self.budget_conflict_note: str | None = None
        # Validate caller-supplied max_credits BEFORE touching or creating any file
        requested_cap = validate_non_negative_number(max_credits, "max_credits", allow_none=True)

        if self.state_path.is_file():
            try:
                loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise CorruptedStateError(
                    f"Corrupted GateSession state file '{self.state_path}': {exc}. "
                    "Refusing to reset credits_spent to 0."
                ) from exc
            # Strictly validate persisted state before any cap merge or save
            self.data: dict[str, Any] = _validate_persisted_state(loaded, self.state_path)

            # Never relax an existing session budget cap; take the stricter (minimum) cap if both are set
            saved_cap = self.data.get("max_credits")
            if requested_cap is not None:
                if saved_cap is None:
                    self.data["max_credits"] = requested_cap
                    self.save()
                elif requested_cap != saved_cap:
                    stricter = min(saved_cap, requested_cap)
                    self.budget_conflict_note = (
                        f"Conflicting max_credits (saved={saved_cap}, requested={requested_cap}); "
                        f"enforcing stricter cap={stricter}"
                    )
                    self.data["max_credits"] = stricter
                    self.save()
        else:
            self.data = {
                "asset_name": asset_name,
                "created_at": utc_now(),
                "status": GateStatus.RETRY.value,
                "max_credits": requested_cap,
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
        return round(float(cap) - float(self.data["credits_spent"]), 3)

    def can_afford(self, estimated_credits: float | None) -> tuple[bool, str | None]:
        est = validate_non_negative_number(estimated_credits, "estimated_credits", allow_none=True)
        cap = self.data.get("max_credits")
        if cap is None:
            return True, None
        if est is None:
            return False, f"Session budget cap ({cap}) active but task credit estimate is unavailable"
        spent = float(self.data["credits_spent"])
        projected = validate_finite_sum(spent, est, "credits_spent + estimated_credits")
        if projected > float(cap):
            rem = self.remaining_budget()
            return (
                False,
                f"Estimated cost ({est}) exceeds remaining session budget ({rem}; "
                f"spent={spent}, max_credits={cap})",
            )
        return True, None

    def resolve_effective_cap(self, requested_cap: float | None) -> tuple[float | None, str | None]:
        req = validate_non_negative_number(requested_cap, "max_credits", allow_none=True)
        saved_cap = self.data.get("max_credits")
        if saved_cap is None:
            return req, None
        if req is None:
            return float(saved_cap), None
        if req == float(saved_cap):
            return float(saved_cap), None
        stricter = min(float(saved_cap), req)
        return stricter, (
            f"Conflicting session max_credits (saved={saved_cap}, input={req}); "
            f"enforcing stricter cap={stricter}"
        )

    def evaluate_and_record_phase3(
        self,
        *,
        blind_reports: list[dict[str, Any]],
        reference_report: dict[str, Any] | None,
        attempt_num: int,
        max_attempts: int = 3,
        expected_blind_agents: int = 3,
        expected_agents: Sequence[str] | None = None,
        credits_spent_override: float | None = None,
        credits_delta: float = 0.0,
        task_id: str | None = None,
        max_credits: float | None = None,
        next_attempt_estimated_credits: float | None = None,
    ) -> dict[str, Any]:
        """Evaluate Phase 3 against persisted session spend & budget, then persist atomically."""
        # Validate ALL numeric inputs before mutating state or merging caps
        spent_ovr = validate_non_negative_number(credits_spent_override, "credits_spent_override", allow_none=True)
        delta_val = validate_non_negative_number(credits_delta, "credits_delta", allow_none=False)
        req_cap = validate_non_negative_number(max_credits, "max_credits", allow_none=True)
        next_est = validate_non_negative_number(
            next_attempt_estimated_credits, "next_attempt_estimated_credits", allow_none=True
        )
        assert delta_val is not None

        saved_spent = float(self.data["credits_spent"])
        prior_spent = max(saved_spent, spent_ovr) if spent_ovr is not None else saved_spent

        effective_cap, conflict_msg = self.resolve_effective_cap(req_cap)
        accounted = list(self.data.get("accounted_task_ids", []))

        res = evaluate_phase3_attempt(
            blind_reports=blind_reports,
            reference_report=reference_report,
            attempt_num=attempt_num,
            max_attempts=max_attempts,
            expected_blind_agents=expected_blind_agents,
            expected_agents=expected_agents,
            credits_spent=prior_spent,
            credits_delta=delta_val,
            task_id=task_id,
            accounted_task_ids=accounted,
            max_credits=effective_cap,
            next_attempt_estimated_credits=next_est,
        )
        if conflict_msg:
            res.setdefault("warnings", []).append(conflict_msg)
        if self.budget_conflict_note:
            res.setdefault("warnings", []).append(self.budget_conflict_note)

        # Persist the updated cumulative spend & task_id once even if next retry was blocked
        if effective_cap is not None:
            self.data["max_credits"] = effective_cap
        self.record_evaluation(
            res,
            credits_delta=float(res.get("credits_delta_applied", 0.0)),
            task_id=task_id,
            base_spent_override=prior_spent,
        )
        return res

    def record_evaluation(
        self,
        result: dict[str, Any],
        *,
        credits_delta: float = 0.0,
        task_id: str | None = None,
        base_spent_override: float | None = None,
    ) -> dict[str, Any]:
        # Validate BEFORE mutating self.data or saving to disk
        delta_val = validate_non_negative_number(credits_delta, "credits_delta", allow_none=False)
        base_ovr = validate_non_negative_number(base_spent_override, "base_spent_override", allow_none=True)
        assert delta_val is not None

        accounted = self.data.setdefault("accounted_task_ids", [])
        base_spent = base_ovr if base_ovr is not None else float(self.data["credits_spent"])
        applied_delta, new_total, _ = compute_effective_credit_charge(
            prior_spent=base_spent,
            credits_delta=delta_val,
            task_id=task_id,
            accounted_task_ids=accounted,
        )
        tid = str(task_id).strip() if task_id is not None and str(task_id).strip() else None
        if tid is not None and applied_delta != 0.0 and tid not in accounted:
            accounted.append(tid)

        self.data["credits_spent"] = new_total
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
