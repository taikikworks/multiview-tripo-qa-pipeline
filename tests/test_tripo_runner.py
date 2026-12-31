"""Tests for scripts/tripo_multiview_runner.py (P0/P1 safety, resume, validation, masking)."""

from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import tripo_multiview_runner as runner


def _make_png(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (512, 512)) -> Path:
    im = Image.new("RGB", size, (255, 255, 255))
    for y in range(100, size[1] - 100):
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


class TestTripoRunner(unittest.TestCase):
    def test_both_naming_conventions_supported(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d1 = Path(td) / "numbered"
            d2 = Path(td) / "plain"
            d1.mkdir()
            d2.mkdir()
            for name, col in [("01_front.png", (40, 80, 120)), ("02_left.png", (50, 80, 120)), ("03_back.png", (60, 80, 120)), ("04_right.png", (70, 80, 120))]:
                _make_png(d1 / name, col)
            for name, col in [("front.png", (40, 80, 120)), ("left.png", (50, 80, 120)), ("back.png", (60, 80, 120)), ("right.png", (70, 80, 120))]:
                _make_png(d2 / name, col)

            v1 = runner.validate_input_views(d1, strict_views=True)
            v2 = runner.validate_input_views(d2, strict_views=True)
            self.assertTrue(v1["ok"], v1)
            self.assertTrue(v2["ok"], v2)
            self.assertEqual(v1["views"]["front"]["name"], "01_front.png")
            self.assertEqual(v2["views"]["front"]["name"], "front.png")

    def test_corrupted_and_small_images_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "01_front.png").write_bytes(b"not a real png")
            _make_png(d / "02_left.png", (100, 100, 100), size=(64, 64))
            val = runner.validate_input_views(d, strict_views=True)
            self.assertFalse(val["ok"])
            self.assertTrue(any("Corrupted" in e for e in val["errors"]))
            self.assertTrue(any("resolution too small" in e for e in val["errors"]))

    def test_dry_run_creates_output_dir_and_respects_budget(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            views = Path(td) / "views"
            views.mkdir()
            _make_png(views / "01_front.png", (90, 90, 90))
            out_glb = Path(td) / "nested" / "dir" / "model.glb"
            summary = Path(td) / "summary.json"
            rc = runner.main(["--dry-run", "--input-dir", str(views), "--out-glb", str(out_glb), "--output-json", str(summary)])
            self.assertEqual(rc, 0)
            self.assertTrue(out_glb.parent.is_dir())
            data = json.loads(summary.read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "dry_run_ok")

            # Exceeding max-credits fails safely with exit code 3
            rc_cap = runner.main(["--dry-run", "--input-dir", str(views), "--out-glb", str(out_glb), "--max-credits", "10"])
            self.assertEqual(rc_cap, 3)

    def test_balance_only_needs_no_paths(self) -> None:
        with mock.patch.dict(os.environ, {"TRIPO_API_KEY": "tsk_dummy_test_key_123456"}):
            with mock.patch.object(runner, "check_balance", return_value={"code": 0, "data": {"balance": 500}}) as cb:
                rc = runner.main(["--balance-only"])
                self.assertEqual(rc, 0)
                cb.assert_called_once()

    def test_double_billing_guard_blocks_duplicate_submit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            views = Path(td) / "views"
            views.mkdir()
            _make_png(views / "01_front.png", (90, 90, 90))
            out_glb = Path(td) / "out.glb"
            state_p = out_glb.with_suffix(".state.json")
            state_p.write_text(json.dumps({"task_id": "task_abc", "status": "submitted"}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"TRIPO_API_KEY": "tsk_dummy_test_key_123456"}):
                rc = runner.main(["--input-dir", str(views), "--out-glb", str(out_glb)])
                self.assertEqual(rc, 4)

    def test_glb_integrity_and_secret_masking(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good = _make_valid_glb(Path(td) / "good.glb")
            bad = Path(td) / "bad.glb"
            bad.write_bytes(b"corrupted data payload")
            self.assertTrue(runner.verify_glb_file(good)[0])
            self.assertFalse(runner.verify_glb_file(bad)[0])

        masked = runner.mask_secrets("Bearer tsk_live_secret1234567890 https://cdn.example.com/a.glb?sig=SECRET&exp=99")
        self.assertNotIn("tsk_live_secret", masked)
        self.assertNotIn("SECRET", masked)
        self.assertIn("<redacted>", masked)


if __name__ == "__main__":
    unittest.main()
