"""Formal regression tests for v0.5.3 fixes (Items 01, 02, 03)."""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

import requests
from PIL import Image

from multiview_qa.part_split import load_part_split_manifest, plan_part_split
from multiview_qa.providers import tripo_runner
from multiview_qa.providers.tripo import TripoProvider
from multiview_qa.qa.assembly import evaluate_assembly_geometry
from multiview_qa.qa.gate import (
    CorruptedStateError,
    GateSession,
    GateStatus,
    compute_effective_credit_charge,
    evaluate_phase3_attempt,
    stage_blind_images,
)
from multiview_qa.validation import validate_finite_sum, validate_non_negative_number

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_views(base: Path) -> tuple[Path, list[Path]]:
    views = base / "views"
    views.mkdir(parents=True, exist_ok=True)
    sources: list[Path] = []
    for i, stem in enumerate(("01_front", "02_left", "03_back", "04_right")):
        p = views / f"{stem}.png"
        Image.new("RGB", (512, 512), (80, 100 + i * 5, 140)).save(p)
        sources.append(p)
    return views, sources


def _phase3_votes(*, fail_b: bool = True) -> dict:
    return {
        "blind_reports": [
            {"agent": a, "verdict": "FAIL" if (fail_b and a == "B") else "PASS"} for a in ("A", "B", "C")
        ],
        "reference_report": {"verdict": "PASS"},
    }


def _run_gate_cli(base: Path, payload: dict, state_path: Path | None = None, phase: str = "phase3") -> tuple[int, dict]:
    in_p = base / "gate_input.json"
    in_p.write_text(json.dumps(payload), encoding="utf-8")
    cmd = [
        sys.executable,
        "-B",
        str(REPO_ROOT / "scripts" / "qa_gate.py"),
        "--phase",
        phase,
        "--input-json",
        str(in_p),
        "--asset-name",
        "example",
    ]
    if state_path is not None:
        cmd.extend(["--state-json", str(state_path)])
    proc = subprocess.run(cmd, cwd=base, capture_output=True, encoding="utf-8", timeout=20)
    raw = (proc.stdout or proc.stderr).strip()
    return proc.returncode, json.loads(raw)


