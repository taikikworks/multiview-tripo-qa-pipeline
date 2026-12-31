"""Tests for v0.3.0 modules: compare, texture QA, consensus/ablation, providers, synthetic benchmark."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "benchmarks"))

from multiview_qa.providers import LocalMeshProvider
from multiview_qa.qa.compare import compare_meshes
from multiview_qa.qa.consensus import evaluate_ablation_experiment, evaluate_cross_model_panel, select_specialists
from multiview_qa.qa.texture import inspect_texture_dir
from synthetic_fault_benchmark import run_synthetic_fault_benchmark


class TestV03Modules(unittest.TestCase):
    def test_compare_identical_sample_glb_passes(self) -> None:
        sample = REPO_ROOT / "examples" / "sample_asset.glb"
        res = compare_meshes(sample, sample)
        self.assertEqual(res["verdict"], "PASS", res)
        self.assertAlmostEqual(res["surface_deviation"]["hausdorff_m"], 0.0, places=5)
        self.assertGreaterEqual(res["silhouette_preservation"]["min_iou"], 0.99)

    def test_texture_qa_passes_valid_pbr_and_catches_bad_normal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Valid noisy albedo + valid flat tangent-space normal (128, 128, 255)
            rng = np.random.default_rng(42)
            alb = rng.integers(80, 180, size=(256, 256, 3), dtype=np.uint8)
            nrm = np.zeros((256, 256, 3), dtype=np.uint8)
            nrm[:, :, 0] = 128
            nrm[:, :, 1] = 128
            nrm[:, :, 2] = 255
            Image.fromarray(alb, "RGB").save(d / "T_Demo_Albedo.png")
            Image.fromarray(nrm, "RGB").save(d / "T_Demo_Normal.png")
            ok_res = inspect_texture_dir(d, expected_res=256)
            self.assertEqual(ok_res["verdict"], "PASS", ok_res)

            # Corrupt normal map with negative Z (0, 0, 0)
            bad_nrm = np.zeros((256, 256, 3), dtype=np.uint8)
            Image.fromarray(bad_nrm, "RGB").save(d / "T_Demo_Normal.png")
            bad_res = inspect_texture_dir(d, expected_res=256)
            self.assertEqual(bad_res["verdict"], "FAIL")

    def test_specialist_router_and_cross_model_consensus(self) -> None:
        self.assertIn("rigging-critic", select_specialists("humanoid", rigged=True))
        self.assertNotIn("rigging-critic", select_specialists("hard_surface", rigged=False))

        votes = [
            {"agent": "A", "model": "gemini", "verdict": "PASS"},
            {"agent": "B", "model": "gpt", "verdict": "FAIL", "reason": "Missing strap"},
            {"agent": "C", "model": "claude", "verdict": "PASS"},
        ]
        panel = evaluate_cross_model_panel(votes)
        self.assertTrue(panel["heterogeneous"])
        self.assertFalse(panel["unanimous_pass"])
        self.assertEqual(panel["dissenting_models"], ["gpt"])

        ab = evaluate_ablation_experiment(
            [
                {"asset": "a1", "condition": "E", "ground_truth_defective": True, "gate_rejected": True, "credits": 50},
                {"asset": "a2", "condition": "E", "ground_truth_defective": False, "gate_rejected": False, "credits": 50},
            ]
        )
        self.assertEqual(ab["conditions"]["E"]["defect_detection_rate"], 1.0)
        self.assertEqual(ab["conditions"]["E"]["false_pass_rate"], 0.0)
        self.assertEqual(ab["conditions"]["E"]["f1_score"], 1.0)

    def test_local_provider(self) -> None:
        sample = REPO_ROOT / "examples" / "sample_asset.glb"
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "copied.glb"
            res = LocalMeshProvider().generate(sample, dst)
            self.assertTrue(dst.is_file())
            self.assertEqual(res.credits_used, 0.0)

    def test_synthetic_fault_benchmark_achieves_perfect_f1(self) -> None:
        res = run_synthetic_fault_benchmark()
        self.assertEqual(res["summary"]["defect_detection_rate"], 1.0, res)
        self.assertEqual(res["summary"]["false_pass_rate"], 0.0, res)
        self.assertEqual(res["summary"]["false_reject_rate"], 0.0, res)
        self.assertEqual(res["summary"]["f1_score"], 1.0, res)


if __name__ == "__main__":
    unittest.main()
