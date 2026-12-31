"""Verify v0.5.0 empirical 7-asset benchmark dataset & Condition A-E ablation consistency."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from multiview_qa.qa.consensus import evaluate_ablation_experiment

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_JSON = REPO_ROOT / "benchmarks" / "empirical_ablation_v05.json"


class TestEmpiricalBenchmarkV05(unittest.TestCase):
    def test_dataset_schema_and_ablation_parity(self) -> None:
        self.assertTrue(BENCH_JSON.is_file(), f"Missing {BENCH_JSON}")
        data = json.loads(BENCH_JSON.read_text(encoding="utf-8"))

        self.assertEqual(data["version"], "0.5.0")
        self.assertEqual(data["total_assets"], 7)
        self.assertEqual(data["total_categories"], 7)
        self.assertEqual(len(data["assets"]), 7)
        self.assertEqual(data["ablation_snapshots_count"], 14)

        recomputed = evaluate_ablation_experiment(data["ablation_records"])
        self.assertEqual(recomputed, data["ablation_summary"])

        conds = recomputed["conditions"]
        self.assertEqual(conds["A_no_qa"]["defect_detection_rate"], 0.0)
        self.assertGreater(
            conds["C_3agent_blind"]["defect_detection_rate"],
            conds["B_1agent_blind"]["defect_detection_rate"],
        )
        self.assertEqual(conds["E_full_quant_3p1_p5"]["defect_detection_rate"], 1.0)
        self.assertEqual(conds["E_full_quant_3p1_p5"]["false_pass_rate"], 0.0)
        self.assertEqual(conds["E_full_quant_3p1_p5"]["f1_score"], 1.0)

    def test_v05_showcase_images_exist(self) -> None:
        expected = [
            "showcase/wooden_armchair/multiview_sheet.jpg",
            "showcase/wooden_armchair/tripo_qa_sheet.jpg",
            "showcase/wooden_armchair/material_comparison.jpg",
            "showcase/wooden_armchair/pbr_reconstructed.jpg",
            "showcase/battle_axe/multiview_sheet.jpg",
            "showcase/battle_axe/tripo_qa_sheet.jpg",
            "showcase/battle_axe/material_comparison.jpg",
            "showcase/battle_axe/pbr_reconstructed.jpg",
            "showcase/shiba_inu/multiview_sheet.jpg",
            "showcase/shiba_inu/tripo_qa_sheet.jpg",
            "showcase/shiba_inu/material_comparison.jpg",
            "showcase/shiba_inu/pbr_reconstructed.jpg",
            "showcase/shiba_inu/pose_compare_sheet.jpg",
        ]
        for rel in expected:
            p = REPO_ROOT / rel
            self.assertTrue(p.is_file(), f"Missing showcase asset: {rel}")
            self.assertGreater(p.stat().st_size, 5_000, f"Showcase asset too small: {rel}")


if __name__ == "__main__":
    unittest.main()
