"""Formal regression and property-based invariant tests for v0.5.11 fixes (Items 01, 02, 03, 04)."""

from __future__ import annotations

import itertools
import json
import math
import os
import random
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from multiview_qa.part_split import plan_part_split
from multiview_qa.qa.assembly import (
    BLENDER_MAX_UV_LAYERS,
    compute_preview_camera_framing,
    compute_required_uv_layers,
    parse_simple_yaml,
    parse_yaml_scalar,
    split_float32_translation,
    strip_yaml_inline_comment,
    validate_manifest_parts,
)

try:
    import yaml as pyyaml
except ImportError:
    pyyaml = None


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


def _f32(x: float) -> float:
    return float(struct.unpack("<f", struct.pack("<f", x))[0])


class TestItem01TranslationSplitInvariants(unittest.TestCase):
    def test_property_split_translation_exact_for_gltf_and_fbx_cm_across_scales(self) -> None:
        rng = random.Random(20270103)
        samples = [
            (0.0, 0.0, 0.005),
            (0.0179, 0.0, 0.005),
            (-24.982, 0.0, 0.005),
            (40.018, 0.0, 0.005),
            (150.017999, 0.0, 0.005),
            (4096.0179, 0.0, 0.005),
            (-4096.0179, 0.0, 0.005),
            (100000.0179, -50000.123456, 12.345678),
        ]
        for _ in range(40):
            scale = 10.0 ** rng.uniform(-2.0, 5.0)
            samples.append(
                (
                    rng.uniform(-scale, scale),
                    rng.uniform(-scale, scale),
                    rng.uniform(-scale, scale),
                )
            )

        for target in samples:
            node, residual = split_float32_translation(target)
            for i in range(3):
                # 1. Exact reconstruction in float64
                self.assertAlmostEqual(node[i] + residual[i], target[i], delta=1e-12)
                # 2. node_f32 is bit-exact in IEEE-754 float32
                self.assertEqual(_f32(node[i]), node[i])
                # 3. node_f32 * 100.0 (FBX cm scaling) is ALSO bit-exact in IEEE-754 float32
                self.assertEqual(_f32(node[i] * 100.0), node[i] * 100.0)
                if abs(target[i]) <= 167772.0:
                    self.assertLessEqual(abs(residual[i]), 0.5 + 1e-12)

    def test_simulated_export_roundtrip_preserves_sub_micrometer_gaps(self) -> None:
        for base_x, gap_mm in ((0.0, 7.9), (150.0, 7.999), (4096.0, 7.9), (-4096.0, 7.9), (50000.0, 7.999)):
            half = 0.005
            child_x = base_x + 2 * half + gap_mm * 0.001
            nb, rb = split_float32_translation((base_x, 0.0, 0.005))
            nc, rc = split_float32_translation((child_x, 0.0, 0.005))
            # Simulate float32 local vertex storage + float32 node translation reconstructed in float64
            base_max = nb[0] + _f32(half + rb[0])
            child_min = nc[0] + _f32(-half + rc[0])
            got_gap_mm = (child_min - base_max) * 1000.0
            self.assertAlmostEqual(got_gap_mm, gap_mm, delta=0.001)

    def test_rejects_non_finite_and_overflow(self) -> None:
        for bad in ((float("nan"), 0.0, 0.0), (float("inf"), 0.0, 0.0), (True, 0.0, 0.0), (1e40, 0.0, 0.0)):
            with self.assertRaises(ValueError):
                split_float32_translation(bad)


