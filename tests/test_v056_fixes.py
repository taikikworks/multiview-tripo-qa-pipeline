"""Formal regression tests for v0.5.6 fixes (Items 01, 02, 03, 04)."""

from __future__ import annotations

import copy
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from multiview_qa.part_split import load_part_split_manifest, plan_part_split
from multiview_qa.qa.assembly import (
    build_mesh_bvh,
    commit_staged_outputs,
    mesh_surface_distance,
    resolve_part_generator,
    validate_manifest_numeric_fields,
    validate_mesh_has_positive_area,
)


def _find_blender() -> str | None:
    return (
        os.environ.get("BLENDER_BIN")
        or shutil.which("blender")
        or (r"D:\Blender\blender.exe" if Path(r"D:\Blender\blender.exe").is_file() else None)
    )


def _strict_loads(text: str) -> dict:
    def _reject(tok: str) -> None:
        raise ValueError(f"Non-standard JSON constant: {tok}")

    obj = json.loads(text, parse_constant=_reject)
    json.dumps(obj, allow_nan=False)
    return obj


def _build_shared_mesh_glb(*, with_rotated_parent: bool = False) -> bytes:
    """Build a minimal valid glTF 2.0 binary (.glb) with two nodes referencing the same 10mm cube mesh.

    When `with_rotated_parent=False`: two child nodes at X=-0.05 and X=+0.05 (total X span = 110 mm).
    When `with_rotated_parent=True`: a parent node rotated 90 deg around Z and translated (0.2, 0.3, 0.0)
    parents those two shared-mesh nodes, turning the 110 mm X-span into a 110 mm Y-span!
    """
    h = 0.005  # 10 mm cube
    positions = [
        (-h, -h, -h), (h, -h, -h), (h, h, -h), (-h, h, -h),
        (-h, -h, h), (h, -h, h), (h, h, h), (-h, h, h),
    ]
    indices = [
        0, 2, 1, 0, 3, 2,
        4, 5, 6, 4, 6, 7,
        0, 1, 5, 0, 5, 4,
        2, 3, 7, 2, 7, 6,
        1, 2, 6, 1, 6, 5,
        3, 0, 4, 3, 4, 7,
    ]
    pos_bytes = b"".join(struct.pack("<3f", *p) for p in positions)
    idx_bytes = struct.pack(f"<{len(indices)}H", *indices)
    while len(idx_bytes) % 4:
        idx_bytes += b"\x00"
    bin_blob = pos_bytes + idx_bytes

    if with_rotated_parent:
        # glTF is Y-up; rotating 90 deg around Y maps local +X -> -Z (which becomes +Y in Blender Z-up!)
        # Wait: let's rotate 90 deg around glTF Y-axis: quat = [0, sin(45), 0, cos(45)]
        # In Blender Z-up (glTF (x,y,z) -> Blender (x,-z,y)):
        # glTF node at (+0.05, 0, 0) rotated 90 deg around glTF Y goes to (0, 0, -0.05) -> Blender (0, +0.05, 0)!
        # So the 110 mm span moves from X to Y (X=10 mm, Y=110 mm, Z=10 mm)!
        s45 = math.sqrt(0.5)
        nodes = [
            {"name": "ParentRig", "translation": [0.2, 0.0, 0.3], "rotation": [0.0, s45, 0.0, s45], "children": [1, 2]},
            {"name": "LeftBox", "mesh": 0, "translation": [-0.05, 0.0, 0.0]},
            {"name": "RightBox", "mesh": 0, "translation": [0.05, 0.0, 0.0]},
        ]
        scene_nodes = [0]
    else:
        nodes = [
            {"name": "LeftBox", "mesh": 0, "translation": [-0.05, 0.0, 0.0]},
            {"name": "RightBox", "mesh": 0, "translation": [0.05, 0.0, 0.0]},
        ]
        scene_nodes = [0, 1]

    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": scene_nodes}],
        "nodes": nodes,
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(indices) * 2, "target": 34963},
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(positions),
                "type": "VEC3",
                "min": [-h, -h, -h],
                "max": [h, h, h],
            },
            {
                "bufferView": 1,
                "componentType": 5123,
                "count": len(indices),
                "type": "SCALAR",
            },
        ],
    }
    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    c_json = struct.pack("<I4s", len(json_bytes), b"JSON") + json_bytes
    c_bin = struct.pack("<I4s", len(bin_blob), b"BIN\x00") + bin_blob
    return header + c_json + c_bin


