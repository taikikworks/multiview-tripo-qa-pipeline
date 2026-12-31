"""Comprehensive regression test suite for v0.5.1 fixes (Items 01, 02, 03, 04, 08)."""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import re
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import requests
from PIL import Image

from multiview_qa.benchmarks.synthetic_fault_benchmark import run_synthetic_fault_benchmark
from multiview_qa.cli import main as cli_main
from multiview_qa.config import list_presets, load_preset
from multiview_qa.part_split import list_part_split_manifests, plan_part_split
from multiview_qa.providers import get_provider
from multiview_qa.providers import tripo_runner as runner
from multiview_qa.qa.consensus import evaluate_cross_model_panel
from multiview_qa.qa.gate import GateSession, GateStatus, evaluate_phase2_round, evaluate_phase3_attempt
from multiview_qa.qa.multi_model import CriticBackendConfig, invoke_critic_backend, run_multi_model_panel
from multiview_qa.reports.html_report import encode_relative_url, generate_html_report

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_png(path: Path, color: tuple[int, int, int] = (80, 120, 160), size: tuple[int, int] = (512, 512)) -> Path:
    im = Image.new("RGB", size, (255, 255, 255))
    for y in range(96, size[1] - 96):
        for x in range(160, size[0] - 160):
            im.putpixel((x, y), color)
    im.save(path, "PNG")
    return path


def _make_valid_glb(path: Path) -> Path:
    json_bytes = b'{"asset":{"version":"2.0"}}'
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "
    total_len = 12 + 8 + len(json_bytes)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    chunk = struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    path.write_bytes(header + chunk)
    return path


class TestItem01Packaging(unittest.TestCase):
    def test_package_resources_and_providers(self) -> None:
        self.assertEqual(len(list_presets()), 16)
        self.assertEqual(sorted(list_part_split_manifests()), ["laptop_assembly", "weapon_assembly"])

        unity = load_preset("unity")
        self.assertEqual(unity["name"], "unity")

        # External YAML file loading still works
        with tempfile.TemporaryDirectory() as td:
            ext_yaml = Path(td) / "custom_preset.yaml"
            ext_yaml.write_text("name: custom_test\ntarget_tris: 12345\n", encoding="utf-8")
            custom = load_preset(ext_yaml)
            self.assertEqual(custom["name"], "custom_test")
            self.assertEqual(custom["target_tris"], 12345)

        plan = plan_part_split("fictional 14-inch laptop")
        self.assertGreater(len(plan["parts"]), 0)

        synth = run_synthetic_fault_benchmark()
        self.assertGreaterEqual(synth["summary"]["f1_score"], 0.99)

        # TripoProvider dry_run works without relying on REPO_ROOT/scripts
        with tempfile.TemporaryDirectory() as td:
            views = Path(td) / "views"
            views.mkdir()
            for n in ("01_front.png", "02_left.png", "03_back.png", "04_right.png"):
                _make_png(views / n)
            out_glb = Path(td) / "out.glb"
            prov = get_provider("tripo3d")
            res = prov.generate(views, out_glb, dry_run=True, strict_views=True)
            self.assertEqual(res.status, "dry_run_ok")


