"""Formal regression and property-based invariant tests for v0.5.10 fixes (Items 01, 02, 03, 04)."""

from __future__ import annotations

import copy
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

from multiview_qa.part_split import load_part_split_manifest, plan_part_split
from multiview_qa.qa.assembly import (
    apply_float64_offset,
    build_mesh_bvh,
    compute_order_independent_frame,
    imported_triangle_has_area,
    mesh_surface_distance,
    validate_manifest_parts,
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


def _box_mesh_local(half: float = 0.005) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    verts = [
        (-half, -half, -half), (half, -half, -half), (half, half, -half), (-half, half, -half),
        (-half, -half, half), (half, -half, half), (half, half, half), (-half, half, half),
    ]
    tris = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (2, 3, 7), (2, 7, 6),
        (1, 2, 6), (1, 6, 5), (3, 0, 4), (3, 4, 7),
    ]
    return verts, tris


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


class TestItem01OrderIndependentFloat64Frame(unittest.TestCase):
    def test_all_6_permutations_produce_identical_offsets_and_exact_distances(self) -> None:
        local_v, local_t = _box_mesh_local(0.005)
        for base_x, sep, expected_gap in ((20.0, 0.018, 0.008), (50.0, 0.018003, 0.008003)):
            parts = [
                {"id": "base", "location_m": [base_x, 0.0, 0.005]},
                {"id": "child", "parent": "base", "location_m": [base_x + sep, 0.0, 0.005]},
                {"id": "ref", "location_m": [0.0, 0.0, 0.005]},
            ]
            origins = set()
            for perm in itertools.permutations(parts):
                perm_list = [copy.deepcopy(p) for p in perm]
                snap = copy.deepcopy(perm_list)
                origin, locs, offsets = compute_order_independent_frame(perm_list)
                self.assertEqual(perm_list, snap, "compute_order_independent_frame must not mutate inputs")
                origins.add(origin)
                b_bvh = build_mesh_bvh(apply_float64_offset(local_v, offsets["base"]), local_t)
                c_bvh = build_mesh_bvh(apply_float64_offset(local_v, offsets["child"]), local_t)
                dist = mesh_surface_distance(c_bvh, b_bvh)
                self.assertAlmostEqual(
                    dist, expected_gap, delta=1e-9,
                    msg=f"Order-dependent distance drift: base_x={base_x} perm={[p['id'] for p in perm]} dist={dist}",
                )
                self.assertEqual(locs["base"][0], base_x)
            self.assertEqual(len(origins), 1, f"Origin varied across permutations: {origins}")

    def test_property_two_distant_pairs_negative_coords_and_rotations_order_invariant(self) -> None:
        rng = random.Random(20270102)
        local_v, local_t = _box_mesh_local(0.005)
        for trial in range(10):
            ax, ay, az = rng.uniform(-60, -10), rng.uniform(-30, 30), rng.uniform(-10, 10)
            bx, by, bz = rng.uniform(10, 60), rng.uniform(-30, 30), rng.uniform(-10, 10)
            ang = rng.uniform(-180, 180)
            dx, dy = 0.018 * math.cos(math.radians(ang)), 0.018 * math.sin(math.radians(ang))
            rot_v = [_rotate_xyz(v, 0.0, 0.0, ang) for v in local_v]
            parts = [
                {"id": "p1_base", "location_m": [ax, ay, az]},
                {"id": "p1_child", "parent": "p1_base", "location_m": [ax + dx, ay + dy, az]},
                {"id": "p2_base", "location_m": [bx, by, bz]},
                {"id": "p2_child", "parent": "p2_base", "location_m": [bx + 0.018003, by, bz]},
            ]
            rng.shuffle(parts)
            _, _, offsets = compute_order_independent_frame(parts)
            d1 = mesh_surface_distance(
                build_mesh_bvh(apply_float64_offset(rot_v, offsets["p1_child"]), local_t),
                build_mesh_bvh(apply_float64_offset(rot_v, offsets["p1_base"]), local_t),
            )
            d2 = mesh_surface_distance(
                build_mesh_bvh(apply_float64_offset(local_v, offsets["p2_child"]), local_t),
                build_mesh_bvh(apply_float64_offset(local_v, offsets["p2_base"]), local_t),
            )
            self.assertAlmostEqual(d1, 0.008, delta=1e-9, msg=f"trial={trial} ang={ang} d1={d1}")
            self.assertAlmostEqual(d2, 0.008003, delta=1e-9, msg=f"trial={trial} d2={d2}")