class TestItem01SharedMeshAndParentHierarchy(unittest.TestCase):
    def test_shared_mesh_and_rotated_parent_hierarchy_in_blender(self) -> None:
        blender_exe = _find_blender()
        if not blender_exe:
            self.skipTest("Blender executable not installed in this environment")

        argv = plan_part_split("fictional 14-inch laptop")["assembly_argv"]
        script = Path(argv[argv.index("-P") + 1]).resolve()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()

            # Case A: flat 2-node shared mesh -> X span = 110 mm, Y = 10 mm, Z = 10 mm
            flat_glb = root / "shared_flat.glb"
            flat_glb.write_bytes(_build_shared_mesh_glb(with_rotated_parent=False))
            m_flat = root / "m_flat.json"
            m_flat.write_text(
                json.dumps({"name": "SharedFlat", "parts": [{"id": "pair", "mesh": flat_glb.name}]}),
                encoding="utf-8",
            )
            out_flat = root / "out_flat"
            proc_flat = subprocess.run(
                [
                    blender_exe, "-b", "--factory-startup", "--python-exit-code", "1",
                    "-P", str(script), "--", "--manifest", str(m_flat), "--out-dir", str(out_flat),
                    "--qa-res", "96", "--qa-samples", "1",
                ],
                capture_output=True, encoding="utf-8", errors="replace", timeout=120,
            )
            self.assertEqual(proc_flat.returncode, 0, proc_flat.stdout[-800:])
            rep_flat = _strict_loads((out_flat / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_flat["verdict"], "PASS")
            self.assertAlmostEqual(rep_flat["dimensions_m"][0] * 1000.0, 110.0, delta=0.001)
            self.assertAlmostEqual(rep_flat["dimensions_m"][1] * 1000.0, 10.0, delta=0.001)

            # Case B: rotated + translated parent node over two shared-mesh children -> Y span = 110 mm, X = 10 mm
            hier_glb = root / "shared_parent.glb"
            hier_glb.write_bytes(_build_shared_mesh_glb(with_rotated_parent=True))
            m_hier = root / "m_hier.json"
            m_hier.write_text(
                json.dumps({
                    "name": "SharedParent",
                    "parts": [{"id": "pair", "mesh": hier_glb.name, "location_m": [0.05, 0.0, 0.0]}],
                }),
                encoding="utf-8",
            )
            out_hier = root / "out_hier"
            proc_hier = subprocess.run(
                [
                    blender_exe, "-b", "--factory-startup", "--python-exit-code", "1",
                    "-P", str(script), "--", "--manifest", str(m_hier), "--out-dir", str(out_hier),
                    "--qa-res", "96", "--qa-samples", "1",
                ],
                capture_output=True, encoding="utf-8", errors="replace", timeout=120,
            )
            self.assertEqual(proc_hier.returncode, 0, proc_hier.stdout[-800:])
            rep_hier = _strict_loads((out_hier / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_hier["verdict"], "PASS")
            # Parent 90-deg rotation moved the 110 mm span from X to Y cleanly without double-transform
            self.assertAlmostEqual(rep_hier["dimensions_m"][0] * 1000.0, 10.0, delta=0.001)
            self.assertAlmostEqual(rep_hier["dimensions_m"][1] * 1000.0, 110.0, delta=0.001)
            self.assertAlmostEqual(rep_hier["dimensions_m"][2] * 1000.0, 10.0, delta=0.001)


class TestItem02StagedOutputProtectionAndRollback(unittest.TestCase):
    def test_commit_staged_outputs_missing_empty_and_mid_replace_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            stage = root / "stage"
            final = root / "final"
            stage.mkdir()
            final.mkdir()

            # Pre-existing accepted outputs
            f_glb = final / "A.glb"
            f_fbx = final / "A.fbx"
            f_png = final / "A.png"
            f_glb.write_bytes(b"GOOD_GLB_V1")
            f_fbx.write_bytes(b"GOOD_FBX_V1")
            f_png.write_bytes(b"GOOD_PNG_V1")

            # 1. Missing or 0-byte staged FBX (simulates FBX export failure) -> raises & leaves all 3 intact
            s_glb = stage / "A.glb"
            s_fbx = stage / "A.fbx"
            s_png = stage / "A.png"
            s_glb.write_bytes(b"NEW_GLB_V2")
            s_fbx.write_bytes(b"")  # 0-byte failed export
            s_png.write_bytes(b"NEW_PNG_V2")

            with self.assertRaisesRegex(RuntimeError, "empty"):
                commit_staged_outputs(
                    {"glb": (s_glb, f_glb), "fbx": (s_fbx, f_fbx), "preview_sheet": (s_png, f_png)},
                    backup_dir=root / "bkp1",
                )
            self.assertEqual(f_glb.read_bytes(), b"GOOD_GLB_V1")
            self.assertEqual(f_fbx.read_bytes(), b"GOOD_FBX_V1")
            self.assertEqual(f_png.read_bytes(), b"GOOD_PNG_V1")

            # 2. Failure during os.replace() on 2nd file -> rolls back 1st file to EXACT previous bytes!
            s_fbx.write_bytes(b"NEW_FBX_V2")
            real_replace = os.replace
            calls = 0

            def fail_on_second(src, dst):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("simulated mid-commit disk error")
                return real_replace(src, dst)

            with mock.patch("os.replace", side_effect=fail_on_second):
                with self.assertRaisesRegex(OSError, "simulated mid-commit disk error"):
                    commit_staged_outputs(
                        {"glb": (s_glb, f_glb), "fbx": (s_fbx, f_fbx), "preview_sheet": (s_png, f_png)},
                        backup_dir=root / "bkp2",
                    )
            self.assertEqual(f_glb.read_bytes(), b"GOOD_GLB_V1")
            self.assertEqual(f_fbx.read_bytes(), b"GOOD_FBX_V1")
            self.assertEqual(f_png.read_bytes(), b"GOOD_PNG_V1")
            self.assertFalse((root / "bkp2").exists())

            # 3. Failure on fresh destination (no prior files) -> cleans up partial newly created 1st file
            fresh = root / "fresh"
            fresh.mkdir()
            s_glb.write_bytes(b"FRESH_GLB")
            s_fbx.write_bytes(b"FRESH_FBX")
            s_png.write_bytes(b"FRESH_PNG")
            calls = 0
            with mock.patch("os.replace", side_effect=fail_on_second):
                with self.assertRaises(OSError):
                    commit_staged_outputs(
                        {
                            "glb": (s_glb, fresh / "N.glb"),
                            "fbx": (s_fbx, fresh / "N.fbx"),
                            "preview_sheet": (s_png, fresh / "N.png"),
                        },
                        backup_dir=root / "bkp3",
                    )
            self.assertEqual(list(fresh.iterdir()), [])

            # 4. Normal success updates all 3 files cleanly
            s_glb.write_bytes(b"FINAL_GLB_V2")
            s_fbx.write_bytes(b"FINAL_FBX_V2")
            s_png.write_bytes(b"FINAL_PNG_V2")
            committed = commit_staged_outputs(
                {"glb": (s_glb, f_glb), "fbx": (s_fbx, f_fbx), "preview_sheet": (s_png, f_png)},
                backup_dir=root / "bkp4",
            )
            self.assertEqual(set(committed.keys()), {"glb", "fbx", "preview_sheet"})
            self.assertEqual(f_glb.read_bytes(), b"FINAL_GLB_V2")
            self.assertEqual(f_fbx.read_bytes(), b"FINAL_FBX_V2")
            self.assertEqual(f_png.read_bytes(), b"FINAL_PNG_V2")
            self.assertFalse((root / "bkp4").exists())


class TestItem03ZeroSizeAndDegenerateMeshes(unittest.TestCase):
    def _load_single(self, spec: dict, qa: dict | None = None) -> dict:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "part.json"
            p.write_text(json.dumps({"parts": [dict(id="probe_id", **spec)], "qa": qa or {}}), encoding="utf-8")
            return load_part_split_manifest(p)

    def test_zero_size_rejected_and_small_positive_allowed(self) -> None:
        # All-zero collapsed touchpad
        with self.assertRaisesRegex(ValueError, r"probe_id.*size_m"):
            self._load_single({"generator": "procedural_box", "size_m": [0, 0, 0], "bevel_m": 0})

        # Single-axis zero across default box, procedural_box, procedural_cylinder
        for gen in (None, "procedural_box", "procedural_cylinder"):
            for axis in range(3):
                sz = [0.2, 0.1, 0.01]
                sz[axis] = 0
                spec = {"size_m": sz}
                if gen is not None:
                    spec["generator"] = gen
                with self.subTest(spec=spec):
                    with self.assertRaisesRegex(ValueError, r"probe_id.*size_m"):
                        self._load_single(spec)

        # Tiny positive dimensions, zero bevel, zero QA limits, negative rotation remain allowed
        ok = self._load_single(
            {"size_m": [0.0001, 0.0002, 0.00005], "bevel_m": 0, "rotation_deg": [-16, 0, 0]},
            {"max_parent_gap_m": 0, "max_part_overlap_ratio": 0, "size_tolerance_m": 0,
             "ground_tolerance_m": 0, "max_z_min_abs_m": 0},
        )
        self.assertEqual(ok["parts"][0]["id"], "probe_id")

    def test_validate_mesh_has_positive_area_and_collinear_distance_preserved(self) -> None:
        # Collinear 3-vertex triangle (line.obj) -> rejected as degenerate_mesh
        line_verts = [(0.0, 0.0, 0.0), (0.02, 0.0, 0.0), (0.03, 0.0, 0.0)]
        ok_line, err_line = validate_mesh_has_positive_area(line_verts, [(0, 1, 2)], "linepart")
        self.assertFalse(ok_line)
        self.assertIn("degenerate_mesh", err_line or "")
        self.assertIn("linepart", err_line or "")

        # Zero-thickness valid planar triangle (flat.obj) -> accepted
        flat_verts = [(0.0, 0.0, 0.0), (0.02, 0.0, 0.0), (0.0, 0.03, 0.0)]
        ok_flat, err_flat = validate_mesh_has_positive_area(flat_verts, [(0, 1, 2)], "panel")
        self.assertTrue(ok_flat)
        self.assertIsNone(err_flat)

        # Empty mesh -> rejected
        ok_empty, err_empty = validate_mesh_has_positive_area([], [], "ghost")
        self.assertFalse(ok_empty)
        self.assertIn("empty_mesh", err_empty or "")

        # Generic BVH / distance measurement still works for collinear triangles
        a = build_mesh_bvh([(0.0, 0.0, 0.0), (0.5, 0.0, 0.0), (1.0, 0.0, 0.0)], [(0, 1, 2)])
        b = build_mesh_bvh([(0.0, 0.0, 0.01), (1.0, 0.0, 0.01), (0.0, 1.0, 0.01)], [(0, 1, 2)])
        self.assertAlmostEqual(mesh_surface_distance(a, b), 0.01, delta=1e-9)


class TestItem04StrictGeneratorResolution(unittest.TestCase):
    def test_valid_and_invalid_generators(self) -> None:
        self.assertEqual(resolve_part_generator({"id": "b"}), "procedural_box")
        self.assertEqual(resolve_part_generator({"id": "b", "generator": "procedural_box"}), "procedural_box")
        self.assertEqual(resolve_part_generator({"id": "c", "generator": "procedural_cylinder"}), "procedural_cylinder")

        # Typo raises with part ID, field name, and offending value
        with self.assertRaises(ValueError) as ctx:
            resolve_part_generator({"id": "hinge", "generator": "procedural_cylindr"})
        msg = str(ctx.exception)
        self.assertIn("hinge", msg)
        self.assertIn("generator", msg)
        self.assertIn("procedural_cylindr", msg)

        # Bad types & empty/whitespace rejected via manifest numeric/config validation too
        for bad in (None, "", "   ", False, True, 12, [], {}):
            with self.subTest(bad=bad):
                chk = validate_manifest_numeric_fields({"parts": [{"id": "probe_id", "generator": bad}]})
                self.assertFalse(chk["ok"])
                joined = " ".join(chk["errors"])
                self.assertIn("probe_id", joined)
                self.assertIn("generator", joined)

        # Stock presets remain valid
        self.assertEqual(len(load_part_split_manifest("laptop_assembly")["parts"]), 5)
        self.assertEqual(len(load_part_split_manifest("weapon_assembly")["parts"]), 4)


if __name__ == "__main__":
    unittest.main()