class TestItem02DoubleBillingAndRecovery(unittest.TestCase):
    def _run_ambiguous(self, mode: str | int) -> None:
        calls: list[tuple[str, str]] = []

        def fake_request(_self, method, url, **kwargs):
            calls.append((method.upper(), url))
            if mode == "timeout":
                raise requests.Timeout("Simulated timeout")
            if mode == "conn_error":
                raise requests.ConnectionError("Simulated disconnect")
            resp = requests.Response()
            resp.url = url
            if mode == "ok_missing_tid":
                resp.status_code = 200
                resp._content = json.dumps({"code": 0, "data": {}}).encode("utf-8")
            else:
                resp.status_code = int(mode)
                resp._content = b"unparseable gateway body"
            return resp

        args = runner.build_parser().parse_args(["--model", "auto"])
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "asset.state.json"
            files = [{"type": "png", "file_token": f"tok-{i}"} for i in range(4)]
            with mock.patch.object(requests.Session, "request", new=fake_request), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(RuntimeError):
                    runner.submit_task("tsk_dummy_123456", files, args, state_path, {})

            self.assertEqual(len(calls), 1, f"Mode {mode} sent {len(calls)} POSTs instead of 1")
            self.assertEqual(calls[0][0], "POST")
            self.assertTrue(state_path.is_file())
            st = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(st["status"], "uncertain_submit")

            # Re-running against the same output path MUST make 0 additional POSTs
            views = Path(td) / "views"
            views.mkdir()
            _make_png(views / "01_front.png")
            calls.clear()
            with mock.patch.dict(os.environ, {"TRIPO_API_KEY": "tsk_dummy_123456"}), \
                    mock.patch.object(requests.Session, "request", new=fake_request), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = runner.main(["--input-dir", str(views), "--out-glb", str(Path(td) / "asset.glb")])
            self.assertEqual(rc, 4)
            self.assertEqual(len(calls), 0)

    def test_ambiguous_responses_stop_after_single_post(self) -> None:
        for mode in ("timeout", "conn_error", 500, 502, 504, 200, "ok_missing_tid"):
            with self.subTest(mode=mode):
                self._run_ambiguous(mode)

    def test_allowlisted_model_unsupported_falls_back_only_in_auto(self) -> None:
        calls: list[str | None] = []

        def fake_request(_self, method, url, **kwargs):
            payload = kwargs.get("json") or {}
            calls.append(payload.get("model_version"))
            resp = requests.Response()
            resp.url = url
            if len(calls) == 1:
                resp.status_code = 400
                resp._content = json.dumps({"code": 2006, "message": "unsupported model_version"}).encode("utf-8")
            else:
                resp.status_code = 200
                resp._content = json.dumps({"code": 0, "data": {"task_id": "tid_fallback_ok"}}).encode("utf-8")
            return resp

        args = runner.build_parser().parse_args(["--model", "auto"])
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "fb.state.json"
            with mock.patch.object(requests.Session, "request", new=fake_request), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                tid, mv = runner.submit_task("tsk_dummy_123456", [], args, state_path, {})
            self.assertEqual(tid, "tid_fallback_ok")
            self.assertEqual(mv, "v3.0-20250812")
            self.assertEqual(calls, ["v3.1-20260211", "v3.0-20250812"])

    def test_429_and_auth_errors_halt_without_fallback(self) -> None:
        for code in (401, 403, 429):
            with self.subTest(http_code=code):
                calls = []

                def fake_request(_self, method, url, **kwargs):
                    calls.append(method)
                    resp = requests.Response()
                    resp.url = url
                    resp.status_code = code
                    resp._content = json.dumps({"code": 9999, "message": "rejected"}).encode("utf-8")
                    return resp

                args = runner.build_parser().parse_args(["--model", "auto"])
                with tempfile.TemporaryDirectory() as td:
                    state_path = Path(td) / "rej.state.json"
                    with mock.patch.object(requests.Session, "request", new=fake_request), \
                            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        with self.assertRaises(RuntimeError):
                            runner.submit_task("tsk_dummy_123456", [], args, state_path, {})
                    self.assertEqual(len(calls), 1)

    def test_corrupted_state_and_submitting_block_resubmit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            views = Path(td) / "views"
            views.mkdir()
            _make_png(views / "01_front.png")
            out_glb = Path(td) / "x.glb"
            state_p = out_glb.with_suffix(".state.json")

            # Corrupted state file must NOT be treated as empty
            state_p.write_text("{corrupted json", encoding="utf-8")
            with mock.patch.dict(os.environ, {"TRIPO_API_KEY": "tsk_dummy_123456"}), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(runner.main(["--input-dir", str(views), "--out-glb", str(out_glb)]), 4)

            # In-flight 'submitting' state must also block re-submit
            state_p.write_text(json.dumps({"status": "submitting"}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"TRIPO_API_KEY": "tsk_dummy_123456"}), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(runner.main(["--input-dir", str(views), "--out-glb", str(out_glb)]), 4)

    def test_resume_recovers_without_new_post_and_preserves_original_balance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_glb = Path(td) / "resumed.glb"
            state_p = out_glb.with_suffix(".state.json")
            summary_p = Path(td) / "summary.json"
            state_p.write_text(
                json.dumps({"task_id": "tid_existing_1", "status": "submitted", "credits_before": 1000.0}),
                encoding="utf-8",
            )
            valid_glb = _make_valid_glb(Path(td) / "src_mock.glb").read_bytes()
            methods: list[tuple[str, str]] = []

            def fake_request(_self, method, url, **kwargs):
                methods.append((method.upper(), url))
                resp = requests.Response()
                resp.url = url
                resp.status_code = 200
                if url.endswith("/user/balance"):
                    resp._content = json.dumps({"code": 0, "data": {"balance": 940.0}}).encode("utf-8")
                elif url.endswith("/task/tid_existing_1"):
                    resp._content = json.dumps(
                        {"code": 0, "data": {"status": "success", "progress": 100, "output": {"pbr_model": "https://dl.example.com/m.glb"}}}
                    ).encode("utf-8")
                elif url == "https://dl.example.com/m.glb":
                    resp._content = valid_glb
                    resp._content_consumed = True
                return resp

            with mock.patch.dict(os.environ, {"TRIPO_API_KEY": "tsk_dummy_123456"}), \
                    mock.patch.object(requests.Session, "request", new=fake_request), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = runner.main(["--resume", "--out-glb", str(out_glb), "--output-json", str(summary_p)])

            self.assertEqual(rc, 0)
            self.assertFalse(any(m == "POST" for m, _ in methods))
            summary = json.loads(summary_p.read_text(encoding="utf-8"))
            self.assertEqual(summary["credits_before"], 1000.0)
            self.assertEqual(summary["credits_after"], 940.0)
            self.assertEqual(summary["credits_used"], 60.0)
            self.assertEqual(summary["credits_used_source"], "balance_delta_estimated")