class TestItem01LaptopHingeAndAssemblyQA(unittest.TestCase):
    def test_packaged_laptop_and_weapon_manifest_definitions(self) -> None:
        laptop = load_part_split_manifest("laptop_assembly")
        qa = laptop["qa"]
        self.assertEqual(qa["ground_part"], "keyboard_base")
        self.assertAlmostEqual(qa["ground_tolerance_m"], 0.001)
        self.assertEqual(qa["dimension_part"], "hinge")
        self.assertEqual(qa["expected_world_size_m"], [0.220, 0.010, 0.010])
        self.assertAlmostEqual(qa["size_tolerance_m"], 0.001)

        hinge = next(p for p in laptop["parts"] if p["id"] == "hinge")
        self.assertEqual(hinge["size_m"], [0.010, 0.010, 0.220])
        self.assertEqual(hinge["location_m"], [0.0, 0.103, 0.014])
        self.assertEqual(hinge["rotation_deg"], [0.0, 90.0, 0.0])

        # Weapon manifest keeps its own QA without laptop-specific checks
        weapon = load_part_split_manifest("weapon_assembly")
        self.assertNotIn("ground_part", weapon.get("qa", {}))
        self.assertNotIn("dimension_part", weapon.get("qa", {}))
        self.assertEqual(len(weapon["parts"]), 4)

        # Planning works without importing bpy
        plan = plan_part_split("fictional 14-inch laptop")
        self.assertEqual(len(plan["parts"]), 5)
        self.assertNotIn("bpy", sys.modules)

    def test_evaluate_assembly_geometry_pass_ground_dim_missing_and_unrounded(self) -> None:
        qa_cfg = load_part_split_manifest("laptop_assembly")["qa"]

        # 1. Valid laptop geometry (post-grounding) -> PASS
        good_aabbs = {
            "keyboard_base": ((-0.156, -0.110, 0.0), (0.156, 0.110, 0.012)),
            "hinge": ((-0.110, 0.098, 0.009), (0.110, 0.108, 0.019)),
            "display_lid": ((-0.156, 0.103, 0.011), (0.156, 0.168, 0.216307)),
            "keyboard_deck": ((-0.135, -0.029, 0.011), (0.135, 0.077, 0.014)),
            "touchpad": ((-0.056, -0.102, 0.01175), (0.056, -0.034, 0.01325)),
        }
        res_ok = evaluate_assembly_geometry(good_aabbs, qa_cfg)
        self.assertEqual(res_ok["failures"], [])
        self.assertTrue(res_ok["checks"]["overall_ground"]["passed"])
        self.assertTrue(res_ok["checks"]["ground_part"]["passed"])
        self.assertTrue(res_ok["checks"]["dimension_part"]["passed"])
        self.assertEqual(res_ok["parts"]["hinge"]["world_size_m"], [0.22, 0.01, 0.01])
        self.assertEqual(res_ok["parts"]["keyboard_base"]["z_min_m"], 0.0)

        # 2. Grounding-only violation (overall z_min=0 via another part, keyboard_base lifted 2 mm)
        float_base = dict(good_aabbs)
        float_base["keyboard_base"] = ((-0.156, -0.110, 0.002), (0.156, 0.110, 0.014))
        float_base["hinge"] = ((-0.110, 0.098, 0.0), (0.110, 0.108, 0.010))
        res_ground = evaluate_assembly_geometry(float_base, qa_cfg)
        self.assertEqual(len(res_ground["failures"]), 1)
        self.assertIn("keyboard_base", res_ground["failures"][0])
        self.assertFalse(res_ground["checks"]["ground_part"]["passed"])
        self.assertTrue(res_ground["checks"]["dimension_part"]["passed"])

        # 3. Dimension-only violation (keyboard_base grounded, hinge oriented vertically)
        bad_dim = dict(good_aabbs)
        bad_dim["hinge"] = ((-0.005, 0.098, 0.0), (0.005, 0.108, 0.220))
        res_dim = evaluate_assembly_geometry(bad_dim, qa_cfg)
        self.assertEqual(len(res_dim["failures"]), 1)
        self.assertIn("hinge", res_dim["failures"][0])
        self.assertTrue(res_dim["checks"]["ground_part"]["passed"])
        self.assertFalse(res_dim["checks"]["dimension_part"]["passed"])

        # 4. Old v0.5.2 combined bug (overall z_min=0 via vertical hinge tip, keyboard_base at +97mm)
        old_v052 = dict(good_aabbs)
        old_v052["hinge"] = ((-0.005, 0.101, 0.0), (0.005, 0.111, 0.220))
        old_v052["keyboard_base"] = ((-0.156, -0.110, 0.097), (0.156, 0.110, 0.109))
        res_old = evaluate_assembly_geometry(old_v052, qa_cfg)
        joined = " | ".join(res_old["failures"])
        self.assertIn("keyboard_base", joined)
        self.assertIn("hinge", joined)

        # 5. Missing configured target parts fail explicitly
        missing_cfg = dict(qa_cfg, ground_part="nonexistent_base", dimension_part="nonexistent_hinge")
        res_missing = evaluate_assembly_geometry(good_aabbs, missing_cfg)
        self.assertEqual(len(res_missing["failures"]), 2)
        self.assertIn("nonexistent_base", res_missing["failures"][0])
        self.assertIn("nonexistent_hinge", res_missing["failures"][1])

        # 6. Precision: comparison happens before rounding (1.0004 mm > 1.0000 mm fails)
        tight_fail = dict(good_aabbs)
        tight_fail["keyboard_base"] = ((-0.156, -0.110, 0.0010004), (0.156, 0.110, 0.0130004))
        tight_fail["hinge"] = ((-0.110, 0.098, 0.0), (0.110, 0.108, 0.010))
        res_tight = evaluate_assembly_geometry(tight_fail, qa_cfg)
        self.assertFalse(res_tight["checks"]["ground_part"]["passed"])

        # 7. Manifest without optional per-part checks (e.g., weapon) applies only overall ground check
        weapon_qa = load_part_split_manifest("weapon_assembly")["qa"]
        weapon_aabbs = {
            "pommel": ((-0.024, -0.024, 0.0), (0.024, 0.024, 0.050)),
            "blade": ((-0.023, -0.0045, 0.260), (0.023, 0.0045, 1.120)),
        }
        res_weapon = evaluate_assembly_geometry(weapon_aabbs, weapon_qa)
        self.assertEqual(res_weapon["failures"], [])
        self.assertNotIn("ground_part", res_weapon["checks"])
        self.assertNotIn("dimension_part", res_weapon["checks"])


