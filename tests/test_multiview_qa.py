"""Tests for quantitative multi-view image QA (multiview_qa.qa.multiview)."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from multiview_qa.qa.multiview import evaluate_multiview_dir


def _draw_symmetric_views(out_dir: Path, *, right_shift_y: int = 0, border_crop: bool = False, asymmetric_right: bool = False) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = [
        ("01_front.png", (70, 100, 140), 0),
        ("02_left.png", (72, 102, 138), 0),
        ("03_back.png", (68, 98, 142), 0),
        ("04_right.png", (74, 104, 136), right_shift_y),
    ]
    for name, color, dy in specs:
        im = Image.new("RGB", (512, 512), (255, 255, 255))
        dr = ImageDraw.Draw(im)
        top = 0 if (border_crop and name == "01_front.png") else 76 + dy
        bot = 436 + dy
        # Torso + head silhouette with identical height/ground across views
        dr.rectangle([190, top + 60, 322, bot], fill=color)
        dr.ellipse([216, top, 296, top + 80], fill=(color[0] + 10, color[1] + 5, color[2]))
        if name == "02_left.png":
            # Forward protrusion on left side (x < center)
            dr.rectangle([140, top + 140, 195, top + 210], fill=(color[0] + 20, color[1], color[2]))
        elif name == "04_right.png":
            if asymmetric_right:
                # Deliberately miss protrusion & add huge off-center spear
                dr.rectangle([380, top + 80, 470, top + 340], fill=(160, 60, 60))
            else:
                # Exact mirror of 02_left (x > center)
                dr.rectangle([317, top + 140, 372, top + 210], fill=(color[0] + 20, color[1], color[2]))
        im.save(out_dir / name, "PNG")


class TestMultiviewQA(unittest.TestCase):
    def test_clean_symmetric_views_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vdir = Path(td) / "views"
            _draw_symmetric_views(vdir)
            res = evaluate_multiview_dir(vdir, preset="humanoid")
            self.assertEqual(res["verdict"], "PASS", res)
            self.assertAlmostEqual(res["metrics"]["height_drift_pct"], 0.0, places=2)
            self.assertGreater(res["metrics"]["mirror_iou"], 0.95)

    def test_ground_drift_and_cropping_detected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vdir = Path(td) / "views"
            _draw_symmetric_views(vdir, right_shift_y=30, border_crop=True)
            res = evaluate_multiview_dir(vdir, preset="humanoid")
            self.assertEqual(res["verdict"], "FAIL")
            self.assertGreater(res["metrics"]["ground_drift_pct"], 2.0)
            self.assertEqual(res["metrics"]["cropped_views"], 1)

    def test_asymmetric_mirror_iou_can_be_opted_out(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vdir = Path(td) / "views"
            _draw_symmetric_views(vdir, asymmetric_right=True)
            res_sym = evaluate_multiview_dir(vdir, preset="humanoid", bilateral_symmetry=True)
            self.assertEqual(res_sym["verdict"], "FAIL")
            res_asym = evaluate_multiview_dir(vdir, preset="humanoid", bilateral_symmetry=False)
            self.assertNotEqual(res_asym["verdict"], "FAIL", res_asym)

    def test_duplicate_image_submission_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vdir = Path(td) / "views"
            _draw_symmetric_views(vdir)
            shutil.copy2(vdir / "01_front.png", vdir / "03_back.png")
            res = evaluate_multiview_dir(vdir, preset="humanoid")
            self.assertEqual(res["verdict"], "FAIL")
            self.assertEqual(res["metrics"]["duplicate_groups"], 1)


if __name__ == "__main__":
    unittest.main()