class TestItem03StrictPanelValidation(unittest.TestCase):
    def test_phase2_and_phase3_strict_ballot_cases(self) -> None:
        cases = [
            ("BCA_pass", [{"agent": "B", "verdict": "PASS"}, {"agent": "C", "verdict": "OK"}, {"agent": "A", "verdict": "PASS"}], True),
            ("AAA_dup", [{"agent": "A", "verdict": "PASS"}, {"agent": "A", "verdict": "PASS"}, {"agent": "A", "verdict": "PASS"}], False),
            ("AB_short", [{"agent": "A", "verdict": "PASS"}, {"agent": "B", "verdict": "PASS"}], False),
            ("ABD_wrong_id", [{"agent": "A", "verdict": "PASS"}, {"agent": "B", "verdict": "PASS"}, {"agent": "D", "verdict": "PASS"}], False),
            ("ABCD_extra_neg", [{"agent": "A", "verdict": "PASS"}, {"agent": "B", "verdict": "PASS"}, {"agent": "C", "verdict": "PASS"}, {"agent": "D", "verdict": "FAIL"}], False),
            ("empty_id", [{"agent": "", "verdict": "PASS"}, {"agent": "B", "verdict": "PASS"}, {"agent": "C", "verdict": "PASS"}], False),
            ("missing_verdict", [{"agent": "A"}, {"agent": "B", "verdict": "PASS"}, {"agent": "C", "verdict": "PASS"}], False),
            ("one_fail", [{"agent": "A", "verdict": "PASS"}, {"agent": "B", "verdict": "FAIL"}, {"agent": "C", "verdict": "PASS"}], False),
        ]
        for label, votes, expect_pass in cases:
            for phase in (2, 3):
                with self.subTest(label=label, phase=phase):
                    if phase == 2:
                        res = evaluate_phase2_round(geometry_report={"verdict": "PASS"}, blind_reports=votes, round_num=1)
                    else:
                        res = evaluate_phase3_attempt(reference_report={"verdict": "PASS"}, blind_reports=votes, attempt_num=1)
                    if expect_pass:
                        self.assertEqual(res["status"], GateStatus.PASS.value)
                    else:
                        self.assertNotIn(res["status"], (GateStatus.PASS.value, GateStatus.HUMAN_APPROVED.value))
                        if label != "one_fail":
                            self.assertEqual(res["status"], GateStatus.INVALID_VOTES.value)
                            self.assertTrue(res["do_not_regenerate_asset"])

        # Missing required Geometry / Reference report must NOT pass
        valid_votes = [{"agent": "A", "verdict": "PASS"}, {"agent": "B", "verdict": "PASS"}, {"agent": "C", "verdict": "PASS"}]
        r2_no_geo = evaluate_phase2_round(geometry_report=None, blind_reports=valid_votes, round_num=1)
        r3_no_ref = evaluate_phase3_attempt(reference_report=None, blind_reports=valid_votes, attempt_num=1)
        self.assertEqual(r2_no_geo["status"], GateStatus.INVALID_VOTES.value)
        self.assertEqual(r3_no_ref["status"], GateStatus.INVALID_VOTES.value)

    def test_qa_gate_cli_exits_nonzero_on_invalid_votes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "bad.json"
            p.write_text(
                json.dumps({
                    "geometry_report": {"verdict": "PASS"},
                    "blind_reports": [{"agent": "A", "verdict": "PASS"}, {"agent": "A", "verdict": "PASS"}, {"agent": "A", "verdict": "PASS"}],
                }),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "scripts" / "qa_gate.py"), "--phase", "phase2", "--input-json", str(p)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0)

    def test_model_output_cannot_overwrite_configured_agent_id(self) -> None:
        cfg = CriticBackendConfig(
            vendor="mock",
            model="test-model",
            agent_id="B",
            mock_fn=lambda _imgs, _p: {"agent": "A", "verdict": "PASS", "reason": "spoof attempt"},
        )
        vote = invoke_critic_backend(cfg, [])
        self.assertEqual(vote["agent"], "B")

        # Duplicate IDs in consensus panel rejected
        c = evaluate_cross_model_panel(
            [{"agent": "A", "model": "m1", "verdict": "PASS"}, {"agent": "A", "model": "m2", "verdict": "PASS"}],
            expected_agents=["A", "B"],
        )
        self.assertFalse(c["valid"])
        self.assertFalse(c["unanimous_pass"])


