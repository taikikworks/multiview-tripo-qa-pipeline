"""Tests for v0.4.0 features: full presets, part-split planner, multi-model critic adapter, provider registry."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from multiview_qa.config import list_presets, load_preset
from multiview_qa.part_split import list_part_split_manifests, plan_part_split
from multiview_qa.providers import get_provider, list_providers
from multiview_qa.qa.consensus import select_specialists
from multiview_qa.qa.multi_model import CriticBackendConfig, run_multi_model_panel


class TestV04Modules(unittest.TestCase):
    def test_all_16_presets_load_cleanly(self) -> None:
        presets = list_presets()
        for expected in (
            "humanoid",
            "quadruped",
            "dinosaur",
            "insect",
            "bird",
            "fish",
            "weapon",
            "furniture",
            "vehicle",
            "hard_surface",
            "architecture",
            "unity",
            "unreal",
            "godot",
            "web",
            "mobile",
        ):
            self.assertIn(expected, presets)
            cfg = load_preset(expected)
            self.assertGreater(cfg["target_tris"], 0)

    def test_specialist_critic_files_exist(self) -> None:
        agents_dir = REPO_ROOT / "agents"
        for cat in ("humanoid", "dinosaur", "hard_surface", "vehicle", "engine_unity"):
            for critic_name in select_specialists(cat, rigged=(cat in ("humanoid", "dinosaur"))):
                self.assertTrue((agents_dir / f"{critic_name}.md").is_file(), f"Missing agent prompt: {critic_name}")

    def test_part_split_planner_for_laptop_and_sword(self) -> None:
        manifests = list_part_split_manifests()
        self.assertIn("laptop_assembly", manifests)
        self.assertIn("weapon_assembly", manifests)

        plan_lap = plan_part_split("fictional 14-inch laptop")
        self.assertTrue(plan_lap["recommend_part_split"])
        self.assertEqual(plan_lap["matched_manifest"], "laptop_assembly")
        self.assertEqual(len(plan_lap["parts"]), 5)

        plan_sw = plan_part_split("medieval longsword")
        self.assertEqual(plan_sw["matched_manifest"], "weapon_assembly")
        self.assertEqual(len(plan_sw["parts"]), 4)

    def test_multi_model_panel_mock_heterogeneous(self) -> None:
        sample_img = REPO_ROOT / "examples" / "sample_views" / "01_front.png"
        backends = [
            CriticBackendConfig("mock", "gemini-2.5-pro", "A", mock_fn=lambda _imgs, _p: {"verdict": "PASS", "reason": "ok"}),
            CriticBackendConfig("mock", "gpt-5", "B", mock_fn=lambda _imgs, _p: {"verdict": "FAIL", "reason": "hinge gap"}),
            CriticBackendConfig("mock", "claude-sonnet", "C", mock_fn=lambda _imgs, _p: {"verdict": "PASS", "reason": "ok"}),
        ]
        res = run_multi_model_panel(backends, [sample_img])
        self.assertEqual(len(res["votes"]), 3)
        self.assertTrue(res["consensus"]["heterogeneous"])
        self.assertFalse(res["consensus"]["unanimous_pass"])
        self.assertEqual(res["consensus"]["dissenting_models"], ["gpt-5"])

    def test_provider_registry_and_meshy_dry_run(self) -> None:
        provs = list_providers()
        self.assertEqual(provs, ["local", "meshy", "tripo3d"])
        meshy = get_provider("meshy")
        with tempfile.TemporaryDirectory() as td:
            out_glb = Path(td) / "meshy_dry.glb"
            res = meshy.generate(REPO_ROOT / "examples" / "sample_views", out_glb, dry_run=True)
            self.assertEqual(res.status, "dry_run_ok")
            self.assertEqual(res.provider, "meshy")


if __name__ == "__main__":
    unittest.main()