class TestItem02UVLayerUnionCount(unittest.TestCase):
    def test_same_and_different_8_vs_9_boundary(self) -> None:
        # same8: shared active layer at index 0, union = 8 -> passes without unified layer
        same8 = [["Shared", "A1", "A2", "A3"], ["Shared", "B1", "B2", "B3", "B4"]]
        req, need, names = compute_required_uv_layers(same8, ["Shared", "Shared"])
        self.assertEqual((req, need, len(names)), (8, False, 8))
        self.assertLessEqual(req, BLENDER_MAX_UV_LAYERS)

        # same9: shared active layer at index 0, union = 9 -> exceeds Blender's 8-layer limit!
        same9 = [["Shared", "A1", "A2", "A3", "A4"], ["Shared", "B1", "B2", "B3", "B4"]]
        req9, need9, names9 = compute_required_uv_layers(same9, ["Shared", "Shared"])
        self.assertEqual((req9, need9, len(names9)), (9, False, 9))
        self.assertGreater(req9, BLENDER_MAX_UV_LAYERS)

        # different8: distinct active names (3 + 4 = 7 existing + 1 unified = 8) -> passes
        diff8 = [["A0", "A1", "A2"], ["B0", "B1", "B2", "B3"]]
        req_d8, need_d8, _ = compute_required_uv_layers(diff8, ["A0", "B0"])
        self.assertEqual((req_d8, need_d8), (8, True))

        # different9: distinct active names (4 + 4 = 8 existing + 1 unified = 9) -> exceeds limit
        diff9 = [["A0", "A1", "A2", "A3"], ["B0", "B1", "B2", "B3"]]
        req_d9, need_d9, _ = compute_required_uv_layers(diff9, ["A0", "B0"])
        self.assertEqual((req_d9, need_d9), (9, True))

    def test_single_mesh_second_active_promotion_and_permutation_invariance(self) -> None:
        # Single mesh whose active UV is at index 1 still requires promotion to index 0
        req, need, _ = compute_required_uv_layers([["UV_Base", "UV_Second"]], ["UV_Second"])
        self.assertEqual((req, need), (3, True))

        # Mesh order permutation invariance
        meshes = [
            (["Shared", "A1", "A2"], "Shared"),
            (["Shared", "B1", "B2", "B3"], "Shared"),
            (["Shared", "C1", "C2", "C3"], "Shared"),
        ]
        results = set()
        for perm in itertools.permutations(meshes):
            r, n, names = compute_required_uv_layers([m[0] for m in perm], [m[1] for m in perm])
            results.add((r, n, tuple(names)))
        self.assertEqual(len(results), 1)
        self.assertEqual(next(iter(results))[0], 9)


