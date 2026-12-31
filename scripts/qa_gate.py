"""Standalone CLI wrapper for consensus QA gate evaluation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from multiview_qa.qa.gate import GateSession, evaluate_phase2_round, evaluate_phase3_attempt


def main() -> int:
    ap = argparse.ArgumentParser(description="Evaluate Phase 2 / Phase 3 multi-agent QA gate")
    ap.add_argument("--phase", choices=["phase2", "phase3"], required=True)
    ap.add_argument("--input-json", required=True, help="JSON payload containing critic reports")
    ap.add_argument("--state-json", help="Optional persistent GateSession state file")
    ap.add_argument("--asset-name", default="Asset")
    args = ap.parse_args()

    payload = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
    if args.phase == "phase2":
        res = evaluate_phase2_round(
            geometry_report=payload.get("geometry_report"),
            blind_reports=payload.get("blind_reports", []),
            round_num=int(payload.get("round", 1)),
            max_rounds=int(payload.get("max_rounds", 3)),
        )
    else:
        res = evaluate_phase3_attempt(
            blind_reports=payload.get("blind_reports", []),
            reference_report=payload.get("reference_report"),
            attempt_num=int(payload.get("attempt", 1)),
            max_attempts=int(payload.get("max_attempts", 3)),
            credits_spent=float(payload.get("credits_spent", 0.0)),
            max_credits=payload.get("max_credits"),
        )

    if args.state_json:
        sess = GateSession(Path(args.state_json), args.asset_name, max_credits=payload.get("max_credits"))
        sess.record_evaluation(res, credits_delta=float(payload.get("credits_delta", 0.0)))

    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["status"] in ("PASS", "HUMAN_APPROVED") else 2


if __name__ == "__main__":
    raise SystemExit(main())