class TestItem04UnifiedBudgetEstimation(unittest.TestCase):
    def test_budget_caps_60_vs_55_session_and_unknown_model(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            views = Path(td) / "views"
            views.mkdir()
            _make_png(views / "01_front.png")
            out_glb = Path(td) / "out.glb"
            summary = Path(td) / "sum.json"

            # Default v3.1 detailed+texture+pbr = 60 credits: cap 55 -> exit 3, cap 60 -> exit 0
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc55 = runner.main(["--dry-run", "--input-dir", str(views), "--out-glb", str(out_glb), "--max-credits", "55"])
                rc60 = runner.main(["--dry-run", "--input-dir", str(views), "--out-glb", str(out_glb), "--max-credits", "60", "--output-json", str(summary)])
            self.assertEqual(rc55, 3)
            self.assertEqual(rc60, 0)
            sdata = json.loads(summary.read_text(encoding="utf-8"))
            self.assertEqual(sdata["estimated_credits"], 60.0)
            self.assertIn("verified_at", sdata["credit_estimate"])

            # Production mode with --max-credits 55 stops with exit 3 and 0 HTTP calls
            calls = []

            def fail_if_called(*args, **kwargs):
                calls.append(args)
                raise AssertionError("HTTP should not be called when over budget")

            with mock.patch.dict(os.environ, {"TRIPO_API_KEY": "tsk_dummy_123456"}), \
                    mock.patch.object(requests.Session, "request", new=fail_if_called), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc_prod55 = runner.main(["--input-dir", str(views), "--out-glb", str(out_glb), "--max-credits", "55"])
            self.assertEqual(rc_prod55, 3)
            self.assertEqual(len(calls), 0)

            # Session budget: spent 60 + next 60 > 110 -> exit 3
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc_sess = runner.main([
                    "--dry-run", "--input-dir", str(views), "--out-glb", str(out_glb),
                    "--session-budget", "110", "--session-spent", "60",
                ])
            self.assertEqual(rc_sess, 3)

            # Unknown model with budget cap active -> fail safe (exit 3)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc_unk = runner.main([
                    "--dry-run", "--input-dir", str(views), "--out-glb", str(out_glb),
                    "--model", "v99.9-unknown", "--max-credits", "100",
                ])
            self.assertEqual(rc_unk, 3)

            # GateSession budget & double-count guard
            sess = GateSession(Path(td) / "gate.json", "Asset", max_credits=110)
            res_ok = evaluate_phase3_attempt(
                blind_reports=[{"agent": "A", "verdict": "PASS"}, {"agent": "B", "verdict": "PASS"}, {"agent": "C", "verdict": "PASS"}],
                reference_report={"verdict": "PASS"},
                attempt_num=1,
            )
            sess.record_evaluation(res_ok, credits_delta=60, task_id="tid_1")
            sess.record_evaluation(res_ok, credits_delta=60, task_id="tid_1")  # Duplicate task_id must not double-count!
            self.assertEqual(sess.data["credits_spent"], 60.0)
            can_ok, _ = sess.can_afford(60.0)
            self.assertFalse(can_ok)