class TestItem03PermutationInvariantTriangleArea(unittest.TestCase):
    def test_all_6_permutations_consistent_for_thin_valid_collinear_and_duplicates(self) -> None:
        # Thin valid triangle (0.0015 mm^2) rounded to float32 -> True for ALL 6 permutations
        thin_valid = tuple(_to_f32(p) for p in ((1.0, 1.0, 0.0), (1.005, 1.005, 0.0), (1.01, 1.0100006, 0.0)))
        for perm in itertools.permutations(thin_valid):
            self.assertTrue(imported_triangle_has_area(*perm), f"Thin valid rejected for perm={perm}")

        # Diagonal collinear line rounded to float32 -> False for ALL 6 permutations
        diag_line = tuple(_to_f32(p) for p in ((0.005, 0.004, 0.0), (0.006, 0.005, 0.001), (0.007, 0.006, 0.002)))
        for perm in itertools.permutations(diag_line):
            self.assertFalse(imported_triangle_has_area(*perm), f"Diagonal collinear accepted for perm={perm}")

        # Duplicate vertices -> False for ALL 6 permutations
        dup = tuple(_to_f32(p) for p in ((0.1, 0.2, 0.3), (0.1, 0.2, 0.3), (0.4, 0.5, 0.6)))
        for perm in itertools.permutations(dup):
            self.assertFalse(imported_triangle_has_area(*perm), f"Duplicate-vertex face accepted for perm={perm}")

        # Tiny valid face (0.1 mm x 0.001 mm) -> True for ALL 6 permutations
        tiny = tuple(_to_f32(p) for p in ((0.0, 0.0, 0.0), (0.0001, 0.0, 0.0), (0.0, 0.000001, 0.0)))
        for perm in itertools.permutations(tiny):
            self.assertTrue(imported_triangle_has_area(*perm), f"Tiny valid face rejected for perm={perm}")

        # Property: seeded random rotations & scales always yield identical verdict across all 6 permutations
        rng = random.Random(20270102)
        for scale in (1e-3, 1e-1, 1.0, 5.0):
            for trial in range(8):
                rx, ry, rz = rng.uniform(-180, 180), rng.uniform(-180, 180), rng.uniform(-180, 180)
                base_pts = [(0.0, 0.0, 0.0), (scale, 0.0, 0.0), (0.5 * scale, 1e-4 * scale, 0.0)]
                pts = tuple(_to_f32(_rotate_xyz(p, rx, ry, rz)) for p in base_pts)
                verdicts = {imported_triangle_has_area(*perm) for perm in itertools.permutations(pts)}
                self.assertEqual(len(verdicts), 1, f"Permutation disagreement: scale={scale} trial={trial} pts={pts}")