class TestItem03CameraFramingProperties(unittest.TestCase):
    VIEWS = (
        ("front", True, (0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),
        ("side", True, (1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),
        ("top", True, (0.0, 0.0, 1.0), (0.0, 1.0, 0.0)),
        ("hero", False, (0.75, -1.0, 0.55), (0.0, 0.0, 1.0)),
    )

    def test_property_scale_and_aspect_invariance_in_frustum(self) -> None:
        shapes = (
            (0.001, 0.001, 0.001),
            (1.0, 1.0, 1.0),
            (80.0, 80.0, 80.0),
            (800.0, 800.0, 800.0),
            (5000.0, 5000.0, 5000.0),
            (0.4, 0.5, 2.0),
            (3.0, 0.6, 0.5),
            (0.02, 5.0, 0.03),
        )
        for sx, sy, sz in shapes:
            bmin = (-sx / 2.0, -sy / 2.0, 0.0)
            bmax = (sx / 2.0, sy / 2.0, sz)
            for vn, is_ortho, dv, up in self.VIEWS:
                fr = compute_preview_camera_framing(bmin, bmax, dv, up, is_ortho=is_ortho, fill=0.88)
                self.assertTrue(fr["in_frustum"], f"{(sx, sy, sz)} {vn}: {fr}")
                self.assertGreater(fr["clip_start"], 0.0)
                self.assertLess(fr["clip_start"], fr["min_depth"])
                self.assertLess(fr["max_depth"], fr["clip_end"])
                self.assertLessEqual(fr["ndc_x_max"], 0.90)
                self.assertLessEqual(fr["ndc_y_max"], 0.90)
                self.assertTrue(fr["projected_area_nonzero"])

    def test_exact_uniform_scaling_preserves_ndc_footprint(self) -> None:
        for vn, is_ortho, dv, up in self.VIEWS:
            ref = compute_preview_camera_framing((-0.5, -0.5, 0.0), (0.5, 0.5, 1.0), dv, up, is_ortho=is_ortho)
            for k in (0.1, 80.0, 800.0, 4000.0):
                scaled = compute_preview_camera_framing(
                    (-0.5 * k, -0.5 * k, 0.0), (0.5 * k, 0.5 * k, 1.0 * k), dv, up, is_ortho=is_ortho
                )
                self.assertAlmostEqual(scaled["ndc_x_max"], ref["ndc_x_max"], delta=1e-9)
                self.assertAlmostEqual(scaled["ndc_y_max"], ref["ndc_y_max"], delta=1e-9)
                self.assertAlmostEqual(scaled["distance"] / k, ref["distance"], delta=1e-9)
                if is_ortho:
                    self.assertAlmostEqual(scaled["ortho_scale"] / k, ref["ortho_scale"], delta=1e-9)

    def test_flat_planar_mesh_does_not_crash_and_distinguishes_edge_on(self) -> None:
        top = compute_preview_camera_framing((0.0, 0.0, 0.0), (0.2, 0.3, 0.0), (0.0, 0.0, 1.0), (0.0, 1.0, 0.0), is_ortho=True)
        front = compute_preview_camera_framing((0.0, 0.0, 0.0), (0.2, 0.3, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, 1.0), is_ortho=True)
        self.assertTrue(top["in_frustum"] and top["projected_area_nonzero"])
        self.assertTrue(front["in_frustum"] and not front["projected_area_nonzero"])


class TestItem04SimpleYAMLCommentParsing(unittest.TestCase):
    CASES = {
        "plain": ('"panel #1.obj"', "false", False, bool),
        "comment": ('"panel #1.obj"', "false  # preserve UV", False, bool),
        "quoted": ('"panel #1.obj"', '"false" # invalid', "false", str),
        "true_comment": ('"panel #1.obj"', "true # unwrap", True, bool),
        "single": ('"panel #1.obj"', "'false' # invalid", "false", str),
        "tight": ('"panel #1.obj"', "false#literal", "false#literal", str),
        "path": ("'panel #1.obj' # file", "false # extra", False, bool),
        "numeric": ('"panel #1.obj"', "0 # invalid", 0, int),
    }

    def test_simple_yaml_parser_handles_inline_comments_quotes_and_types(self) -> None:
        for name, (mesh_expr, flag_expr, expected_val, expected_type) in self.CASES.items():
            doc = f"name: Review\nparts:\n  - id: panel\n    mesh: {mesh_expr}\n    reproject_uv: {flag_expr}\n"
            parsed = parse_simple_yaml(doc)
            part = parsed["parts"][0]
            self.assertEqual(part["mesh"], "panel #1.obj", f"{name}: mesh={part['mesh']!r}")
            self.assertEqual(part["reproject_uv"], expected_val, f"{name}: val={part['reproject_uv']!r}")
            self.assertIs(type(part["reproject_uv"]), expected_type, f"{name}: type={type(part['reproject_uv'])}")

            chk = validate_manifest_parts(parsed)
            if expected_type is bool:
                self.assertTrue(chk["ok"], f"{name}: {chk}")
            else:
                self.assertFalse(chk["ok"], f"{name}: expected rejection")
                self.assertIn("reproject_uv", " ".join(chk["errors"]))

            if pyyaml is not None:
                ref = pyyaml.safe_load(doc)
                self.assertEqual(parsed, ref, f"{name}: simple parser diverged from PyYAML")
                self.assertIs(type(parsed["parts"][0]["reproject_uv"]), type(ref["parts"][0]["reproject_uv"]))

    def test_escaped_quotes_flow_lists_and_unclosed_quote_rejection(self) -> None:
        self.assertEqual(strip_yaml_inline_comment("mesh: 'it''s #1.obj' # trailing"), "mesh: 'it''s #1.obj'")
        self.assertEqual(parse_yaml_scalar("'it''s #1.obj' # trailing"), "it's #1.obj")
        self.assertEqual(parse_yaml_scalar('"quote \\"#1\\".obj" # trailing'), 'quote "#1".obj')
        self.assertEqual(parse_yaml_scalar("[1.0, 2.0, 3.0] # meters"), [1.0, 2.0, 3.0])
        self.assertEqual(parse_yaml_scalar("false#literal"), "false#literal")
        with self.assertRaises(ValueError):
            strip_yaml_inline_comment('reproject_uv: "unclosed # comment')


class TestV0511BlenderEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.blender = _find_blender()
        if not cls.blender:
            raise unittest.SkipTest("Blender executable not found; skipping Blender end-to-end tests")
        argv = plan_part_split("fictional 14-inch laptop")["assembly_argv"]
        cls.asm_script = Path(argv[argv.index("-P") + 1])

    def _run_blender_script(self, script: Path, *extra: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self.blender, "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(script), "--", *extra],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )

    def _run_blender_code(self, code: str, *extra: str) -> subprocess.CompletedProcess:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as fh:
            fh.write(code)
            tmp_py = Path(fh.name)
        try:
            return self._run_blender_script(tmp_py, *extra)
        finally:
            tmp_py.unlink(missing_ok=True)

    def test_item01_distant_roundtrip_and_single_format_fault_injection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()

            # 1. Verify distant coordinates preserve exact gaps in both GLB & FBX re-import
            for label, x, gap_mm, expect_rc in (
                ("near", 150.0, 7.999, 0),
                ("far", 4096.0, 7.9, 0),
                ("negative", -4096.0, 7.9, 0),
                ("over", 4096.0, 8.003, 2),
            ):
                mf = root / f"{label}.json"
                mf.write_text(
                    json.dumps(
                        {
                            "name": "Dist",
                            "qa": {"max_parent_gap_m": 0.008},
                            "parts": [
                                {"id": "base", "size_m": [0.01, 0.01, 0.01], "location_m": [x, 0.0, 0.005]},
                                {
                                    "id": "child",
                                    "parent": "base",
                                    "size_m": [0.01, 0.01, 0.01],
                                    "location_m": [x + 0.01 + gap_mm * 0.001, 0.0, 0.005],
                                },
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                out = root / f"out_{label}"
                pr = self._run_blender_script(
                    self.asm_script, "--manifest", str(mf), "--out-dir", str(out), "--qa-res", "112", "--qa-samples", "1"
                )
                self.assertEqual(pr.returncode, expect_rc, pr.stdout[-500:] + pr.stderr[-400:])
                rep = _strict_loads((out / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
                if expect_rc == 0:
                    self.assertEqual(rep["verdict"], "PASS")
                    for fmt in ("glb", "fbx"):
                        self.assertTrue(rep["export_reimport_qa"][fmt]["passed"])
                        got_mm = rep["export_reimport_qa"][fmt]["contacts"][0]["mesh_gap_m"] * 1000.0
                        self.assertAlmostEqual(got_mm, gap_mm, delta=0.001)
                else:
                    self.assertEqual(rep["verdict"], "FAIL")
                    self.assertTrue(all(rep["outputs"][k] is None for k in ("glb", "fbx", "preview_sheet")))

            # 2. Single-format fault injection (gltf-only & fbx-only) must FAIL and protect prior 3 files
            injector = root / "inject_one.py"
            injector.write_text(
                """
import bpy, importlib.util, sys
i = sys.argv.index("--")
script, fmt = sys.argv[i + 1 : i + 3]
spec = importlib.util.spec_from_file_location("asm_mod", script)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
sys.argv = sys.argv[: i + 1] + sys.argv[i + 3 :]
class Proxy:
    def __init__(self, real): self.real = real
    def __getattr__(self, k): return getattr(self.real, k)
class Exports(Proxy):
    def __getattr__(self, k):
        call = getattr(self.real, k)
        if k != fmt: return call
        def shifted(*a, **kw):
            child = next(o for o in bpy.context.selected_objects if o.type == "MESH" and o.name == "child")
            old = child.data
            scratch = old.copy()
            child.data = scratch
            try:
                for v in scratch.vertices: v.co.x += 0.02
                scratch.update()
                bpy.context.view_layer.update()
                res = call(*a, **kw)
                print("@@INJECTED@@" + fmt, flush=True)
                return res
            finally:
                child.data = old
                bpy.data.meshes.remove(scratch)
                bpy.context.view_layer.update()
        return shifted
m.bpy = Proxy(bpy)
m.bpy.ops = Proxy(bpy.ops)
m.bpy.ops.export_scene = Exports(bpy.ops.export_scene)
raise SystemExit(m.main())
""".strip() + "\n",
                encoding="utf-8",
            )
            mf_inj = root / "inj.json"
            mf_inj.write_text(
                json.dumps(
                    {
                        "name": "Inj",
                        "qa": {"max_parent_gap_m": 0.008},
                        "parts": [
                            {"id": "base", "size_m": [0.01, 0.01, 0.01], "location_m": [0.0, 0.0, 0.005]},
                            {"id": "child", "parent": "base", "size_m": [0.01, 0.01, 0.01], "location_m": [0.0179, 0.0, 0.005]},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            for fmt, token in (("gltf", "glb"), ("fbx", "fbx")):
                dest = root / f"out_inj_{fmt}"
                sentinels = [
                    dest / "Models/Inj_Assembled.glb",
                    dest / "Models/Inj_Assembled.fbx",
                    dest / "Preview/assembly_4view.png",
                ]
                for idx, fp in enumerate(sentinels):
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    fp.write_bytes(b"KEEP_" + str(idx).encode("ascii"))
                pr = self._run_blender_script(
                    injector, str(self.asm_script), fmt, "--manifest", str(mf_inj), "--out-dir", str(dest), "--qa-res", "112", "--qa-samples", "1"
                )
                self.assertEqual(pr.returncode, 2, pr.stdout[-500:] + pr.stderr[-400:])
                self.assertIn("@@INJECTED@@" + fmt, pr.stdout)
                rep = _strict_loads((dest / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
                self.assertEqual(rep["verdict"], "FAIL")
                self.assertTrue(all(rep["outputs"][k] is None for k in ("glb", "fbx", "preview_sheet")))
                err_txt = " ".join(rep["failures"]).lower()
                self.assertIn(token, err_txt)
                self.assertIn("child", err_txt)
                for idx, fp in enumerate(sentinels):
                    self.assertEqual(fp.read_bytes(), b"KEEP_" + str(idx).encode("ascii"))

    def test_item02_uv_same9_rejected_and_same8_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            build_pr = self._run_blender_code(
                """
import bpy, sys
from pathlib import Path
out = Path(sys.argv[-1])
def make_fbx(name, common, counts):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    for i, n in enumerate(counts):
        x = i * 0.04
        me = bpy.data.meshes.new(f"G{i}")
        me.from_pydata([(x,0,0),(x+0.02,0,0),(x,0.03,0)], [], [(0,1,2)])
        me.update()
        for j in range(n):
            lname = "Shared" if (j == 0 and common) else f"L{i}_{j}"
            lay = me.uv_layers.new(name=lname)
            for k, uv in enumerate(((0.1,0.2),(0.4,0.2),(0.1,0.6))):
                lay.data[k].uv = (uv[0] + 0.4 * i, uv[1] + j * 0.01)
        me.uv_layers.active_index = 0
        me.uv_layers[0].active_render = True
        bpy.context.collection.objects.link(bpy.data.objects.new(me.name, me))
    bpy.context.view_layer.update()
    bpy.ops.export_scene.fbx(filepath=str(out / name), axis_forward="-Z", axis_up="Y")
make_fbx("same8.fbx", True, (4, 5))
make_fbx("same9.fbx", True, (5, 5))
make_fbx("diff8.fbx", False, (3, 4))
make_fbx("diff9.fbx", False, (4, 4))
""".strip() + "\n",
                str(root),
            )
            self.assertEqual(build_pr.returncode, 0, build_pr.stdout[-500:])

            for key, expect_rc in (("same8", 0), ("diff8", 0), ("same9", 2), ("diff9", 2)):
                mf = root / f"{key}.json"
                mf.write_text(json.dumps({"name": "UVTest", "parts": [{"id": "panel", "mesh": f"{key}.fbx"}]}), encoding="utf-8")
                dest = root / f"out_{key}"
                sentinel = dest / "Models/UVTest_Assembled.glb"
                if expect_rc == 2:
                    sentinel.parent.mkdir(parents=True, exist_ok=True)
                    sentinel.write_bytes(b"PRIOR_UV")
                pr = self._run_blender_script(
                    self.asm_script, "--manifest", str(mf), "--out-dir", str(dest), "--qa-res", "112", "--qa-samples", "1"
                )
                self.assertEqual(pr.returncode, expect_rc, f"{key}: {pr.stdout[-400:]}")
                rep = _strict_loads((dest / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
                if expect_rc == 2:
                    self.assertIn("uv_layer_limit_exceeded", " ".join(rep["failures"]))
                    self.assertEqual(sentinel.read_bytes(), b"PRIOR_UV")
                else:
                    self.assertEqual(rep["verdict"], "PASS")

    def test_item03_preview_framing_cube800_and_aspect_ratios(self) -> None:
        from PIL import Image
        import numpy as np

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            for label, dims in (("cube1", [1, 1, 1]), ("cube800", [800, 800, 800]), ("wide", [3, 0.6, 0.5])):
                mf = root / f"{label}.json"
                mf.write_text(
                    json.dumps(
                        {
                            "name": "View",
                            "parts": [
                                {
                                    "id": "body",
                                    "size_m": dims,
                                    "location_m": [0, 0, dims[2] / 2.0],
                                    "material": {"base_color": [0.04, 0.14, 0.35]},
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                dest = root / f"out_{label}"
                pr = self._run_blender_script(
                    self.asm_script, "--manifest", str(mf), "--out-dir", str(dest), "--qa-res", "192", "--qa-samples", "2"
                )
                self.assertEqual(pr.returncode, 0, f"{label}: {pr.stdout[-400:]}")
                with Image.open(dest / "Preview/assembly_4view.png") as im:
                    arr = np.array(im.convert("RGB")).astype(int)
                n = 192
                pad = (arr.shape[0] - 2 * n) // 3
                for idx in range(4):
                    x0 = pad + (idx % 2) * (pad + n)
                    y0 = pad + (idx // 2) * (pad + n)
                    tile = arr[y0 : y0 + n, x0 : x0 + n]
                    blue = (tile[:, :, 2] - tile[:, :, 0]) > 20
                    yy, xx = np.nonzero(blue)
                    self.assertGreater(int(blue.sum()), 300, f"{label} tile {idx} too small")
                    margin = int(min(xx.min(), yy.min(), n - 1 - xx.max(), n - 1 - yy.max()))
                    self.assertGreaterEqual(margin, 2, f"{label} tile {idx} clipped at edge (margin={margin})")

    def test_item04_yaml_inline_comments_in_blender_simple_parser(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "panel #1.obj").write_text(
                "v 0 0 0\nv 0.02 0 0\nv 0 0.03 0\nvt 0.1 0.2\nvt 0.4 0.2\nvt 0.1 0.6\nf 1/1 2/2 3/3\n",
                encoding="ascii",
            )
            cases = [
                ("comment", '"panel #1.obj"', "false  # preserve UV", 0),
                ("true_comment", '"panel #1.obj"', "true # unwrap", 0),
                ("path", "'panel #1.obj' # file", "false # extra", 0),
                ("quoted", '"panel #1.obj"', '"false" # invalid', 2),
                ("tight", '"panel #1.obj"', "false#literal", 2),
                ("numeric", '"panel #1.obj"', "0 # invalid", 2),
            ]
            for name, m_expr, f_expr, expect_rc in cases:
                mf = root / f"yaml_{name}.yaml"
                mf.write_text(
                    f"name: YamlTest\nparts:\n  - id: panel\n    mesh: {m_expr}\n    reproject_uv: {f_expr}\n",
                    encoding="utf-8",
                )
                dest = root / f"out_{name}"
                pr = self._run_blender_script(
                    self.asm_script, "--manifest", str(mf), "--out-dir", str(dest), "--qa-res", "112", "--qa-samples", "1"
                )
                self.assertEqual(pr.returncode, expect_rc, f"{name}: {pr.stdout[-400:]}")
                rep = _strict_loads((dest / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
                self.assertEqual(rep["verdict"], "PASS" if expect_rc == 0 else "FAIL")


if __name__ == "__main__":
    unittest.main()