class TestItem02BudgetValidationAndStateProtection(unittest.TestCase):
    def test_omitted_vs_null_vs_explicit_zero_next_cost_all_entry_points(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            state_p = base / "state.json"
            sess = GateSession(state_p, "example", max_credits=110)
            sess.record_evaluation({"status": "RETRY"}, credits_delta=60, task_id="prior")

            # Omitted next_attempt_estimated_credits -> halts in all 3 entry points
            rc_cli, out_cli = _run_gate_cli(base, _phase3_votes(), state_p)
            self.assertEqual((rc_cli, out_cli["status"], out_cli["action"], out_cli["do_not_regenerate_asset"]),
                             (2, "BUDGET_EXCEEDED", "halt_budget_unknown_cost", True))

            out_py = evaluate_phase3_attempt(**_phase3_votes(), attempt_num=1, max_credits=110, credits_spent=60)
            self.assertEqual((out_py["status"], out_py["action"], out_py["do_not_regenerate_asset"]),
                             ("BUDGET_EXCEEDED", "halt_budget_unknown_cost", True))

            sess_re = GateSession(state_p, "example")
            out_sess = sess_re.evaluate_and_record_phase3(**_phase3_votes(), attempt_num=1)
            self.assertEqual((out_sess["status"], out_sess["action"], out_sess["do_not_regenerate_asset"]),
                             ("BUDGET_EXCEEDED", "halt_budget_unknown_cost", True))

            # Explicit null -> halts; explicit 0 -> RETRY
            rc_null, out_null = _run_gate_cli(base, {**_phase3_votes(), "next_attempt_estimated_credits": None}, state_p)
            self.assertEqual((rc_null, out_null["status"], out_null["action"]),
                             (2, "BUDGET_EXCEEDED", "halt_budget_unknown_cost"))

            rc_zero, out_zero = _run_gate_cli(base, {**_phase3_votes(), "next_attempt_estimated_credits": 0}, state_p)
            self.assertEqual((rc_zero, out_zero["status"]), (2, "RETRY"))

            # Zero cap (max_credits=0) is an active cap: omitted halts, 60 halts, explicit 0 retries
            r_cap0_omitted = evaluate_phase3_attempt(**_phase3_votes(), attempt_num=1, max_credits=0, credits_spent=0)
            self.assertEqual((r_cap0_omitted["status"], r_cap0_omitted["action"]),
                             ("BUDGET_EXCEEDED", "halt_budget_unknown_cost"))
            r_cap0_zero = evaluate_phase3_attempt(
                **_phase3_votes(), attempt_num=1, max_credits=0, credits_spent=0, next_attempt_estimated_credits=0
            )
            self.assertEqual(r_cap0_zero["status"], "RETRY")

            # Exact remaining match (60 + 50 == 110) -> RETRY
            r_exact = evaluate_phase3_attempt(
                **_phase3_votes(), attempt_num=1, max_credits=110, credits_spent=60, next_attempt_estimated_credits=50
            )
            self.assertEqual(r_exact["status"], "RETRY")

            # Precedence preserved: PASS, INVALID_VOTES, ESCALATED, and uncapped RETRY
            r_pass = evaluate_phase3_attempt(
                **_phase3_votes(fail_b=False), attempt_num=1, max_credits=60, credits_spent=60
            )
            self.assertEqual(r_pass["status"], "PASS")
            r_inv = evaluate_phase3_attempt(
                blind_reports=[{"agent": "A", "verdict": "PASS"}],
                reference_report={"verdict": "PASS"},
                attempt_num=1,
                max_credits=60,
                credits_spent=60,
            )
            self.assertEqual(r_inv["status"], "INVALID_VOTES")
            r_esc = evaluate_phase3_attempt(
                **_phase3_votes(), attempt_num=3, max_attempts=3, max_credits=110, credits_spent=60
            )
            self.assertEqual(r_esc["status"], "ESCALATED")
            r_uncapped = evaluate_phase3_attempt(**_phase3_votes(), attempt_num=1, max_credits=None, credits_spent=60)
            self.assertEqual(r_uncapped["status"], "RETRY")

            # Valid current charge is recorded ONCE even when next retry stops due to unknown cost
            state_p2 = base / "state2.json"
            s2 = GateSession(state_p2, "example", max_credits=110)
            r_rec = s2.evaluate_and_record_phase3(
                **_phase3_votes(), attempt_num=1, credits_delta=60, task_id="task_a"
            )
            self.assertEqual(r_rec["status"], "BUDGET_EXCEEDED")
            self.assertEqual(s2.data["credits_spent"], 60.0)
            self.assertEqual(s2.data["accounted_task_ids"], ["task_a"])

    def test_invalid_numbers_rejected_before_mutation_or_file_creation(self) -> None:
        bad_values = [-10, -0.001, float("nan"), float("inf"), float("-inf"), True, False, "abc", "", object()]
        for bad in bad_values:
            with self.assertRaises(ValueError, msg=f"validate_non_negative_number should reject {bad!r}"):
                validate_non_negative_number(bad, "x", allow_none=False)
            with self.assertRaises(ValueError, msg=f"compute_effective_credit_charge should reject delta={bad!r}"):
                # Must validate even when task_id is already accounted!
                compute_effective_credit_charge(
                    prior_spent=60.0, credits_delta=bad, task_id="prior", accounted_task_ids=["prior"]
                )
        with self.assertRaises(ValueError):
            validate_finite_sum(1e308, 1e308)

        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            state_p = base / "state.json"
            sess = GateSession(state_p, "example", max_credits=110)
            sess.record_evaluation({"status": "RETRY"}, credits_delta=60, task_id="prior")
            before_bytes = state_p.read_bytes()

            # Invalid delta (-10) AND stricter max_credits (90) simultaneously -> state byte-for-byte unchanged!
            rc, out = _run_gate_cli(
                base,
                {**_phase3_votes(), "credits_delta": -10, "max_credits": 90, "task_id": "bad1", "next_attempt_estimated_credits": 60},
                state_p,
            )
            self.assertEqual(rc, 2)
            self.assertEqual(out["status"], "INVALID_INPUT")
            self.assertEqual(state_p.read_bytes(), before_bytes)

            # Boolean in JSON payload rejected before float() coercion
            for field in ("credits_delta", "max_credits", "next_attempt_estimated_credits", "credits_spent"):
                rc_b, out_b = _run_gate_cli(
                    base, {**_phase3_votes(), field: True, "next_attempt_estimated_credits": 60 if field != "next_attempt_estimated_credits" else True}, state_p
                )
                self.assertEqual((rc_b, out_b["status"]), (2, "INVALID_INPUT"), f"Failed to reject bool for {field}")
                self.assertEqual(state_p.read_bytes(), before_bytes)

            # Direct GateSession.record_evaluation / evaluate_and_record_phase3 reject invalid values without mutating disk
            with self.assertRaises(ValueError):
                sess.record_evaluation({"status": "RETRY"}, credits_delta=-5, task_id="neg")
            with self.assertRaises(ValueError):
                sess.evaluate_and_record_phase3(
                    **_phase3_votes(), attempt_num=1, credits_delta=float("nan"), max_credits=80, next_attempt_estimated_credits=60
                )
            self.assertEqual(state_p.read_bytes(), before_bytes)

            # Invalid input when state file does NOT exist must NOT create state file
            new_state = base / "must_not_exist.json"
            rc_new, out_new = _run_gate_cli(
                base, {**_phase3_votes(), "credits_delta": -1, "max_credits": 100, "next_attempt_estimated_credits": 60}, new_state
            )
            self.assertEqual((rc_new, out_new["status"]), (2, "INVALID_INPUT"))
            self.assertFalse(new_state.exists())

    def test_corrupted_state_detection_preserves_original_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            corrupt_cases = [
                ("missing_spend", {"asset_name": "x", "max_credits": 110, "history": []}),
                ("null_spend", {"asset_name": "x", "credits_spent": None, "max_credits": 110}),
                ("bool_spend", {"asset_name": "x", "credits_spent": True, "max_credits": 110}),
                ("neg_spend", {"asset_name": "x", "credits_spent": -10, "max_credits": 110}),
                ("bad_cap", {"asset_name": "x", "credits_spent": 60, "max_credits": -5}),
                ("bad_tids", {"asset_name": "x", "credits_spent": 60, "accounted_task_ids": "not_a_list"}),
                ("bad_history", {"asset_name": "x", "credits_spent": 60, "history": "not_a_list"}),
            ]
            for label, doc in corrupt_cases:
                sp = base / f"{label}.json"
                sp.write_text(json.dumps(doc), encoding="utf-8")
                before = sp.read_bytes()
                with self.assertRaises(CorruptedStateError, msg=f"Should detect {label}"):
                    GateSession(sp, "example", max_credits=90)
                self.assertEqual(sp.read_bytes(), before, f"Original bytes altered on {label}")

                rc, out = _run_gate_cli(base, {**_phase3_votes(), "next_attempt_estimated_credits": 60}, sp)
                self.assertEqual((rc, out["status"]), (2, "CORRUPTED_STATE"))
                self.assertEqual(sp.read_bytes(), before)

    def test_runner_and_provider_reject_invalid_values_and_preserve_budget_exit3_and_resume(self) -> None:
        est60 = {"estimated_credits": 60.0, "reliable": True}
        for bad in (-10.0, float("nan"), float("inf"), float("-inf"), True, False, "bad"):
            with self.assertRaises(ValueError):
                tripo_runner.check_credit_budget(est60, session_budget=55, session_spent=bad)
            with self.assertRaises(ValueError):
                tripo_runner.check_credit_budget(est60, max_credits=bad)
            with self.assertRaises(ValueError):
                tripo_runner.check_credit_budget(est60, session_budget=bad)
            with self.assertRaises(ValueError):
                tripo_runner.check_credit_budget({"estimated_credits": bad, "reliable": True}, max_credits=100)

        # Normal insufficient budget stays False
        ok, err = tripo_runner.check_credit_budget(est60, session_budget=55, session_spent=0)
        self.assertFalse(ok)
        self.assertIn("exceeds", (err or "").lower())

        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            views, _ = _make_views(base)
            calls: list[str] = []

            def block_http(self_sess, method, url, **kw):
                calls.append(f"{method} {url}")
                raise AssertionError(f"Unexpected HTTP call: {method} {url}")

            # Runner CLI dry-run & production reject -10 / nan / inf / -inf with exit 2 and 0 HTTP calls
            for bad_str in ("-10", "nan", "inf", "-inf"):
                out_glb = base / f"run_{bad_str}.glb"
                sum_p = base / f"run_{bad_str}.summary.json"
                with mock.patch.dict(os.environ, {"TRIPO_API_KEY": "tsk_dummy_123456"}), \
                        mock.patch.object(requests.Session, "request", new=block_http), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    rc_dry = tripo_runner.main([
                        "--dry-run", "--input-dir", str(views), "--out-glb", str(out_glb),
                        "--session-budget", "55", f"--session-spent={bad_str}", "--output-json", str(sum_p),
                    ])
                    rc_prod = tripo_runner.main([
                        "--input-dir", str(views), "--out-glb", str(out_glb),
                        "--session-budget", "55", f"--session-spent={bad_str}", "--output-json", str(sum_p),
                    ])
                self.assertEqual(rc_dry, 2)
                self.assertEqual(rc_prod, 2)
                self.assertEqual(json.loads(sum_p.read_text(encoding="utf-8"))["status"], "invalid_input")
                self.assertEqual(len(calls), 0)

            # Normal budget shortfall -> exit 3 (budget_exceeded) and 0 HTTP calls
            out_ok = base / "over.glb"
            sum_ok = base / "over.summary.json"
            with mock.patch.dict(os.environ, {"TRIPO_API_KEY": "tsk_dummy_123456"}), \
                    mock.patch.object(requests.Session, "request", new=block_http), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc_over = tripo_runner.main([
                    "--dry-run", "--input-dir", str(views), "--out-glb", str(out_ok),
                    "--session-budget", "55", "--session-spent", "0", "--output-json", str(sum_ok),
                ])
            self.assertEqual(rc_over, 3)
            self.assertEqual(json.loads(sum_ok.read_text(encoding="utf-8"))["status"], "budget_exceeded")

            # TripoProvider rejects invalid numeric values BEFORE spawning subprocess or HTTP
            prov = TripoProvider()
            for bad in (-10, float("nan"), float("inf"), float("-inf"), True, False):
                with mock.patch("subprocess.run", side_effect=AssertionError("subprocess must not run")):
                    with self.assertRaises(ValueError):
                        prov.generate(views, base / "p.glb", dry_run=True, session_budget=55, session_spent=bad)
                    with self.assertRaises(ValueError):
                        prov.generate(views, base / "p.glb", dry_run=False, session_budget=55, session_spent=bad)

            # Existing task resume (--resume) still recovers cleanly without POST /task
            resume_glb = base / "resume.glb"
            resume_state = resume_glb.with_suffix(".state.json")
            resume_state.write_text(
                json.dumps({"task_id": "tid_existing", "status": "submitted", "credits_before": 1000.0}),
                encoding="utf-8",
            )
            fake_glb = b"glTF" + (2).to_bytes(4, "little") + (20).to_bytes(4, "little") + b"\x00" * 8
            http_log: list[tuple[str, str]] = []

            class FakeResp:
                def __init__(self, status_code=200, payload=None, content=b""):
                    self.status_code = status_code
                    self._payload = payload
                    self._content = content
                    self.headers = {}
                    self.text = json.dumps(payload) if payload is not None else ""

                def raise_for_status(self):
                    if self.status_code >= 400:
                        raise requests.HTTPError(f"HTTP {self.status_code}")

                def json(self):
                    return self._payload

                def iter_content(self, chunk_size=65536):
                    yield self._content

            def fake_request(self_sess, method, url, **kw):
                http_log.append((method, url))
                if url.endswith("/user/balance"):
                    return FakeResp(200, {"code": 0, "data": {"balance": 940.0}})
                if url.endswith("/task/tid_existing"):
                    return FakeResp(200, {"code": 0, "data": {"status": "success", "progress": 100, "output": {"pbr_model": "https://cdn.example/m.glb"}}})
                if url == "https://cdn.example/m.glb":
                    return FakeResp(200, content=fake_glb)
                raise AssertionError(f"Unexpected call during resume: {method} {url}")

            with mock.patch.dict(os.environ, {"TRIPO_API_KEY": "tsk_dummy_123456"}), \
                    mock.patch.object(tripo_runner, "load_dotenv", return_value=[]), \
                    mock.patch.object(requests.Session, "request", new=fake_request), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc_res = tripo_runner.main(["--resume", "--out-glb", str(resume_glb)])
            self.assertEqual(rc_res, 0)
            self.assertTrue(resume_glb.is_file())
            self.assertFalse(any(m == "POST" for m, _ in http_log))


class TestItem03PartialCopyCleanup(unittest.TestCase):
    def test_partial_write_before_failure_cleans_new_run_and_preserves_everything_else(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td).resolve() / "shared"
            parent.mkdir()
            srcs = [parent / "1.png", parent / "2.png"]
            for idx, s in enumerate(srcs, 1):
                s.write_bytes(f"original-{idx}".encode("ascii"))
            same_name = parent / "blind_01.png"
            same_name.write_bytes(b"existing-same-name")
            unrelated = parent / "keep.txt"
            unrelated.write_bytes(b"unrelated-file")

            # Prior successful run
            stage_blind_images(srcs, parent)

            def snapshot() -> dict[str, bytes | None]:
                return {
                    str(p.relative_to(parent)): p.read_bytes() if p.is_file() else None
                    for p in sorted(parent.rglob("*"))
                }

            before = snapshot()
            real_copy2 = shutil.copy2

            def partial_fail(src, dst, *a, **kw):
                if Path(dst).name == "blind_02.png":
                    Path(dst).write_bytes(b"partial")
                    raise OSError("simulated disk full after 7 bytes")
                return real_copy2(src, dst, *a, **kw)

            with mock.patch("shutil.copy2", side_effect=partial_fail), \
                    mock.patch("shutil.rmtree", side_effect=AssertionError("rmtree must not be called")):
                with self.assertRaisesRegex(OSError, "simulated disk full after 7 bytes"):
                    stage_blind_images(srcs, parent)

            self.assertEqual(before, snapshot())

    def test_cleanup_error_warns_while_preserving_original_copy_exception(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td).resolve() / "shared"
            parent.mkdir()
            srcs = [parent / "1.png", parent / "2.png"]
            for s in srcs:
                s.write_bytes(b"orig")

            def fail_on_first(src, dst, *a, **kw):
                Path(dst).write_bytes(b"partial")
                raise OSError("original copy error")

            with mock.patch("shutil.copy2", side_effect=fail_on_first), \
                    mock.patch.object(Path, "rmdir", side_effect=OSError("dir busy")):
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    with self.assertRaisesRegex(OSError, "original copy error"):
                        stage_blind_images(srcs, parent)
                self.assertTrue(any(issubclass(w.category, RuntimeWarning) for w in caught))


if __name__ == "__main__":
    unittest.main()