class TestItem08HtmlViewerRelativePaths(unittest.TestCase):
    def test_relative_glb_url_and_http_200_including_spaces_and_japanese(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            glb_dir = root / "examples" / "モデル #1"
            glb_dir.mkdir(parents=True)
            glb_path = glb_dir / "sample asset テスト#1.glb"
            # Copy real sample_asset.glb so inspect_mesh succeeds cleanly
            glb_path.write_bytes((REPO_ROOT / "examples" / "sample_asset.glb").read_bytes())

            html_path = root / "out" / "demo_report.html"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(["inspect", str(glb_path), "--preset", "unity", "--html-out", str(html_path)])
            self.assertEqual(rc, 0)
            body = html_path.read_text(encoding="utf-8")
            m = re.search(r'<model-viewer\s+src="([^"]+)"', body)
            self.assertIsNotNone(m, "model-viewer src attribute missing")
            src_url = m.group(1)
            self.assertTrue(src_url.startswith("../examples/"), f"Expected relative ../examples/... got {src_url}")
            self.assertNotIn(" ", src_url)
            self.assertNotIn("#", src_url)

            # Serve common parent over HTTP and verify resolving HTML + src_url returns HTTP 200
            class QuietHandler(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *a, **kw):
                    super().__init__(*a, directory=str(root), **kw)

                def log_message(self, format, *args):
                    pass

            with socketserver.TCPServer(("127.0.0.1", 0), QuietHandler) as httpd:
                port = httpd.server_address[1]
                t = threading.Thread(target=httpd.serve_forever, daemon=True)
                t.start()
                try:
                    # Resolve relative URL against /out/demo_report.html
                    from urllib.parse import urljoin
                    base_url = f"http://127.0.0.1:{port}/out/demo_report.html"
                    resolved_glb_url = urljoin(base_url, src_url)
                    r_html = requests.get(base_url, timeout=5)
                    r_glb = requests.get(resolved_glb_url, timeout=5)
                    self.assertEqual(r_html.status_code, 200)
                    self.assertEqual(r_glb.status_code, 200)
                    self.assertTrue(r_glb.content.startswith(b"glTF"))
                finally:
                    httpd.shutdown()

            # Check encode_relative_url directly on Windows separators & special chars
            self.assertEqual(encode_relative_url(r"..\dir with space\日本語#2.glb"), "../dir%20with%20space/%E6%97%A5%E6%9C%AC%E8%AA%9E%232.glb")


if __name__ == "__main__":
    unittest.main()
