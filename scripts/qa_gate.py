"""Standalone CLI wrapper for consensus QA gate evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != _SCRIPTS_DIR]
_SRC = _SCRIPTS_DIR.parent / "src"
if _SRC.is_dir():
    sys.path.insert(0, str(_SRC))

from multiview_qa.qa.gate import GateSession, evaluate_phase2_round, evaluate_phase3_attempt  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate Phase 2 / Phase 3 multi-agent QA gate")
    ap.add_argument("--phase", choices=["phase2", "phase3"], required=True)
    ap.add_argument("--input-json", required=True, help="JSON payload containing critic reports")
    ap.add_argument("--state-json", help="Optional persistent GateSession state file")
    ap.add_argument("--asset-name", default="Asset")
    ap.add_argument("--expected-agents", help="Optional comma-separated expected blind agent roster (default: A,B,C)")
    args = ap.parse_args(argv)

    payload = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
    expected_agents = (
        [s.strip() for s in args.expected_agents.split(",") if s.strip()]
        if args.expected_agents
        else payload.get("expected_agents")
    )

    sess: GateSession | None = None
    if args.state_json:
        try:
            sess = GateSession(Path(args.state_json), args.asset_name, max_credits=payload.get("max_credits"))
        except ValueError as exc:
            print(json.dumps({"status": "CORRUPTED_STATE", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2

    if args.phase == "phase2":
        res = evaluate_phase2_round(
            geometry_report=payload.get("geometry_report"),
            blind_reports=payload.get("blind_reports", []),
            round_num=int(payload.get("round", 1)),
            max_rounds=int(payload.get("max_rounds", 3)),
            expected_agents=expected_agents,
        )
        if sess is not None:
            sess.record_evaluation(
                res,
                credits_delta=float(payload.get("credits_delta", 0.0)),
                task_id=payload.get("task_id"),
            )
    else:
        next_est_raw = payload.get("next_attempt_estimated_credits", 0.0)
        next_est = None if next_est_raw is None else float(next_est_raw)
        if sess is not None:
            spent_override = (
                float(payload["credits_spent"])
                if "credits_spent" in payload and payload["credits_spent"] is not None
                else None
            )
            res = sess.evaluate_and_record_phase3(
                blind_reports=payload.get("blind_reports", []),
                reference_report=payload.get("reference_report"),
                attempt_num=int(payload.get("attempt", 1)),
                max_attempts=int(payload.get("max_attempts", 3)),
                expected_agents=expected_agents,
                credits_spent_override=spent_override,
                credits_delta=float(payload.get("credits_delta", 0.0)),
                task_id=payload.get("task_id"),
                max_credits=payload.get("max_credits"),
                next_attempt_estimated_credits=next_est,
            )
        else:
            res = evaluate_phase3_attempt(
                blind_reports=payload.get("blind_reports", []),
                reference_report=payload.get("reference_report"),
                attempt_num=int(payload.get("attempt", 1)),
                max_attempts=int(payload.get("max_attempts", 3)),
                expected_agents=expected_agents,
                credits_spent=float(payload.get("credits_spent", 0.0)),
                credits_delta=float(payload.get("credits_delta", 0.0)),
                task_id=payload.get("task_id"),
                max_credits=payload.get("max_credits"),
                next_attempt_estimated_credits=next_est,
            )

    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["status"] in ("PASS", "HUMAN_APPROVED") else 2


if __name__ == "__main__":
    raise SystemExit(main())
