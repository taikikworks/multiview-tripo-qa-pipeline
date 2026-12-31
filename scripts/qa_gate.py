"""Standalone CLI wrapper for consensus QA gate evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != _SCRIPTS_DIR]
_SRC = _SCRIPTS_DIR.parent / "src"
if _SRC.is_dir():
    sys.path.insert(0, str(_SRC))

from multiview_qa.qa.gate import (  # noqa: E402
    ConcurrentStateModificationError,
    CorruptedStateError,
    GateSession,
    StateLockTimeoutError,
    evaluate_phase2_round,
    evaluate_phase3_attempt,
)
from multiview_qa.validation import validate_non_negative_number  # noqa: E402


def _validate_positive_int(raw: Any, name: str, default: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"Invalid value for '{name}': expected positive integer, got {raw!r}")
    if raw <= 0:
        raise ValueError(f"Invalid value for '{name}': must be >= 1, got {raw}")
    return raw


def _emit_error(status: str, error: str, *, field: str | None = None) -> int:
    out: dict[str, Any] = {"status": status, "error": error, "do_not_regenerate_asset": True}
    if field is not None:
        out["field"] = field
    print(json.dumps(out, ensure_ascii=False), file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate Phase 2 / Phase 3 multi-agent QA gate")
    ap.add_argument("--phase", choices=["phase2", "phase3"], required=True)
    ap.add_argument("--input-json", required=True, help="JSON payload containing critic reports")
    ap.add_argument("--state-json", help="Optional persistent GateSession state file")
    ap.add_argument("--asset-name", default="Asset")
    ap.add_argument("--expected-agents", help="Optional comma-separated expected blind agent roster (default: A,B,C)")
    args = ap.parse_args(argv)

    try:
        payload = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Input JSON top-level value must be an object")
    except Exception as exc:
        return _emit_error("INVALID_INPUT", f"Failed to parse input JSON: {exc}", field="input_json")

    expected_agents = (
        [s.strip() for s in args.expected_agents.split(",") if s.strip()]
        if args.expected_agents
        else payload.get("expected_agents")
    )

    # Validate ALL payload numeric inputs BEFORE creating or touching any GateSession state file
    try:
        max_credits = validate_non_negative_number(payload.get("max_credits"), "max_credits", allow_none=True)
        raw_delta = payload["credits_delta"] if "credits_delta" in payload else 0.0
        credits_delta = validate_non_negative_number(raw_delta, "credits_delta", allow_none=False)
        assert credits_delta is not None

        if args.phase == "phase2":
            round_num = _validate_positive_int(payload.get("round"), "round", 1)
            max_rounds = _validate_positive_int(payload.get("max_rounds"), "max_rounds", 3)
            spent_override = None
            stateless_spent = 0.0
            next_est = None
            attempt_num = 1
            max_attempts = 3
        else:
            attempt_num = _validate_positive_int(payload.get("attempt"), "attempt", 1)
            max_attempts = _validate_positive_int(payload.get("max_attempts"), "max_attempts", 3)
            # Distinguish omitted / null (None = unknown cost) vs explicit 0 (0.0)
            next_est_raw = payload.get("next_attempt_estimated_credits")
            next_est = validate_non_negative_number(
                next_est_raw, "next_attempt_estimated_credits", allow_none=True
            )
            if args.state_json:
                if "credits_spent" in payload and payload["credits_spent"] is not None:
                    spent_override = validate_non_negative_number(
                        payload["credits_spent"], "credits_spent", allow_none=False
                    )
                else:
                    spent_override = None
                stateless_spent = 0.0
            else:
                raw_spent = payload["credits_spent"] if "credits_spent" in payload else 0.0
                validated_spent = validate_non_negative_number(raw_spent, "credits_spent", allow_none=False)
                assert validated_spent is not None
                stateless_spent = validated_spent
                spent_override = None
            round_num = 1
            max_rounds = 3
    except ValueError as exc:
        return _emit_error("INVALID_INPUT", str(exc))

    sess: GateSession | None = None
    if args.state_json:
        try:
            sess = GateSession(Path(args.state_json), args.asset_name, max_credits=max_credits)
        except CorruptedStateError as exc:
            return _emit_error("CORRUPTED_STATE", str(exc))
        except StateLockTimeoutError as exc:
            return _emit_error("STATE_LOCK_TIMEOUT", str(exc))
        except ConcurrentStateModificationError as exc:
            return _emit_error("STATE_CONFLICT", str(exc))
        except ValueError as exc:
            return _emit_error("INVALID_INPUT", str(exc))
        except OSError as exc:
            return _emit_error("STATE_IO_ERROR", str(exc))

    try:
        if args.phase == "phase2":
            res = evaluate_phase2_round(
                geometry_report=payload.get("geometry_report"),
                blind_reports=payload.get("blind_reports", []),
                round_num=round_num,
                max_rounds=max_rounds,
                expected_agents=expected_agents,
            )
            if sess is not None:
                sess.record_evaluation(
                    res,
                    credits_delta=credits_delta,
                    task_id=payload.get("task_id"),
                )
        else:
            if sess is not None:
                res = sess.evaluate_and_record_phase3(
                    blind_reports=payload.get("blind_reports", []),
                    reference_report=payload.get("reference_report"),
                    attempt_num=attempt_num,
                    max_attempts=max_attempts,
                    expected_agents=expected_agents,
                    credits_spent_override=spent_override,
                    credits_delta=credits_delta,
                    task_id=payload.get("task_id"),
                    max_credits=max_credits,
                    next_attempt_estimated_credits=next_est,
                )
            else:
                res = evaluate_phase3_attempt(
                    blind_reports=payload.get("blind_reports", []),
                    reference_report=payload.get("reference_report"),
                    attempt_num=attempt_num,
                    max_attempts=max_attempts,
                    expected_agents=expected_agents,
                    credits_spent=stateless_spent,
                    credits_delta=credits_delta,
                    task_id=payload.get("task_id"),
                    max_credits=max_credits,
                    next_attempt_estimated_credits=next_est,
                )
    except CorruptedStateError as exc:
        return _emit_error("CORRUPTED_STATE", str(exc))
    except StateLockTimeoutError as exc:
        return _emit_error("STATE_LOCK_TIMEOUT", str(exc))
    except ConcurrentStateModificationError as exc:
        return _emit_error("STATE_CONFLICT", str(exc))
    except ValueError as exc:
        return _emit_error("INVALID_INPUT", str(exc))
    except OSError as exc:
        return _emit_error("STATE_IO_ERROR", str(exc))

    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["status"] in ("PASS", "HUMAN_APPROVED") else 2


if __name__ == "__main__":
    raise SystemExit(main())
