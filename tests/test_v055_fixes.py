"""Formal regression tests for v0.5.5 fixes (Items 01, 02, 03, 04)."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from multiview_qa.part_split import load_part_split_manifest, plan_part_split
from multiview_qa.qa.assembly import (
    build_mesh_bvh,
    evaluate_assembly_geometry,
    evaluate_part_contact,
    mesh_surface_distance,
    validate_manifest_meshes,
    validate_manifest_numeric_fields,
    validate_manifest_parts,
    validate_qa_config,
)


def _strict_json_roundtrip(obj: object) -> object:
    raw = json.dumps(obj, allow_nan=False)

    def _reject_constant(token: str) -> None:
        raise ValueError(f"Non-standard JSON constant not allowed: {token}")

    return json.loads(raw, parse_constant=_reject_constant)


def _make_box_mesh(
    size_xyz: tuple[float, float, float], center_xyz: tuple[float, float, float]
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]], tuple[tuple[float, float, float], tuple[float, float, float]]]:
    hx, hy, hz = size_xyz[0] * 0.5, size_xyz[1] * 0.5, size_xyz[2] * 0.5
    cx, cy, cz = center_xyz
    verts = [
        (cx - hx, cy - hy, cz - hz),
        (cx + hx, cy - hy, cz - hz),
        (cx + hx, cy + hy, cz - hz),
        (cx - hx, cy + hy, cz - hz),
        (cx - hx, cy - hy, cz + hz),
        (cx + hx, cy - hy, cz + hz),
        (cx + hx, cy + hy, cz + hz),
        (cx - hx, cy + hy, cz + hz),
    ]
    tris = [
        (0, 2, 1), (0, 3, 2),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (2, 3, 7), (2, 7, 6),
        (1, 2, 6), (1, 6, 5),
        (3, 0, 4), (3, 4, 7),
    ]
    aabb = (
        (cx - hx, cy - hy, cz - hz),
        (cx + hx, cy + hy, cz + hz),
    )
    return verts, tris, aabb


class TestItem01ParentCycleDetection(unittest.TestCase):
    def _load_temp(self, doc: dict) -> dict:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "manifest.json"
            p.write_text(json.dumps(doc, allow_nan=False), encoding="utf-8")
            return load_part_split_manifest(p)

    def test_two_node_and_disconnected_three_node_cycles_rejected_with_path(self) -> None:
        # 2-node cycle
        doc2 = {"parts": [{"id": "display_lid", "parent": "hinge"}, {"id": "hinge", "parent": "display_lid"}]}
        res2 = validate_manifest_parts(doc2)
        self.assertFalse(res2["ok"])
        msg2 = " ".join(res2["errors"])
        self.assertIn("parent_cycle", msg2)
        self.assertIn("display_lid", msg2)
        self.assertIn("hinge", msg2)
        with self.assertRaises(ValueError) as ctx2:
            self._load_temp(doc2)
        self.assertIn("display_lid", str(ctx2.exception))
        self.assertIn("hinge", str(ctx2.exception))

        # 3-node cycle disconnected from a valid rooted tree
        doc3 = {
            "parts": [
                {"id": "root"},
                {"id": "leaf", "parent": "root"},
                {"id": "arm", "parent": "pivot"},
                {"id": "pivot", "parent": "gear"},
                {"id": "gear", "parent": "arm"},
            ]
        }
        res3 = validate_manifest_parts(doc3)
        self.assertFalse(res3["ok"])
        msg3 = " ".join(res3["errors"])
        for nid in ("arm", "pivot", "gear"):
            self.assertIn(nid, msg3)
        with self.assertRaises(ValueError) as ctx3:
            self._load_temp(doc3)
        for nid in ("arm", "pivot", "gear"):
            self.assertIn(nid, str(ctx3.exception))

    def test_valid_dag_multiple_roots_siblings_and_forward_refs_allowed(self) -> None:
        doc = {
            "parts": [
                {"id": "leaf_a", "parent": "shared"},
                {"id": "leaf_b", "parent": "shared"},
                {"id": "shared", "parent": "root_1"},
                {"id": "root_1"},
                {"id": "root_2", "parent": None},
            ]
        }
        res = validate_manifest_parts(doc)
        self.assertTrue(res["ok"])
        self.assertEqual(res["expected_contact_count"], 3)
        self.assertEqual(len(self._load_temp(doc)["parts"]), 5)

        # Stock manifests preserve counts
        self.assertEqual(validate_manifest_parts(load_part_split_manifest("laptop_assembly"))["expected_contact_count"], 4)
        self.assertEqual(validate_manifest_parts(load_part_split_manifest("weapon_assembly"))["expected_contact_count"], 3)


class TestItem02ExternalMeshValidation(unittest.TestCase):
    def test_missing_directory_unsupported_empty_and_valid_relative_mesh(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            sub = root / "部品 テスト #1"
            sub.mkdir()
            obj_p = sub / "panel.obj"
            obj_p.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="ascii")
            upper_p = sub / "UPPER.OBJ"
            upper_p.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="ascii")
            unsup_p = sub / "panel.unsupported"
            unsup_p.write_text("bad", encoding="ascii")
            dir_p = sub / "folder.glb"
            dir_p.mkdir()

            # Valid relative path resolved against manifest_dir regardless of process CWD
            old_cwd = Path.cwd()
            try:
                os.chdir(root)
                ok_res = validate_manifest_meshes(
                    {"parts": [{"id": "panel", "mesh": "panel.obj"}, {"id": "u", "mesh": "UPPER.OBJ"}]},
                    sub,
                )
                self.assertTrue(ok_res["ok"], ok_res["errors"])
                self.assertEqual(ok_res["resolved_meshes"]["panel"], obj_p.resolve())
                self.assertEqual(ok_res["resolved_meshes"]["u"], upper_p.resolve())
            finally:
                os.chdir(old_cwd)

            # Missing file (with and without generator)
            for gen_extra in ({}, {"generator": "procedural_box"}):
                miss = validate_manifest_meshes(
                    {"parts": [{"id": "display_lid", "mesh": "lost.glb", **gen_extra}]},
                    sub,
                )
                self.assertFalse(miss["ok"])
                self.assertIn("display_lid", " ".join(miss["errors"]))
                self.assertIn("lost.glb", " ".join(miss["errors"]))

            # Directory, unsupported format, null/empty/non-string mesh
            for bad_mesh, expected_token in (
                ("folder.glb", "folder.glb"),
                ("panel.unsupported", "panel.unsupported"),
                (None, "invalid_mesh"),
                ("", "invalid_mesh"),
                ("   ", "invalid_mesh"),
                (123, "invalid_mesh"),
            ):
                res = validate_manifest_meshes({"parts": [{"id": "display_lid", "mesh": bad_mesh}]}, sub)
                self.assertFalse(res["ok"], f"Expected failure for mesh={bad_mesh!r}")
                joined = " ".join(res["errors"])
                self.assertIn("display_lid", joined)
                self.assertIn(expected_token, joined)

            # Parts without 'mesh' key remain procedural and pass mesh validation
            proc_only = validate_manifest_meshes({"parts": [{"id": "box", "generator": "procedural_box"}]}, sub)
            self.assertTrue(proc_only["ok"])
            self.assertEqual(proc_only["resolved_meshes"], {})

    def test_corrupt_external_mesh_import_failure_preserves_existing_artifacts(self) -> None:
        blender_exe = (
            os.environ.get("BLENDER_BIN")
            or shutil.which("blender")
            or (r"D:\Blender\blender.exe" if Path(r"D:\Blender\blender.exe").is_file() else None)
        )
        if not blender_exe:
            self.skipTest("Blender executable not installed in this environment")

        argv = plan_part_split("fictional 14-inch laptop")["assembly_argv"]
        script = Path(argv[argv.index("-P") + 1]).resolve()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            corrupt_glb = root / "corrupt_panel.glb"
            corrupt_glb.write_bytes(b"NOT_A_VALID_GLTF_BINARY")
            manifest = root / "corrupt.json"
            manifest.write_text(
                json.dumps({"name": "CorruptTest", "parts": [{"id": "panel", "mesh": "corrupt_panel.glb"}]}),
                encoding="utf-8",
            )
            out_dir = root / "out"
            prev_glb = out_dir / "Models" / "CorruptTest_Assembled.glb"
            new_fbx = out_dir / "Models" / "CorruptTest_Assembled.fbx"
            prev_glb.parent.mkdir(parents=True)
            prev_glb.write_bytes(b"existing-model-must-stay-intact")

            proc = subprocess.run(
                [
                    blender_exe, "-b", "--factory-startup", "--python-exit-code", "1",
                    "-P", str(script), "--", "--manifest", str(manifest), "--out-dir", str(out_dir),
                    "--qa-res", "96", "--qa-samples", "1",
                ],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("@@ASSEMBLY@@", proc.stdout)
            report_p = out_dir / "Preview" / "assembly_qa_report.json"
            self.assertTrue(report_p.is_file())
            rep = _strict_json_roundtrip(json.loads(report_p.read_text(encoding="utf-8")))
            assert isinstance(rep, dict)
            self.assertEqual(rep["verdict"], "FAIL")
            self.assertEqual(rep["part_count"], 0)
            self.assertEqual(rep["contacts"], [])
            self.assertEqual(rep["outputs"], {"glb": None, "fbx": None, "preview_sheet": None})
            joined = " ".join(rep["failures"])
            self.assertIn("panel", joined)
            self.assertIn("corrupt_panel.glb", joined)
            self.assertIn("mesh_import_failed", joined)
            # Existing artifact untouched byte-for-byte; no new FBX created
            self.assertEqual(prev_glb.read_bytes(), b"existing-model-must-stay-intact")
            self.assertFalse(new_fbx.exists())


class TestItem03StrictQANumericValidation(unittest.TestCase):
    def _load_temp(self, doc: dict) -> dict:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "manifest.json"
            p.write_text(json.dumps(doc, allow_nan=False), encoding="utf-8")
            return load_part_split_manifest(p)

    def test_valid_zero_ratio_one_and_negative_rotation_pass(self) -> None:
        doc = load_part_split_manifest("laptop_assembly")
        doc["qa"].update(
            max_parent_gap_m=0,
            ground_tolerance_m=0,
            size_tolerance_m=0,
            max_z_min_abs_m=0,
            max_part_overlap_ratio=1,
        )
        loaded = self._load_temp(doc)
        self.assertEqual(loaded["qa"]["max_parent_gap_m"], 0)
        self.assertEqual(loaded["qa"]["max_part_overlap_ratio"], 1)

    def test_rejects_nan_inf_bool_negative_null_and_out_of_range_thresholds(self) -> None:
        cases = [
            ("max_parent_gap_m", "NaN"),
            ("max_parent_gap_m", "inf"),
            ("max_parent_gap_m", "-inf"),
            ("max_parent_gap_m", -0.001),
            ("max_parent_gap_m", True),
            ("max_parent_gap_m", False),
            ("max_parent_gap_m", None),
            ("max_z_min_abs_m", -1),
            ("size_tolerance_m", "-inf"),
            ("ground_tolerance_m", True),
            ("max_part_overlap_ratio", -0.1),
            ("max_part_overlap_ratio", 1.1),
            ("expected_world_size_m", [0.22, 0.01, "NaN"]),
            ("expected_world_size_m", [0.22, -0.01, 0.01]),
            ("expected_world_size_m", [0.22, True, 0.01]),
        ]
        for key, bad_val in cases:
            doc = load_part_split_manifest("laptop_assembly")
            doc["qa"][key] = bad_val
            with self.assertRaisesRegex(ValueError, key, msg=f"Should reject qa.{key}={bad_val!r}"):
                self._load_temp(doc)

        # Non-finite location_m / rotation_deg rejected
        for field in ("location_m", "rotation_deg"):
            doc = load_part_split_manifest("laptop_assembly")
            doc["parts"][0][field] = [0.0, "NaN", 0.0]
            chk = validate_manifest_numeric_fields(doc)
            self.assertFalse(chk["ok"])
            self.assertIn(field, " ".join(chk["errors"]))

    def test_direct_calls_validate_inputs_and_produce_strict_json(self) -> None:
        tri = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
        a = build_mesh_bvh(tri, [(0, 1, 2)])
        b = build_mesh_bvh([(x, y, 0.1) for x, y, _ in tri], [(0, 1, 2)])

        for bad in (float("nan"), float("inf"), float("-inf"), -1, True, False, None, "NaN"):
            with self.assertRaisesRegex(ValueError, "max_parent_gap_m"):
                evaluate_part_contact(
                    part_id="panel",
                    parent_id="base",
                    child_bvh=b,
                    parent_bvh=a,
                    child_aabb=((0, 0, 0.1), (1, 1, 0.1)),
                    parent_aabb=((0, 0, 0), (1, 1, 0)),
                    max_parent_gap_m=bad,
                    max_part_overlap_ratio=0.35,
                )
            with self.assertRaisesRegex(ValueError, "gap_eps_m"):
                evaluate_part_contact(
                    part_id="panel",
                    parent_id="base",
                    child_bvh=b,
                    parent_bvh=a,
                    child_aabb=((0, 0, 0.1), (1, 1, 0.1)),
                    parent_aabb=((0, 0, 0), (1, 1, 0)),
                    max_parent_gap_m=0.008,
                    max_part_overlap_ratio=0.35,
                    gap_eps_m=bad,
                )

        with self.assertRaisesRegex(ValueError, "max_part_overlap_ratio"):
            evaluate_part_contact(
                part_id="panel",
                parent_id="base",
                child_bvh=b,
                parent_bvh=a,
                child_aabb=((0, 0, 0.1), (1, 1, 0.1)),
                parent_aabb=((0, 0, 0), (1, 1, 0)),
                max_parent_gap_m=0.008,
                max_part_overlap_ratio=1.5,
            )

        with self.assertRaisesRegex(ValueError, "max_z_min_abs_m"):
            evaluate_assembly_geometry({"p": ((0, 0, 0), (1, 1, 1))}, {"max_z_min_abs_m": float("nan")})

        # Valid call produces strictly compliant RFC 8259 JSON (no NaN/Infinity constants)
        ok_contact = evaluate_part_contact(
            part_id="panel",
            parent_id="base",
            child_bvh=b,
            parent_bvh=a,
            child_aabb=((0, 0, 0.1), (1, 1, 0.1)),
            parent_aabb=((0, 0, 0), (1, 1, 0)),
            max_parent_gap_m=0.008,
            max_part_overlap_ratio=0.35,
        )
        _strict_json_roundtrip(ok_contact)
        _strict_json_roundtrip(evaluate_assembly_geometry({"p": ((0, 0, 0), (1, 1, 1))}, validate_qa_config({})))


class TestItem04ScaleInvariantTinyTriangleDistance(unittest.TestCase):
    def test_subdivision_invariance_symmetric_0mm_and_8mm(self) -> None:
        v = [
            (0.0, 0.0, 0.0),
            (0.0018, 0.0, 0.0),
            (0.0, 0.0018, 0.0),
            (0.0009, 0.0, 0.0),
            (0.0009, 0.0009, 0.0),
            (0.0, 0.0009, 0.0),
        ]
        coarse = build_mesh_bvh(v[:3], [(0, 1, 2)])
        refined = build_mesh_bvh(v, [(0, 3, 5), (3, 1, 4), (5, 4, 2), (3, 4, 5)])

        for z in (0.0, 0.008):
            probe = build_mesh_bvh(
                [(0.0002, 0.0002, z), (0.0003, 0.0002, z), (0.0002, 0.0003, z)],
                [(0, 1, 2)],
            )
            for mesh in (coarse, refined):
                for lhs, rhs in ((mesh, probe), (probe, mesh)):
                    self.assertAlmostEqual(mesh_surface_distance(lhs, rhs), z, delta=1e-9)

    def test_tiny_skew_edges_collinear_and_09mm_boundary_boxes(self) -> None:
        # Skew edges across scales down to 0.01 mm
        for scale in (1.0, 0.001, 0.0004, 1e-5):
            a = [(-scale, 0.0, 0.0), (scale, 0.0, 0.0), (0.0, 0.0, -scale)]
            b = [(0.0, -scale, scale), (0.0, scale, scale), (0.0, 0.0, 2.0 * scale)]
            d = mesh_surface_distance(build_mesh_bvh(a, [(0, 1, 2)]), build_mesh_bvh(b, [(0, 1, 2)]))
            self.assertAlmostEqual(d, scale, delta=1e-9)

        # True collinear degenerate triangle
        col = build_mesh_bvh([(0.0, 0.0, 0.0), (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)], [(0, 1, 2)])
        plane = build_mesh_bvh([(0.0, 0.0, 0.01), (1.0, 0.0, 0.01), (0.0, 1.0, 0.01)], [(0, 1, 2)])
        d_col = mesh_surface_distance(col, plane)
        self.assertTrue(math.isfinite(d_col))
        self.assertAlmostEqual(d_col, 0.01, delta=1e-9)

        # 0.9 mm and 1.8 mm boundary boxes separated by exact 8.0 mm both PASS max_parent_gap_m=0.008
        for scale in (1, 2):
            k = scale * 0.001
            bv, bt, b_bb = _make_box_mesh((0.9 * k, 0.9 * k, 0.9 * k), (0.0, 0.0, 0.45 * k))
            cv, ct, c_bb = _make_box_mesh((0.08 * k, 0.08 * k, 0.2 * k), (0.24 * k, 0.0, 0.008 + k))
            res = evaluate_part_contact(
                part_id="child",
                parent_id="base",
                child_bvh=build_mesh_bvh(cv, ct),
                parent_bvh=build_mesh_bvh(bv, bt),
                child_aabb=c_bb,
                parent_aabb=b_bb,
                max_parent_gap_m=0.008,
                max_part_overlap_ratio=0.35,
            )
            self.assertEqual(res["failures"], [], f"scale={scale} failed: {res}")
            self.assertAlmostEqual(res["contact"]["mesh_gap_m"], 0.008, delta=1e-9)


if __name__ == "__main__":
    unittest.main()
