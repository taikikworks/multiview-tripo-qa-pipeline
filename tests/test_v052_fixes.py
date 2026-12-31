"""Formal regression tests for v0.5.2 fixes (Items 01, 02, 03)."""

from __future__ import annotations

import concurrent.futures
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
from PIL import Image

from multiview_qa.part_split import plan_part_split
from multiview_qa.providers import tripo_runner
from multiview_qa.providers.tripo import TripoProvider
from multiview_qa.qa.gate import GateSession, GateStatus, evaluate_phase3_attempt, stage_blind_images

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_views(base: Path) -> tuple[Path, list[Path]]:
    views = base / "views"
    views.mkdir(parents=True, exist_ok=True)
    sources: list[Path] = []
    for i, stem in enumerate(("01_front", "02_left", "03_back", "04_right")):
        p = views / f"{stem}.png"
        Image.new("RGB", (512, 512), (70, 90 + i * 5, 130)).save(p)
        sources.append(p)
    return views, sources


class TestItem01SafeBlindStaging(unittest.TestCase):
    def test_preserves_existing_files_and_supports_repeated_and_parallel_runs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            _, sources = _make_views(base)
            parent = base / "shared"
            parent.mkdir()
            sentinel = parent / "blind_01.png"
            sentinel.write_bytes(b"user important file")
            unrelated = parent / "notes.txt"
            unrelated.write_text("do not delete", encoding="utf-8")

            with mock.patch("shutil.rmtree", side_effect=AssertionError("shutil.rmtree must never be called")):
                r1 = stage_blind_images(sources, parent)
                r2 = stage_blind_images(sources, parent)
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                    par = list(ex.map(lambda _: stage_blind_images(sources, parent), range(4)))

            self.assertEqual(sentinel.read_bytes(), b"user important file")
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "do not delete")

            all_runs = [r1, r2, *par]
            run_dirs = [Path(r["staging_dir"]).resolve() for r in all_runs]
            self.assertEqual(len(set(run_dirs)), len(all_runs))
            for r, d in zip(all_runs, run_dirs):
                self.assertEqual(d.parent, parent)
                self.assertEqual(len(r["staged_paths"]), 4)
                for idx, sp in enumerate(r["staged_paths"], 1):
                    p = Path(sp).resolve()
                    self.assertEqual(p.parent, d)
                    self.assertEqual(p.name, f"blind_{idx:02d}.png")
                    self.assertEqual(p.read_bytes(), sources[idx - 1].read_bytes())

    def test_existing_file_path_raises_and_mid_copy_failure_preserves_sources_and_prior(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            # Place source images directly inside parent directory
            parent = base / "direct_parent"
            parent.mkdir()
            sources = []
            for i in range(2):
                p = parent / f"src_{i}.png"
                Image.new("RGB", (64, 64), (10, 20 + i, 30)).save(p)
                sources.append(p)

            # File at staging_dir path must raise without replacing file
            file_target = base / "not_a_dir.txt"
            file_target.write_text("keep me", encoding="utf-8")
            with self.assertRaises(NotADirectoryError):
                stage_blind_images(sources, file_target)
            self.assertEqual(file_target.read_text(encoding="utf-8"), "keep me")

            # First valid run directly under parent where sources live
            prior = stage_blind_images(sources, parent)
            self.assertTrue(Path(prior["staged_paths"][0]).is_file())

            # Simulate failure on 2nd copy: must clean up only failed run and preserve sources + prior run
            real_copy2 = shutil.copy2
            call_count = 0

            def failing_copy2(src, dst, *a, **kw):
                nonlocal call_count
                call_count += 1
                if call_count == 2:
                    raise OSError("simulated disk error")
                return real_copy2(src, dst, *a, **kw)

            with mock.patch("shutil.copy2", side_effect=failing_copy2):
                with self.assertRaises(OSError):
                    stage_blind_images(sources, parent)

            for s in sources:
                self.assertTrue(s.is_file())
            for p in prior["staged_paths"]:
                self.assertTrue(Path(p).is_file())


class TestItem02UnifiedSessionBudgets(unittest.TestCase):
    def _run_provider_dry(self, views: Path, dest: Path, limit: float, spent: float) -> dict:
        summary = dest.with_suffix(".summary.json")

        def local_runner(cmd, **kwargs):
            self.assertEqual(list(cmd[1:3]), ["-m", "multiview_qa.providers.tripo_runner"])
            rc = tripo_runner.main(cmd[3:])
            return subprocess.CompletedProcess(cmd, rc, stdout="", stderr=f"rc={rc}")

        with mock.patch.dict(os.environ, {"TRIPO_API_KEY": ""}), \
                mock.patch.object(tripo_runner, "load_dotenv", return_value=[]), \
                mock.patch.object(requests.Session, "request", side_effect=AssertionError("no HTTP allowed")), \
                mock.patch("subprocess.run", side_effect=local_runner), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                res = TripoProvider().generate(
                    views, dest, dry_run=True, session_budget=limit, session_spent=spent
                )
                return res.metadata
            except RuntimeError as exc:
                self.assertIn("budget", str(exc).lower())
                self.assertTrue(summary.is_file())
                return json.loads(summary.read_text(encoding="utf-8"))

    def test_provider_and_runner_session_budget_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            views, _ = _make_views(base)

            r_block = self._run_provider_dry(views, base / "a.glb", 110, 60)
            self.assertEqual(r_block["status"], "budget_exceeded")
            self.assertEqual(r_block["estimated_credits"], 60.0)

            r_exact = self._run_provider_dry(views, base / "b.glb", 120, 60)
            self.assertEqual(r_exact["status"], "dry_run_ok")
            self.assertEqual((r_exact["session_budget"], r_exact["session_spent"]), (120.0, 60.0))

            r_zero = self._run_provider_dry(views, base / "c.glb", 0, 0)
            self.assertEqual(r_zero["status"], "budget_exceeded")

    def test_phase3_session_budget_matrix_and_cli(self) -> None:
        blind_fail = [{"agent": a, "verdict": "FAIL" if a == "B" else "PASS"} for a in "ABC"]
        blind_pass = [{"agent": a, "verdict": "PASS"} for a in "ABC"]

        def run_gate_cli(base: Path, *, cap, prior_spent, extra_payload):
            state_p = base / "session.json"
            sess = GateSession(state_p, "probe", max_credits=cap)
            if prior_spent:
                sess.record_evaluation({"status": "RETRY"}, credits_delta=prior_spent, task_id="prior")
            payload = {
                "blind_reports": blind_fail,
                "reference_report": {"verdict": "PASS"},
                "attempt": 1,
                "max_attempts": 3,
                "next_attempt_estimated_credits": 60,
            }
            payload.update(extra_payload)
            in_p = base / "input.json"
            in_p.write_text(json.dumps(payload), encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(REPO_ROOT / "scripts" / "qa_gate.py"),
                    "--phase",
                    "phase3",
                    "--asset-name",
                    "probe",
                    "--input-json",
                    str(in_p),
                    "--state-json",
                    str(state_p),
                ],
                cwd=base,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            return proc.returncode, json.loads(proc.stdout), json.loads(state_p.read_text(encoding="utf-8"))

        # Row 1: total=110, saved=60, delta=0, next=60 -> BUDGET_EXCEEDED, spent=60
        with tempfile.TemporaryDirectory() as td:
            rc, out, st = run_gate_cli(Path(td), cap=110, prior_spent=60, extra_payload={})
            self.assertEqual(rc, 2)
            self.assertEqual(out["status"], GateStatus.BUDGET_EXCEEDED.value)
            self.assertEqual(out["action"], "halt_budget_exceeded")
            self.assertTrue(out["do_not_regenerate_asset"])
            self.assertEqual(st["credits_spent"], 60.0)

        # Row 2: total=110, saved=0, delta=60 (new ID), next=60 -> BUDGET_EXCEEDED, spent=60; replay stays 60
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            rc, out, st = run_gate_cli(d, cap=110, prior_spent=0, extra_payload={"credits_delta": 60, "task_id": "new1"})
            self.assertEqual(rc, 2)
            self.assertEqual(out["status"], GateStatus.BUDGET_EXCEEDED.value)
            self.assertTrue(out["do_not_regenerate_asset"])
            self.assertEqual(st["credits_spent"], 60.0)
            # Replaying same task_id must NOT double count
            sess_reload = GateSession(d / "session.json", "probe")
            res2 = sess_reload.evaluate_and_record_phase3(
                blind_reports=blind_fail,
                reference_report={"verdict": "PASS"},
                attempt_num=1,
                credits_delta=60,
                task_id="new1",
                next_attempt_estimated_credits=60,
            )
            self.assertEqual(res2["status"], GateStatus.BUDGET_EXCEEDED.value)
            self.assertEqual(sess_reload.data["credits_spent"], 60.0)

        # Row 3: total=120, saved=60, delta=60 (already accounted prior), next=60 -> RETRY, spent=60
        with tempfile.TemporaryDirectory() as td:
            rc, out, st = run_gate_cli(
                Path(td), cap=120, prior_spent=60, extra_payload={"credits_delta": 60, "task_id": "prior"}
            )
            self.assertEqual(rc, 2)
            self.assertEqual(out["status"], GateStatus.RETRY.value)
            self.assertEqual(st["credits_spent"], 60.0)

        # Row 4: total=0, saved=0, delta=0, next=60 -> BUDGET_EXCEEDED
        with tempfile.TemporaryDirectory() as td:
            rc, out, st = run_gate_cli(Path(td), cap=0, prior_spent=0, extra_payload={})
            self.assertEqual(rc, 2)
            self.assertEqual(out["status"], GateStatus.BUDGET_EXCEEDED.value)
            self.assertTrue(out["do_not_regenerate_asset"])
            self.assertEqual(st["credits_spent"], 0.0)

        # Unknown next cost with active cap halts; PASS and INVALID_VOTES do NOT reserve next cost
        res_unknown = evaluate_phase3_attempt(
            blind_reports=blind_fail,
            reference_report={"verdict": "PASS"},
            attempt_num=1,
            credits_spent=0,
            max_credits=100,
            next_attempt_estimated_credits=None,
        )
        self.assertEqual(res_unknown["status"], GateStatus.BUDGET_EXCEEDED.value)
        self.assertTrue(res_unknown["do_not_regenerate_asset"])

        res_pass = evaluate_phase3_attempt(
            blind_reports=blind_pass,
            reference_report={"verdict": "PASS"},
            attempt_num=1,
            credits_spent=60,
            max_credits=60,
            next_attempt_estimated_credits=60,
        )
        self.assertEqual(res_pass["status"], GateStatus.PASS.value)

        res_inv = evaluate_phase3_attempt(
            blind_reports=[{"agent": "A", "verdict": "PASS"}],
            reference_report={"verdict": "PASS"},
            attempt_num=1,
            credits_spent=60,
            max_credits=60,
            next_attempt_estimated_credits=60,
        )
        self.assertEqual(res_inv["status"], GateStatus.INVALID_VOTES.value)

        # Corrupted state file must raise instead of resetting spend to 0
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "corrupt.json"
            bad.write_text("{invalid", encoding="utf-8")
            with self.assertRaises(ValueError):
                GateSession(bad, "probe", max_credits=100)


class TestItem03PartSplitPackagedAssembly(unittest.TestCase):
    def test_plan_parts_resolves_persistent_absolute_files_from_special_char_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            special_cwd = Path(td) / "部品 テスト #1"
            special_cwd.mkdir()
            old_cwd = Path.cwd()
            try:
                os.chdir(special_cwd)
                for subject, expected_count in (("fictional 14-inch laptop", 5), ("medieval longsword", 4)):
                    plan = plan_part_split(subject)
                    self.assertEqual(len(plan["parts"]), expected_count)
                    argv = plan["assembly_argv"]
                    self.assertIsInstance(argv, list)
                    self.assertTrue(plan["assembly_command"])
                    for flag in ("-P", "--manifest"):
                        self.assertIn(flag, argv)
                        target = Path(argv[argv.index(flag) + 1])
                        self.assertTrue(target.is_absolute(), f"{flag} should be absolute: {target}")
                        self.assertTrue(target.is_file(), f"{flag} target missing: {target}")

                # Unmatched subject returns no command
                plain = plan_part_split("plain stone cube")
                self.assertIsNone(plain["assembly_command"])
                self.assertIsNone(plain["assembly_argv"])
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