class TestItem04StrictReprojectUvValidation(unittest.TestCase):
    def test_validate_manifest_parts_accepts_only_bool_reproject_uv(self) -> None:
        # Omitted, False, True are valid
        for part in ({"id": "panel"}, {"id": "panel", "reproject_uv": False}, {"id": "panel", "reproject_uv": True}):
            chk = validate_manifest_parts({"parts": [part]})
            self.assertTrue(chk["ok"], chk)

        # Non-boolean values (including 0, 1, "false", "true", "0", "", None, [], {}) are rejected
        bad_values = ("false", "0", "true", "", 0, 1, None, [], {})
        for bad in bad_values:
            with self.subTest(bad=bad):
                chk = validate_manifest_parts({"parts": [{"id": "panel", "reproject_uv": bad}]})
                self.assertFalse(chk["ok"], f"Should reject reproject_uv={bad!r}")
                joined = " ".join(chk["errors"])
                self.assertIn("panel", joined)
                self.assertIn("reproject_uv", joined)

        # Verify YAML loader distinguishes unquoted false (bool) from quoted "false" (str)
        with tempfile.TemporaryDirectory() as td:
            p_ok = Path(td) / "ok.yaml"
            p_ok.write_text("name: Test\nparts:\n  - id: panel\n    reproject_uv: false\n", encoding="utf-8")
            doc = load_part_split_manifest(p_ok)
            self.assertIs(doc["parts"][0]["reproject_uv"], False)

            p_bad = Path(td) / "bad.yaml"
            p_bad.write_text('name: Test\nparts:\n  - id: panel\n    reproject_uv: "false"\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, r"panel.*reproject_uv"):
                load_part_split_manifest(p_bad)


class TestV0510BlenderEndToEnd(unittest.TestCase):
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

    def test_item01_blender_unrelated_first_and_two_distant_pairs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()

            # Unrelated ref first at 0, base+child at 20 m (PASS) and 50 m + 8.003 mm (FAIL)
            for label, x, sep, expect_rc, expect_v, expect_mm in (
                ("far20", 20.0, 0.018, 0, "PASS", 8.0),
                ("far50", 50.0, 0.018003, 2, "FAIL", 8.003),
            ):
                mf = root / f"{label}.json"
                mf.write_text(
                    json.dumps({
                        "name": "Ord",
                        "qa": {"max_parent_gap_m": 0.008},
                        "parts": [
                            {"id": "ref", "size_m": [0.01, 0.01, 0.01], "location_m": [0.0, 0.0, 0.005]},
                            {"id": "child", "parent": "base", "size_m": [0.01, 0.01, 0.01], "location_m": [x + sep, 0.0, 0.005]},
                            {"id": "base", "size_m": [0.01, 0.01, 0.01], "location_m": [x, 0.0, 0.005]},
                        ],
                    }),
                    encoding="utf-8",
                )
                out = root / f"out_{label}"
                pr = self._run_asm(mf, out)
                self.assertEqual(pr.returncode, expect_rc, pr.stdout[-500:])
                rep = _strict_loads((out / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
                self.assertEqual(rep["verdict"], expect_v)
                self.assertEqual(rep["total_triangles"], 36)
                self.assertAlmostEqual(rep["contacts"][0]["mesh_gap_m"] * 1000.0, expect_mm, delta=0.001)

            # Two distant parent-child pairs (negative -25m & positive +40m) both 8.0 mm -> PASS
            mf2 = root / "two_pairs.json"
            mf2.write_text(
                json.dumps({
                    "name": "TwoPairs",
                    "qa": {"max_parent_gap_m": 0.008},
                    "parts": [
                        {"id": "a_base", "size_m": [0.01, 0.01, 0.01], "location_m": [-25.0, 0.0, 0.005]},
                        {"id": "b_child", "parent": "b_base", "size_m": [0.01, 0.01, 0.01], "location_m": [40.018, 0.0, 0.005]},
                        {"id": "a_child", "parent": "a_base", "size_m": [0.01, 0.01, 0.01], "location_m": [-24.982, 0.0, 0.005]},
                        {"id": "b_base", "size_m": [0.01, 0.01, 0.01], "location_m": [40.0, 0.0, 0.005]},
                    ],
                }),
                encoding="utf-8",
            )
            out2 = root / "out_two_pairs"
            pr2 = self._run_asm(mf2, out2)
            self.assertEqual(pr2.returncode, 0, pr2.stdout[-500:])
            rep2 = _strict_loads((out2 / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep2["verdict"], "PASS")
            self.assertEqual(len(rep2["contacts"]), 2)
            for c in rep2["contacts"]:
                self.assertAlmostEqual(c["mesh_gap_m"] * 1000.0, 8.0, delta=0.001)

    def test_item02_distinct_uv_names_auxiliary_collision_second_active_and_limit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()

            # Build FBX with:
            # - ObjA: ["NamedA", "Aux"] active="NamedA"
            # - ObjB: ["NamedB", "Aux"] active="NamedB" (collides with ObjA's "Aux" + ShaderNodeUVMap -> "NamedB")
            # - ObjC: 0 UV layers (mixed UV-less)
            fbx_complex = root / "complex_uv.fbx"
            fbx_limit = root / "limit_uv.fbx"
            build_res = self._run_blender_py(
                """
import bpy, sys
from pathlib import Path

# 1. Complex UV fixture (distinct active UV names, colliding auxiliary layer "Aux", UV-less ObjC, UVMap material node)
bpy.ops.wm.read_factory_settings(use_empty=True)
ma = bpy.data.meshes.new("ObjA")
ma.from_pydata([(0,0,0),(0.02,0,0),(0,0.03,0)], [], [(0,1,2)])
uva = ma.uv_layers.new(name="NamedA")
auxa = ma.uv_layers.new(name="Aux")
for k, uv in enumerate([(0.1,0.2),(0.4,0.2),(0.1,0.6)]):
    uva.data[k].uv = uv
    auxa.data[k].uv = (0.9, 0.9)
ma.uv_layers.active = uva
oba = bpy.data.objects.new("ObjA", ma)
bpy.context.collection.objects.link(oba)

mb = bpy.data.meshes.new("ObjB")
mb.from_pydata([(0.04,0,0),(0.06,0,0),(0.04,0.03,0)], [], [(0,1,2)])
uvb = mb.uv_layers.new(name="NamedB")
auxb = mb.uv_layers.new(name="Aux")
for k, uv in enumerate([(0.5,0.2),(0.8,0.2),(0.5,0.6)]):
    uvb.data[k].uv = uv
    auxb.data[k].uv = (0.05, 0.05)
mb.uv_layers.active = uvb
uvb.active_render = True
mat_b = bpy.data.materials.new("MatB")
uv_node = mat_b.node_tree.nodes.new("ShaderNodeUVMap")
uv_node.uv_map = "NamedB"
mb.materials.append(mat_b)
obb = bpy.data.objects.new("ObjB", mb)
bpy.context.collection.objects.link(obb)

mc = bpy.data.meshes.new("ObjC")
mc.from_pydata([(0.08,0,0),(0.10,0,0),(0.08,0.03,0)], [], [(0,1,2)])
obc = bpy.data.objects.new("ObjC", mc)
bpy.context.collection.objects.link(obc)

bpy.context.view_layer.update()
bpy.ops.export_scene.fbx(filepath=sys.argv[-2], axis_forward="-Z", axis_up="Y")

# 2. Exceeds 8-UV-layer limit fixture (4 layers on Lim0 + 4 different layers on Lim1 -> 8 distinct + 1 unified = 9 > 8)
bpy.ops.wm.read_factory_settings(use_empty=True)
for idx in range(2):
    m = bpy.data.meshes.new(f"Lim{idx}")
    x = 0.04 * idx
    m.from_pydata([(x,0,0),(x+0.02,0,0),(x,0.03,0)], [], [(0,1,2)])
    for j in range(4):
        m.uv_layers.new(name=f"L{idx}_{j}")
    bpy.context.collection.objects.link(bpy.data.objects.new(f"Lim{idx}", m))
bpy.context.view_layer.update()
bpy.ops.export_scene.fbx(filepath=sys.argv[-1], axis_forward="-Z", axis_up="Y")
""".strip() + "\n",
                str(fbx_complex),
                str(fbx_limit),
            )
            self.assertEqual(build_res.returncode, 0, build_res.stdout[-500:])

            # Run complex_uv.fbx -> PASS, 3 tris, both GLB & FBX active+first corners match ObjA & ObjB active UVs
            m_c = root / "complex.json"
            m_c.write_text(json.dumps({"name": "Cplx", "parts": [{"id": "p", "mesh": fbx_complex.name}]}), encoding="utf-8")
            out_c = root / "out_cplx"
            pr_c = self._run_asm(m_c, out_c)
            self.assertEqual(pr_c.returncode, 0, pr_c.stdout[-600:])
            rep_c = _strict_loads((out_c / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_c["verdict"], "PASS")
            self.assertEqual(rep_c["total_triangles"], 3)

            audit = self._run_blender_py(
                """
import bpy, json, sys
from pathlib import Path
def read_corners(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if path.suffix.lower() == ".glb":
        bpy.ops.import_scene.gltf(filepath=str(path))
    else:
        bpy.ops.import_scene.fbx(filepath=str(path))
    bpy.context.view_layer.update()
    ob = next(o for o in bpy.context.scene.objects if o.type == "MESH")
    me = ob.data
    act = me.uv_layers.active
    first = me.uv_layers[0]
    by_xyz = {}
    for poly in me.polygons:
        for li in poly.loop_indices:
            v = ob.matrix_world @ me.vertices[me.loops[li].vertex_index].co
            key = f"{round(v.x*1000,1)+0.0},{round(v.y*1000,1)+0.0},{round(v.z*1000,1)+0.0}"
            by_xyz[key] = {
                "active": [round(float(act.data[li].uv.x), 5), round(float(act.data[li].uv.y), 5)],
                "first": [round(float(first.data[li].uv.x), 5), round(float(first.data[li].uv.y), 5)],
            }
    return {"layers": [l.name for l in me.uv_layers], "active_name": act.name, "corners": by_xyz}

res = {Path(p).suffix: read_corners(Path(p)) for p in sys.argv[sys.argv.index("--")+1:]}
print("@@CPLXUV@@" + json.dumps(res))
""".strip() + "\n",
                str(out_c / "Models/Cplx_Assembled.glb"),
                str(out_c / "Models/Cplx_Assembled.fbx"),
            )
            self.assertEqual(audit.returncode, 0, audit.stdout[-500:])
            data = json.loads([ln for ln in audit.stdout.splitlines() if ln.startswith("@@CPLXUV@@")][-1].split("@@CPLXUV@@", 1)[1])
            expected_corners = {
                "0.0,0.0,0.0": (0.1, 0.2),
                "20.0,0.0,0.0": (0.4, 0.2),
                "0.0,30.0,0.0": (0.1, 0.6),
                "40.0,0.0,0.0": (0.5, 0.2),
                "60.0,0.0,0.0": (0.8, 0.2),
                "40.0,30.0,0.0": (0.5, 0.6),
            }
            for ext in (".glb", ".fbx"):
                for k, want_uv in expected_corners.items():
                    self.assertIn(k, data[ext]["corners"], data[ext])
                    for field in ("active", "first"):
                        got = data[ext]["corners"][k][field]
                        self.assertLessEqual(math.dist(got, want_uv), 1e-5, f"{ext} {field} {k}: {got} vs {want_uv}")
            # FBX preserves original named layers alongside unified first channel
            self.assertIn("NamedA", data[".fbx"]["layers"])
            self.assertIn("NamedB", data[".fbx"]["layers"])
            self.assertIn("Aux", data[".fbx"]["layers"])

            # Direct Blender check: when a mesh's 2nd UV layer is active (index 1), _unify_imported_uv_layers
            # promotes the 2nd layer's exact UVs to index 0 (active + render) while keeping both named layers
            sec_res = self._run_blender_py(
                """
import bpy, importlib.util, json, sys
spec = importlib.util.spec_from_file_location("asm_mod", sys.argv[-1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
bpy.ops.wm.read_factory_settings(use_empty=True)
me = bpy.data.meshes.new("SecondActive")
me.from_pydata([(0,0,0),(0.02,0,0),(0,0.03,0)], [], [(0,1,2)])
u0 = me.uv_layers.new(name="UV_Base")
u1 = me.uv_layers.new(name="UV_SecondActive")
for k, uv in enumerate([(0.05,0.05),(0.06,0.06),(0.07,0.07)]):
    u0.data[k].uv = uv
for k, uv in enumerate([(0.5,0.2),(0.8,0.2),(0.5,0.6)]):
    u1.data[k].uv = uv
me.uv_layers.active = u1
u1.active_render = True
ob = bpy.data.objects.new("SecondActive", me)
bpy.context.collection.objects.link(ob)
unified = mod._unify_imported_uv_layers([ob], "second_active")
print("@@SEC@@" + json.dumps({
    "unified": unified,
    "layers": [l.name for l in me.uv_layers],
    "active": me.uv_layers.active.name,
    "first_uvs": [[round(float(d.uv.x), 5), round(float(d.uv.y), 5)] for d in me.uv_layers[0].data],
}))
""".strip() + "\n",
                str(self.asm_script),
            )
            self.assertEqual(sec_res.returncode, 0, sec_res.stdout[-500:])
            sec = json.loads([ln for ln in sec_res.stdout.splitlines() if ln.startswith("@@SEC@@")][-1].split("@@SEC@@", 1)[1])
            self.assertEqual(sec["active"], sec["layers"][0])
            self.assertEqual(sec["first_uvs"], [[0.5, 0.2], [0.8, 0.2], [0.5, 0.6]])
            self.assertIn("UV_Base", sec["layers"])
            self.assertIn("UV_SecondActive", sec["layers"])

            # UV layer limit (>8) must fail cleanly before exporting
            m_l = root / "limit.json"
            m_l.write_text(json.dumps({"name": "Lim", "parts": [{"id": "p", "mesh": fbx_limit.name}]}), encoding="utf-8")
            out_l = root / "out_lim"
            pr_l = self._run_asm(m_l, out_l)
            self.assertEqual(pr_l.returncode, 2, pr_l.stdout[-500:])
            rep_l = _strict_loads((out_l / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_l["verdict"], "FAIL")
            self.assertTrue(any("uv_layer_limit_exceeded" in f for f in rep_l["failures"]))
            self.assertFalse((out_l / "Models/Lim_Assembled.glb").exists())

    def test_item04_invalid_reproject_uv_protects_existing_files_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            obj = root / "uv.obj"
            obj.write_text(
                "v 0 0 0\nv 0.020 0 0\nv 0 0.030 0\nvt 0.1 0.2\nvt 0.4 0.2\nvt 0.1 0.6\nf 1/1 2/2 3/3\n",
                encoding="ascii",
            )
            dest = root / "out"
            m_ok = root / "ok.json"
            m_ok.write_text(json.dumps({"name": "Demo", "parts": [{"id": "panel", "mesh": obj.name}]}), encoding="utf-8")
            self.assertEqual(self._run_asm(m_ok, dest).returncode, 0)

            targets = {
                "glb": dest / "Models/Demo_Assembled.glb",
                "fbx": dest / "Models/Demo_Assembled.fbx",
                "png": dest / "Preview/assembly_4view.png",
            }
            before = {k: fp.read_bytes() for k, fp in targets.items()}

            m_bad = root / "bad.yaml"
            m_bad.write_text('name: Demo\nparts:\n  - id: panel\n    mesh: uv.obj\n    reproject_uv: "false"\n', encoding="utf-8")
            pr_bad = self._run_asm(m_bad, dest)
            self.assertEqual(pr_bad.returncode, 2, pr_bad.stdout[-500:])
            rep_bad = _strict_loads((dest / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_bad["verdict"], "FAIL")
            self.assertEqual(rep_bad["outputs"], {"glb": None, "fbx": None, "preview_sheet": None})
            self.assertTrue(any("panel" in f and "reproject_uv" in f for f in rep_bad["failures"]))
            for k, fp in targets.items():
                self.assertEqual(fp.read_bytes(), before[k], f"{k} changed despite invalid reproject_uv")


if __name__ == "__main__":
    unittest.main()
