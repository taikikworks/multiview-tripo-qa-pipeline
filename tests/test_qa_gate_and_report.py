"""Tests for consensus QA gate (qa_gate) and HTML report generation."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from multiview_qa.qa.gate import (
    GateSession,
    GateStatus,
    evaluate_phase2_round,
    evaluate_phase3_attempt,
    stage_blind_images,
)
from multiview_qa.reports.html_report import generate_html_report


class TestQAGateAndReport(unittest.TestCase):
    def test_phase2_unanimous_pass_and_escalation(self) -> None:
        geo_ok = {"verdict": "PASS"}
        blind_ok = [{"agent": "A", "verdict": "OK"}, {"agent": "B", "verdict": "OK"}, {"agent": "C", "verdict": "OK"}]
        r1 = evaluate_phase2_round(geometry_report=geo_ok, blind_reports=blind_ok, round_num=1)
        self.assertEqual(r1["status"], GateStatus.PASS.value)

        blind_ng = [
            {"agent": "A", "verdict": "OK"},
            {"agent": "B", "verdict": "NG", "reason": "Missing horn", "failed_views": ["03_back"]},
            {"agent": "C", "verdict": "OK"},
        ]
        r2 = evaluate_phase2_round(geometry_report=geo_ok, blind_reports=blind_ng, round_num=2, max_rounds=3)
        self.assertEqual(r2["status"], GateStatus.RETRY.value)
        self.assertEqual(r2["retry_targets"], ["03_back"])

        r3 = evaluate_phase2_round(geometry_report=geo_ok, blind_reports=blind_ng, round_num=3, max_rounds=3)
        self.assertEqual(r3["status"], GateStatus.ESCALATED.value)

    def test_phase3_reference_issue_and_budget_cap(self) -> None:
        blind_ok = [{"agent": "A", "verdict": "OK"}, {"agent": "B", "verdict": "OK"}, {"agent": "C", "verdict": "OK"}]
        ref_ng = {"verdict": "FAIL", "reason": "Tail length drift"}
        res_ref = evaluate_phase3_attempt(blind_reports=blind_ok, reference_report=ref_ng, attempt_num=1, max_attempts=3)
        self.assertEqual(res_ref["status"], GateStatus.REFERENCE_ISSUE.value)

        res_budget = evaluate_phase3_attempt(
            blind_reports=blind_ok,
            reference_report={"verdict": "PASS"},
            attempt_num=1,
            credits_spent=160,
            max_credits=150,
        )
        self.assertEqual(res_budget["status"], GateStatus.BUDGET_EXCEEDED.value)

    def test_gate_session_human_approved_separation_and_blind_staging(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state_p = root / "gate.json"
            sess = GateSession(state_p, "SLR_Camera", max_credits=200)
            sess.record_evaluation(
                evaluate_phase2_round(
                    geometry_report={"verdict": "PASS"},
                    blind_reports=[
                        {"agent": "A", "verdict": "OK"},
                        {"agent": "B", "verdict": "NG"},
                        {"agent": "C", "verdict": "NG"},
                    ],
                    round_num=3,
                ),
                credits_delta=0,
            )
            self.assertEqual(sess.data["status"], GateStatus.ESCALATED.value)
            sess.record_human_decision(approved=True, reviewer="operator", note="Lever minor gap acceptable")
            self.assertEqual(sess.data["status"], GateStatus.HUMAN_APPROVED.value)

            # Reload from disk
            sess2 = GateSession(state_p, "SLR_Camera")
            self.assertEqual(sess2.data["status"], GateStatus.HUMAN_APPROVED.value)

            # Blind staging strips subject names
            src = root / "secret_triceratops_front.png"
            Image.new("RGB", (64, 64), (255, 255, 255)).save(src)
            staged = stage_blind_images([src], root / "_blind")
            self.assertEqual(Path(staged["staged_paths"][0]).name, "blind_01.png")

            # HTML report renders cleanly
            html_out = generate_html_report(
                root / "report.html",
                asset_name="SLR_Camera",
                gate_session=sess2.data,
                preview_images={"Sample": src},
            )
            body = html_out.read_text(encoding="utf-8")
            self.assertIn("HUMAN_APPROVED", body)
            self.assertIn("SLR_Camera", body)


if __name__ == "__main__":
    unittest.main()
