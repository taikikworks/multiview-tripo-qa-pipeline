"""Tests for 3D mesh QA inspector and pre-generation risk classifier."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from multiview_qa.config import list_presets
from multiview_qa.qa.mesh import inspect_mesh
from multiview_qa.risk import assess_risk


def _write_clean_cube_obj(path: Path) -> Path:
    # Closed unit cube sitting on y=0 (Y-up) with clean non-overlapping UVs
    obj = """
v -0.5 0.0 -0.5
v  0.5 0.0 -0.5
v  0.5 1.0 -0.5
v -0.5 1.0 -0.5
v -0.5 0.0  0.5
v  0.5 0.0  0.5
v  0.5 1.0  0.5
v -0.5 1.0  0.5
vt 0.1 0.1
vt 0.4 0.1
vt 0.4 0.4
vt 0.1 0.4
vt 0.5 0.5
vt 0.9 0.5
vt 0.9 0.9
vt 0.5 0.9
f 1/1 4/4 3/3 2/2
f 5/5 6/6 7/7 8/8
f 1/1 2/2 6/6 5/5
f 3/3 4/4 8/8 7/7
f 1/1 5/5 8/8 4/4
f 2/2 3/3 7/7 6/6
"""
    path.write_text(obj.strip() + "\n", encoding="utf-8")
    return path


def _write_broken_obj(path: Path) -> Path:
    # Contains loose vertex, degenerate zero-area face, and non-manifold open boundary
    obj = """
v 0.0 0.0 0.0
v 1.0 0.0 0.0
v 0.0 1.0 0.0
v 9.0 9.0 9.0
f 1 2 3
f 1 1 2
"""
    path.write_text(obj.strip() + "\n", encoding="utf-8")
    return path


class TestMeshQAAndRisk(unittest.TestCase):
    def test_presets_loaded(self) -> None:
        presets = list_presets()
        self.assertIn("unity", presets)
        self.assertIn("humanoid", presets)
        self.assertIn("quadruped", presets)

    def test_clean_cube_obj_passes_manifold_and_ground(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write_clean_cube_obj(Path(td) / "cube.obj")
            res = inspect_mesh(p, preset="quadruped")
            self.assertEqual(res["metrics"]["triangles"], 12)
            self.assertEqual(res["metrics"]["non_manifold_edges"], 0)
            self.assertEqual(res["metrics"]["loose_vertices"], 0)
            self.assertEqual(res["metrics"]["degenerate_faces"], 0)
            self.assertAlmostEqual(res["metrics"]["ground_min_m"], 0.0, places=5)
            self.assertNotEqual(res["verdict"], "FAIL", res)

    def test_broken_obj_detected_as_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = _write_broken_obj(Path(td) / "broken.obj")
            res = inspect_mesh(p, preset="quadruped")
            self.assertEqual(res["verdict"], "FAIL")
            self.assertEqual(res["metrics"]["loose_vertices"], 1)
            self.assertGreaterEqual(res["metrics"]["degenerate_faces"], 1)
            self.assertGreater(res["metrics"]["non_manifold_edges"], 0)

    def test_sample_glb_passes_if_present(self) -> None:
        sample_glb = REPO_ROOT / "examples" / "sample_asset.glb"
        if sample_glb.is_file():
            res = inspect_mesh(sample_glb, preset="unity")
            self.assertNotEqual(res["verdict"], "FAIL", res)
            self.assertGreater(res["metrics"]["triangles"], 0)

    def test_risk_assessment_profiles(self) -> None:
        r_lap = assess_risk("fictional 14-inch laptop")
        r_cam = assess_risk("classic 35mm SLR camera")
        r_kni = assess_risk("medieval heavy knight")
        self.assertEqual(r_lap["risk_level"], "EXTREME")
        self.assertEqual(r_cam["risk_level"], "HIGH")
        self.assertEqual(r_kni["risk_level"], "LOW_MEDIUM")


if __name__ == "__main__":
    unittest.main()
