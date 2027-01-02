"""Formal regression and invariant tests for v0.5.9 fixes (Items 01, 02, 03, 04)."""

from __future__ import annotations

import copy
import json
import math
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from multiview_qa.part_split import plan_part_split
from multiview_qa.qa.assembly import (
    OutputCommitLockDeniedError,
    OutputCommitLockError,
    OutputCommitLockTimeoutError,
    _resolve_commit_lock_path,
    build_mesh_bvh,
    commit_staged_outputs,
    compute_local_assembly_frame,
    imported_triangle_has_area,
    mesh_surface_distance,
    output_commit_lock,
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


def _to_f32(pt: tuple[float, float, float]) -> tuple[float, float, float]:
    return struct.unpack("<3f", struct.pack("<3f", *pt))


def _rotate_xyz(pt: tuple[float, float, float], rx: float, ry: float, rz: float) -> tuple[float, float, float]:
    x, y, z = pt
    ax, ay, az = math.radians(rx), math.radians(ry), math.radians(rz)
    cx, sx = math.cos(ax), math.sin(ax)
    y, z = y * cx - z * sx, y * sx + z * cx
    cy, sy = math.cos(ay), math.sin(ay)
    x, z = x * cy + z * sy, -x * sy + z * cy
    cz, sz = math.cos(az), math.sin(az)
    x, y = x * cz - y * sz, x * sz + y * cz
    return (x, y, z)


class TestItem01ImportedFloat32AreaCheck(unittest.TestCase):
    def test_rejects_float32_diagonal_collinear_and_preserves_tiny_valid_triangles(self) -> None:
        # Mathematically collinear diagonal points rounded to float32 (exact diagonal.obj case)
        a = _to_f32((0.005, 0.004, 0.0))
        b = _to_f32((0.006, 0.005, 0.001))
        c = _to_f32((0.007, 0.006, 0.002))
        self.assertFalse(imported_triangle_has_area(a, b, c), f"Should reject float32 collinear: {(a, b, c)}")

        # Valid tiny triangle near origin: base 0.1 mm, height 0.001 mm
        ta = _to_f32((0.0, 0.0, 0.0))
        tb = _to_f32((0.0001, 0.0, 0.0))
        tc = _to_f32((0.0, 0.000001, 0.0))
        self.assertTrue(imported_triangle_has_area(ta, tb, tc), f"Tiny valid triangle rejected: {(ta, tb, tc)}")

        # Valid planar triangles across scales, rotations, and translations (seeded deterministic)
        rng = random.Random(20270102)
        for scale in (1e-4, 1e-2, 1.0, 10.0):
            for trial in range(8):
                rx, ry, rz = rng.uniform(-180, 180), rng.uniform(-180, 180), rng.uniform(-180, 180)
                tx, ty, tz = rng.uniform(-2, 2) * scale, rng.uniform(-2, 2) * scale, rng.uniform(-2, 2) * scale
                base_tri = [(0.0, 0.0, 0.0), (scale, 0.0, 0.0), (0.0, 0.01 * scale, 0.0)]
                pts = tuple(_to_f32(tuple(r + t for r, t in zip(_rotate_xyz(p, rx, ry, rz), (tx, ty, tz)))) for p in base_tri)
                self.assertTrue(
                    imported_triangle_has_area(*pts),
                    f"Valid triangle rejected: scale={scale} trial={trial} rot={(rx, ry, rz)} trans={(tx, ty, tz)} pts={pts}",
                )

        # Generic build_mesh_bvh(ignore_degenerate=False) remains collinear-compatible
        col_bvh = build_mesh_bvh([a, b, c], [(0, 1, 2)], ignore_degenerate=False)
        tgt_bvh = build_mesh_bvh([(0.045, 0.004, 0.0), (0.045, 0.008, 0.0), (0.045, 0.004, 0.003)], [(0, 1, 2)])
        self.assertGreater(mesh_surface_distance(col_bvh, tgt_bvh), 0.03)


class TestItem03LocalAssemblyFramePurePython(unittest.TestCase):
    def test_compute_local_assembly_frame_preserves_inputs_and_handles_edge_cases(self) -> None:
        # Empty input
        self.assertEqual(compute_local_assembly_frame([]), ((0.0, 0.0, 0.0), []))

        # Omitted location_m, negative / Y / Z shifts, and swapped part order without mutating source
        original = [
            {"id": "child", "parent": "base", "location_m": [-35.018, 12.5, 4.2]},
            {"id": "base", "location_m": [-35.0, 12.5, 4.2]},
            {"id": "no_loc"},
        ]
        snapshot = copy.deepcopy(original)
        anchor, shifted = compute_local_assembly_frame(original)
        self.assertEqual(original, snapshot, "Input manifest parts must not be mutated")
        self.assertEqual(anchor, (-35.018, 12.5, 4.2))
        self.assertAlmostEqual(shifted[0]["location_m"][0], 0.0, delta=1e-12)
        self.assertAlmostEqual(shifted[1]["location_m"][0], 0.018, delta=1e-12)
        self.assertAlmostEqual(shifted[1]["location_m"][1], 0.0, delta=1e-12)
        self.assertAlmostEqual(shifted[1]["location_m"][2], 0.0, delta=1e-12)
        self.assertAlmostEqual(shifted[2]["location_m"][0], 35.018, delta=1e-12)


class TestItem04StrictLockNoFallback(unittest.TestCase):
    def test_permission_denied_never_falls_back_or_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            dest = root / "final"
            stage = root / "stage"
            dest.mkdir()
            stage.mkdir()
            mapping = {}
            for ext in ("glb", "fbx", "png", "json"):
                fp = dest / f"m.{ext}"
                sp = stage / f"m.{ext}"
                fp.write_bytes(b"OLD")
                sp.write_bytes(b"NEW")
                mapping[ext] = (sp, fp)

            default_lock = _resolve_commit_lock_path(dest)
            real_open = os.open
            opened_locks: list[Path] = []

            def deny_default(path, flags, *args, **kwargs):
                p = Path(path).resolve()
                if p == default_lock:
                    raise PermissionError("simulated permission denied on default lock")
                if p.suffix == ".lock":
                    opened_locks.append(p)
                return real_open(path, flags, *args, **kwargs)

            with mock.patch("os.open", side_effect=deny_default):
                with self.assertRaises(OutputCommitLockDeniedError) as ctx:
                    commit_staged_outputs(mapping, root / "backup")

            self.assertIsInstance(ctx.exception, OutputCommitLockError)
            self.assertIsInstance(ctx.exception, PermissionError)
            self.assertEqual(opened_locks, [], f"Should never fall back to another lock file: {opened_locks}")
            for ext in ("glb", "fbx", "png", "json"):
                self.assertEqual((dest / f"m.{ext}").read_bytes(), b"OLD")
            self.assertFalse((dest / ".multiview_qa_publish.lock").exists())

            # Explicit shared lock path works when default is denied, and fails when explicit is denied
            explicit_lock = root / "shared.lock"
            with mock.patch("os.open", side_effect=deny_default):
                commit_staged_outputs(mapping, root / "backup_ok", lock_path=explicit_lock)
            for ext in ("glb", "fbx", "png", "json"):
                self.assertEqual((dest / f"m.{ext}").read_bytes(), b"NEW")

            def deny_explicit(path, flags, *args, **kwargs):
                if Path(path).resolve() == explicit_lock:
                    raise PermissionError("simulated explicit lock denied")
                return real_open(path, flags, *args, **kwargs)

            for ext in ("glb", "fbx", "png", "json"):
                (stage / f"m.{ext}").write_bytes(b"V3")
            with mock.patch("os.open", side_effect=deny_explicit):
                with self.assertRaises(OutputCommitLockDeniedError):
                    commit_staged_outputs(mapping, root / "backup_deny", lock_path=explicit_lock)
            for ext in ("glb", "fbx", "png", "json"):
                self.assertEqual((dest / f"m.{ext}").read_bytes(), b"NEW")


class TestV059BlenderEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.blender_exe = _find_blender()
        if not self.blender_exe:
            self.skipTest("Blender executable not installed in this environment")
        argv = plan_part_split("fictional 14-inch laptop")["assembly_argv"]
        self.asm_script = Path(argv[argv.index("-P") + 1]).resolve()

    def _run_asm(self, manifest: Path, out_dir: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                self.blender_exe, "-b", "--factory-startup", "--python-exit-code", "1",
                "-P", str(self.asm_script), "--", "--manifest", str(manifest), "--out-dir", str(out_dir),
                "--qa-res", "96", "--qa-samples", "1",
            ],
            capture_output=True, encoding="utf-8", errors="replace", timeout=120,
        )

    def _run_blender_py(self, script_text: str, *args: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as td:
            sp = Path(td) / "snippet.py"
            sp.write_text(script_text, encoding="utf-8")
            return subprocess.run(
                [self.blender_exe, "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(sp), "--", *args],
                capture_output=True, encoding="utf-8", errors="replace", timeout=120,
            )

    def test_item01_diagonal_collinear_rejected_and_tiny_valid_and_quad_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            plate = "v 0.045 0.004 0\nv 0.045 0.008 0\nv 0.045 0.004 0.003\nf 1 2 3\n"
            diag = "v 0.005 0.004 0\nv 0.006 0.005 0.001\nv 0.007 0.006 0.002\n"
            (root / "diagonal.obj").write_text(plate + diag + "f 4 5 6\n", encoding="ascii")
            (root / "line_only.obj").write_text(diag + "f 1 2 3\n", encoding="ascii")
            (root / "tiny_valid.obj").write_text("v 0 0 0\nv 0.0001 0 0\nv 0 0.000001 0\nf 1 2 3\n", encoding="ascii")
            (root / "quad_valid.obj").write_text(
                "v 0 0 0\nv 0.02 0 0\nv 0.02 0.03 0\nv 0 0.03 0\nf 1 2 3 4\n", encoding="ascii"
            )

            m_diag = root / "diag.json"
            m_diag.write_text(
                json.dumps({
                    "name": "Diag",
                    "qa": {"max_parent_gap_m": 0.008},
                    "parts": [
                        {"id": "base", "size_m": [0.01, 0.01, 0.01], "location_m": [0, 0, 0.005]},
                        {"id": "panel", "parent": "base", "mesh": "diagonal.obj"},
                    ],
                }),
                encoding="utf-8",
            )
            p_diag = self._run_asm(m_diag, root / "out_diag")
            self.assertEqual(p_diag.returncode, 2, p_diag.stdout[-600:])
            r_diag = _strict_loads((root / "out_diag/Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(r_diag["verdict"], "FAIL")
            self.assertEqual(r_diag["total_triangles"], 13)
            self.assertAlmostEqual(r_diag["contacts"][0]["mesh_gap_m"], 0.040, delta=1e-6)
            self.assertTrue(any("degenerate_triangles_excluded" in w and "panel" in w for w in r_diag["warnings"]))

            m_line = root / "line.json"
            m_line.write_text(json.dumps({"name": "Wire", "parts": [{"id": "wire", "mesh": "line_only.obj"}]}), encoding="utf-8")
            p_line = self._run_asm(m_line, root / "out_line")
            self.assertEqual(p_line.returncode, 2)
            r_line = _strict_loads((root / "out_line/Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(r_line["verdict"], "FAIL")
            self.assertEqual(r_line["total_triangles"], 0)
            self.assertTrue(any("degenerate_mesh" in f and "wire" in f for f in r_line["failures"]))

            for label, fname, expected_tris in (("tiny", "tiny_valid.obj", 1), ("quad", "quad_valid.obj", 2)):
                mf = root / f"{label}.json"
                mf.write_text(json.dumps({"name": label, "parts": [{"id": "p", "mesh": fname}]}), encoding="utf-8")
                pr = self._run_asm(mf, root / f"out_{label}")
                self.assertEqual(pr.returncode, 0, pr.stdout[-600:])
                rp = _strict_loads((root / f"out_{label}/Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
                self.assertEqual(rp["verdict"], "PASS")
                self.assertEqual(rp["total_triangles"], expected_tris)

    def test_item02_external_uv_preservation_seams_mixed_and_multilayer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()

            # 1. Seam-split OBJ: two triangles sharing vertices (0,0,0)-(0.02,0,0) with DIFFERENT corner UVs per face
            seam_obj = root / "seam.obj"
            seam_obj.write_text(
                "\n".join([
                    "v 0 0 0",
                    "v 0.02 0 0",
                    "v 0 0.02 0",
                    "v 0.02 0.02 0",
                    "vt 0.10 0.20",
                    "vt 0.40 0.20",
                    "vt 0.10 0.60",
                    "vt 0.70 0.80",
                    "vt 0.90 0.80",
                    "vt 0.90 0.95",
                    "f 1/1 2/2 3/3",
                    "f 2/4 4/5 3/6",
                ]) + "\n",
                encoding="ascii",
            )
            m_seam = root / "seam.json"
            m_seam.write_text(json.dumps({"name": "Seam", "parts": [{"id": "p", "mesh": seam_obj.name}]}), encoding="utf-8")
            p_seam = self._run_asm(m_seam, root / "out_seam")
            self.assertEqual(p_seam.returncode, 0, p_seam.stdout[-600:])

            # 2. Mixed-UV & Multi-UV-layer GLB built inside Blender:
            #    ObjA has 2 UV layers (UV_Main active with out-of-[0,1] UVs + UV_Alt)
            #    ObjB has 0 UV layers (must get generated UVs without altering ObjA's UVs!)
            mixed_glb = root / "mixed_uv.glb"
            build_glb = self._run_blender_py(
                """
import bpy, sys
from pathlib import Path
bpy.ops.wm.read_factory_settings(use_empty=True)
# ObjA with 2 UV layers (including out-of-[0,1] coordinates)
me_a = bpy.data.meshes.new("MeshA")
me_a.from_pydata([(0,0,0),(0.02,0,0),(0,0.03,0)], [], [(0,1,2)])
uv1 = me_a.uv_layers.new(name="UV_Main")
uv2 = me_a.uv_layers.new(name="UV_Alt")
me_a.uv_layers.active = uv1
for idx, (u, v) in enumerate([(1.25, -0.35), (1.75, -0.35), (1.25, 0.45)]):
    uv1.data[idx].uv = (u, v)
for idx, (u, v) in enumerate([(0.15, 0.25), (0.55, 0.25), (0.15, 0.75)]):
    uv2.data[idx].uv = (u, v)
ob_a = bpy.data.objects.new("ObjA", me_a)
bpy.context.collection.objects.link(ob_a)
# ObjB with 0 UV layers
me_b = bpy.data.meshes.new("MeshB")
me_b.from_pydata([(0.05,0,0),(0.07,0,0),(0.05,0.03,0)], [], [(0,1,2)])
ob_b = bpy.data.objects.new("ObjB", me_b)
bpy.context.collection.objects.link(ob_b)
bpy.ops.export_scene.gltf(filepath=sys.argv[-1], export_format="GLB")
""".strip() + "\n",
                str(mixed_glb),
            )
            self.assertEqual(build_glb.returncode, 0, build_glb.stdout[-500:])
            m_mix = root / "mixed.json"
            m_mix.write_text(json.dumps({"name": "Mixed", "parts": [{"id": "p", "mesh": mixed_glb.name}]}), encoding="utf-8")
            p_mix = self._run_asm(m_mix, root / "out_mix")
            self.assertEqual(p_mix.returncode, 0, p_mix.stdout[-600:])

            # 3. Pure UV-less OBJ gets UVs cleanly
            nolayer = root / "no_uv.obj"
            nolayer.write_text("v 0 0 0\nv 0.02 0 0\nv 0 0.03 0\nf 1 2 3\n", encoding="ascii")
            m_no = root / "no_uv.json"
            m_no.write_text(json.dumps({"name": "NoUV", "parts": [{"id": "p", "mesh": nolayer.name}]}), encoding="utf-8")
            p_no = self._run_asm(m_no, root / "out_no_uv")
            self.assertEqual(p_no.returncode, 0, p_no.stdout[-600:])

            # Verify per-face-corner UVs on Seam (GLB+FBX), Mixed (GLB+FBX), and NoUV (GLB)
            audit = self._run_blender_py(
                """
import bpy, json, sys
from pathlib import Path
def read_uvs(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if path.suffix.lower() == ".glb":
        bpy.ops.import_scene.gltf(filepath=str(path))
    else:
        bpy.ops.import_scene.fbx(filepath=str(path))
    bpy.context.view_layer.update()
    ob = next(o for o in bpy.context.scene.objects if o.type == "MESH")
    me = ob.data
    layers = [l.name for l in me.uv_layers]
    out_layers = {}
    for l in me.uv_layers:
        faces = []
        for poly in me.polygons:
            corners = []
            for li in poly.loop_indices:
                v = ob.matrix_world @ me.vertices[me.loops[li].vertex_index].co
                uv = l.data[li].uv
                corners.append(([round(v.x*1000, 3), round(v.y*1000, 3), round(v.z*1000, 3)], [round(float(uv.x), 5), round(float(uv.y), 5)]))
            faces.append(sorted(corners))
        out_layers[l.name] = sorted(faces)
    return {"layers": layers, "active": me.uv_layers.active.name if me.uv_layers.active else None, "faces_by_layer": out_layers}

res = {Path(p).name: read_uvs(Path(p)) for p in sys.argv[sys.argv.index("--")+1:]}
print("@@UV@@" + json.dumps(res))
""".strip() + "\n",
                str(root / "out_seam/Models/Seam_Assembled.glb"),
                str(root / "out_seam/Models/Seam_Assembled.fbx"),
                str(root / "out_mix/Models/Mixed_Assembled.glb"),
                str(root / "out_mix/Models/Mixed_Assembled.fbx"),
                str(root / "out_no_uv/Models/NoUV_Assembled.glb"),
            )
            self.assertEqual(audit.returncode, 0, audit.stdout[-500:])
            uv_data = json.loads([ln for ln in audit.stdout.splitlines() if ln.startswith("@@UV@@")][-1].split("@@UV@@", 1)[1])

            # Seam check: BOTH faces preserve their distinct corner UVs at shared vertices in GLB & FBX
            for fname in ("Seam_Assembled.glb", "Seam_Assembled.fbx"):
                active = uv_data[fname]["active"]
                faces = uv_data[fname]["faces_by_layer"][active]
                self.assertEqual(len(faces), 2, uv_data[fname])
                uv_sets = [{tuple(uv) for _, uv in f} for f in faces]
                self.assertIn({(0.1, 0.2), (0.4, 0.2), (0.1, 0.6)}, uv_sets, uv_data[fname])
                self.assertIn({(0.7, 0.8), (0.9, 0.8), (0.9, 0.95)}, uv_sets, uv_data[fname])

            # Mixed + multi-UV-layer check: 2 UV layers preserved, out-of-[0,1] UVs on ObjA preserved
            for fname in ("Mixed_Assembled.glb", "Mixed_Assembled.fbx"):
                self.assertGreaterEqual(len(uv_data[fname]["layers"]), 2, uv_data[fname])
                active = uv_data[fname]["active"]
                all_uvs = {tuple(uv) for f in uv_data[fname]["faces_by_layer"][active] for _, uv in f}
                for want in ((1.25, -0.35), (1.75, -0.35), (1.25, 0.45)):
                    self.assertTrue(any(math.dist(u, want) <= 1e-4 for u in all_uvs), f"{fname} missing {want} in {all_uvs}")

            # UV-less external mesh got a UV layer generated cleanly
            self.assertGreaterEqual(len(uv_data["NoUV_Assembled.glb"]["layers"]), 1)

    def test_item03_translated_rotated_and_swapped_order_boundary_precision(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            cases = [
                ("at_20m_8.0", [20.0, 0.0, 0.005], [20.018, 0.0, 0.005], [0, 0, 0], False, "PASS", 8.0),
                ("at_50m_8.0", [50.0, 0.0, 0.005], [50.018, 0.0, 0.005], [0, 0, 0], False, "PASS", 8.0),
                ("at_20m_7.9", [20.0, 0.0, 0.005], [20.0179, 0.0, 0.005], [0, 0, 0], False, "PASS", 7.9),
                ("at_20m_8.1", [20.0, 0.0, 0.005], [20.0181, 0.0, 0.005], [0, 0, 0], False, "FAIL", 8.1),
                ("neg_yz_swapped", [-35.0, 15.0, 12.0], [-34.982, 15.0, 12.0], [0, 0, 0], True, "PASS", 8.0),
                ("rot27_at_20m", [20.0, -10.0, 0.005], [20.0 + 0.018 * math.cos(math.radians(27)), -10.0 + 0.018 * math.sin(math.radians(27)), 0.005], [0, 0, 27], False, "PASS", 8.0),
            ]
            for name, loc_b, loc_c, rot, swap, expect_v, expect_mm in cases:
                with self.subTest(case=name):
                    p_base = {"id": "base", "size_m": [0.01, 0.01, 0.01], "location_m": loc_b, "rotation_deg": rot}
                    p_child = {"id": "child", "parent": "base", "size_m": [0.01, 0.01, 0.01], "location_m": loc_c, "rotation_deg": rot}
                    parts = [p_child, p_base] if swap else [p_base, p_child]
                    mf = root / f"{name}.json"
                    mf.write_text(json.dumps({"name": "PosTest", "qa": {"max_parent_gap_m": 0.008}, "parts": parts}), encoding="utf-8")
                    out = root / f"out_{name}"
                    pr = self._run_asm(mf, out)
                    rep = _strict_loads((out / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
                    self.assertEqual(rep["verdict"], expect_v, rep)
                    self.assertEqual(pr.returncode, 2 if expect_v == "FAIL" else 0)
                    self.assertAlmostEqual(rep["contacts"][0]["mesh_gap_m"] * 1000.0, expect_mm, delta=0.001)

                    if expect_v == "PASS" and name in ("at_20m_8.0", "neg_yz_swapped"):
                        chk = self._run_blender_py(
                            """
import bpy, json, sys
from pathlib import Path
def centers(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if path.suffix.lower() == ".glb":
        bpy.ops.import_scene.gltf(filepath=str(path))
    else:
        bpy.ops.import_scene.fbx(filepath=str(path))
    bpy.context.view_layer.update()
    out = {}
    for ob in bpy.context.scene.objects:
        if ob.type != "MESH": continue
        pts = [ob.matrix_world @ v.co for v in ob.data.vertices]
        out[ob.name] = [
            round((min(p.x for p in pts) + max(p.x for p in pts)) * 500.0, 4),
            round((min(p.y for p in pts) + max(p.y for p in pts)) * 500.0, 4),
        ]
    return out
print("@@POS@@" + json.dumps({Path(p).suffix: centers(Path(p)) for p in sys.argv[sys.argv.index("--")+1:]}))
""".strip() + "\n",
                            str(out / "Models/PosTest_Assembled.glb"),
                            str(out / "Models/PosTest_Assembled.fbx"),
                        )
                        self.assertEqual(chk.returncode, 0, chk.stdout[-400:])
                        pos = json.loads([ln for ln in chk.stdout.splitlines() if ln.startswith("@@POS@@")][-1].split("@@POS@@", 1)[1])
                        for ext in (".glb", ".fbx"):
                            xs = sorted(v[0] for v in pos[ext].values())
                            ys = sorted(v[1] for v in pos[ext].values())
                            self.assertAlmostEqual(xs[0], min(loc_b[0], loc_c[0]) * 1000.0, delta=0.01)
                            self.assertAlmostEqual(xs[1], max(loc_b[0], loc_c[0]) * 1000.0, delta=0.01)
                            self.assertAlmostEqual(ys[0], loc_b[1] * 1000.0, delta=0.01)

    def test_item04_blender_cli_lock_denial_and_timeout_leave_existing_outputs_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            dest = root / "repeat"

            # 1. Establish accepted baseline (20 mm)
            m1 = root / "m1.json"
            m1.write_text(json.dumps({"name": "Demo", "parts": [{"id": "b", "size_m": [0.02, 0.02, 0.02]}]}), encoding="utf-8")
            p1 = self._run_asm(m1, dest)
            self.assertEqual(p1.returncode, 0, p1.stdout[-500:])

            tracked = {
                "glb": dest / "Models/Demo_Assembled.glb",
                "fbx": dest / "Models/Demo_Assembled.fbx",
                "png": dest / "Preview/assembly_4view.png",
                "json": dest / "Preview/assembly_qa_report.json",
            }
            before = {k: fp.read_bytes() for k, fp in tracked.items()}

            # 2. Run 90 mm with lock-open PermissionError injected in Blender -> exit 2, report:null, 0 bytes changed
            m2 = root / "m2.json"
            m2.write_text(json.dumps({"name": "Demo", "parts": [{"id": "b", "size_m": [0.09, 0.02, 0.02]}]}), encoding="utf-8")
            wrap_deny = root / "wrap_deny.py"
            wrap_deny.write_text(
                """
import importlib.util, os, sys
from pathlib import Path
from unittest.mock import patch
args = sys.argv[sys.argv.index("--") + 1:]
spec = importlib.util.spec_from_file_location("asm_test", args[0])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
sys.argv = sys.argv[:sys.argv.index("--") + 1] + args[1:]
real_open = os.open
def deny_lock(path, flags, *a, **kw):
    if str(path).endswith(".lock"):
        raise PermissionError("simulated CLI lock denied")
    return real_open(path, flags, *a, **kw)
with patch("os.open", side_effect=deny_lock):
    raise SystemExit(mod.main())
""".strip() + "\n",
                encoding="utf-8",
            )
            p_deny = subprocess.run(
                [
                    self.blender_exe, "-b", "--factory-startup", "--python-exit-code", "1",
                    "-P", str(wrap_deny), "--", str(self.asm_script),
                    "--manifest", str(m2), "--out-dir", str(dest), "--qa-res", "96", "--qa-samples", "1",
                ],
                capture_output=True, encoding="utf-8", errors="replace", timeout=120,
            )
            self.assertEqual(p_deny.returncode, 2, p_deny.stdout[-500:] + p_deny.stderr[-400:])
            self.assertIn("output publish lock unavailable", p_deny.stderr)
            marker = [ln for ln in p_deny.stdout.splitlines() if ln.startswith("@@ASSEMBLY@@")][-1]
            payload = json.loads(marker.split("@@ASSEMBLY@@", 1)[1])
            self.assertEqual(payload, {"verdict": "FAIL", "report": None})
            for k, fp in tracked.items():
                self.assertEqual(fp.read_bytes(), before[k], f"{k} modified on lock denial")

            # 3. Also test lock timeout when parent process holds the lock
            wrap_to = root / "wrap_timeout.py"
            wrap_to.write_text(
                """
import importlib.util, sys
args = sys.argv[sys.argv.index("--") + 1:]
spec = importlib.util.spec_from_file_location("asm_test", args[0])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
sys.argv = sys.argv[:sys.argv.index("--") + 1] + args[1:]
orig_lock = mod.output_commit_lock
mod.output_commit_lock = lambda target_dir, **kw: orig_lock(target_dir, timeout=0.15)
raise SystemExit(mod.main())
""".strip() + "\n",
                encoding="utf-8",
            )
            with output_commit_lock(dest, timeout=5.0):
                p_to = subprocess.run(
                    [
                        self.blender_exe, "-b", "--factory-startup", "--python-exit-code", "1",
                        "-P", str(wrap_to), "--", str(self.asm_script),
                        "--manifest", str(m2), "--out-dir", str(dest), "--qa-res", "96", "--qa-samples", "1",
                    ],
                    capture_output=True, encoding="utf-8", errors="replace", timeout=120,
                )
            self.assertEqual(p_to.returncode, 2, p_to.stdout[-500:] + p_to.stderr[-400:])
            self.assertIn("output publish lock unavailable", p_to.stderr)
            marker_to = [ln for ln in p_to.stdout.splitlines() if ln.startswith("@@ASSEMBLY@@")][-1]
            self.assertEqual(json.loads(marker_to.split("@@ASSEMBLY@@", 1)[1]), {"verdict": "FAIL", "report": None})
            for k, fp in tracked.items():
                self.assertEqual(fp.read_bytes(), before[k], f"{k} modified on lock timeout")


if __name__ == "__main__":
    unittest.main()
