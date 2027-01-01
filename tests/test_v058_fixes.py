"""Formal regression and property-based invariant tests for v0.5.8 fixes (Items 01, 02, 03, 04)."""

from __future__ import annotations

import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from multiview_qa.part_split import plan_part_split
from multiview_qa.qa.assembly import (
    _resolve_commit_lock_path,
    build_mesh_bvh,
    commit_staged_outputs,
    evaluate_part_contact,
    filter_positive_area_triangles,
    mesh_surface_distance,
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


def _rotate_xyz(pt: tuple[float, float, float], rx_deg: float, ry_deg: float, rz_deg: float) -> tuple[float, float, float]:
    x, y, z = pt
    ax, ay, az = math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)
    cx, sx = math.cos(ax), math.sin(ax)
    y, z = y * cx - z * sx, y * sx + z * cx
    cy, sy = math.cos(ay), math.sin(ay)
    x, z = x * cy + z * sy, -x * sy + z * cy
    cz, sz = math.cos(az), math.sin(az)
    x, y = x * cz - y * sz, x * sz + y * cz
    return (x, y, z)


def _aabb(pts: list[tuple[float, float, float]]) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    return (
        (min(p[0] for p in pts), min(p[1] for p in pts), min(p[2] for p in pts)),
        (max(p[0] for p in pts), max(p[1] for p in pts), max(p[2] for p in pts)),
    )


def _inspect_glb_fbx_in_blender(blender_exe: str, root: Path, paths: list[Path]) -> dict:
    helper = root / "_inspect_bounds.py"
    helper.write_text(
        """
import json, sys, bpy
from pathlib import Path

def inspect_one(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if path.suffix.lower() == ".glb":
        bpy.ops.import_scene.gltf(filepath=str(path))
    else:
        bpy.ops.import_scene.fbx(filepath=str(path))
    bpy.context.view_layer.update()
    pts = []
    areas = []
    for ob in bpy.context.scene.objects:
        if ob.type != "MESH":
            continue
        mw = ob.matrix_world
        vpts = [mw @ v.co for v in ob.data.vertices]
        pts.extend(vpts)
        ob.data.calc_loop_triangles()
        for lt in ob.data.loop_triangles:
            a, b, c = [vpts[i] for i in lt.vertices]
            areas.append((b - a).cross(c - a).length * 500000.0)
    return {
        "width_mm": round((max(p.x for p in pts) - min(p.x for p in pts)) * 1000.0, 6),
        "triangle_count": len(areas),
        "smallest_mm2": min(areas) if areas else 0.0,
    }

targets = [Path(p) for p in sys.argv[sys.argv.index("--") + 1:]]
print("@@BOUNDS@@" + json.dumps({p.name: inspect_one(p) for p in targets}))
""".strip() + "\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [blender_exe, "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(helper), "--", *map(str, paths)],
        capture_output=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stdout[-800:] + proc.stderr[-400:])
    line = [ln for ln in proc.stdout.splitlines() if ln.startswith("@@BOUNDS@@")][-1]
    return json.loads(line.split("@@BOUNDS@@", 1)[1])


class TestAssemblyPropertyInvariants(unittest.TestCase):
    """Property-based invariant tests covering rotation, translation, lock path, and every-stage rollback."""

    def test_property_rotation_and_translation_invariance_with_collinear_debris(self) -> None:
        # Base face at X=+0.005 m; valid panel at X=+0.045 m (40 mm gap) + collinear bridge at X=0.005..0.007 m
        base_v0 = [(0.005, -0.005, 0.0), (0.005, 0.005, 0.0), (0.005, 0.005, 0.010), (0.005, -0.005, 0.010)]
        base_t = [(0, 1, 2), (0, 2, 3)]
        panel_v0 = [
            (0.045, 0.004, 0.0), (0.045, 0.008, 0.0), (0.045, 0.004, 0.003),
            (0.005, 0.004, 0.0), (0.006, 0.004, 0.0), (0.007, 0.004, 0.0),
        ]
        panel_t = [(0, 1, 2), (3, 4, 5)]

        rng = random.Random(20270102)
        # Test explicit tricky angles + 20 seeded random 3D rotations & translations
        cases = [(0.0, 0.0, 0.0), (0.0, 0.0, 17.0), (0.0, 0.0, 30.0), (0.0, 0.0, 45.0), (23.5, -41.2, 137.8)]
        for _ in range(20):
            cases.append((rng.uniform(-180, 180), rng.uniform(-180, 180), rng.uniform(-180, 180)))

        for rx, ry, rz in cases:
            tx, ty, tz = rng.uniform(-50.0, 50.0), rng.uniform(-50.0, 50.0), rng.uniform(-50.0, 50.0)

            def xf(p: tuple[float, float, float]) -> tuple[float, float, float]:
                rp = _rotate_xyz(p, rx, ry, rz)
                return (rp[0] + tx, rp[1] + ty, rp[2] + tz)

            bv = [xf(p) for p in base_v0]
            pv = [xf(p) for p in panel_v0]

            # Filter positive-area triangles before/after rigid motion -> exact 40 mm invariant
            pos_t, deg_n = filter_positive_area_triangles(pv, panel_t)
            self.assertEqual(pos_t, [(0, 1, 2)])
            self.assertEqual(deg_n, 1)

            b_bvh = build_mesh_bvh(bv, base_t, ignore_degenerate=True)
            p_bvh = build_mesh_bvh(pv, panel_t, ignore_degenerate=True)
            dist = mesh_surface_distance(p_bvh, b_bvh)
            self.assertAlmostEqual(dist, 0.040, delta=1e-9, msg=f"Rotation ({rx},{ry},{rz}) drifted distance={dist}")

            cres = evaluate_part_contact(
                part_id="panel",
                parent_id="base",
                child_bvh=p_bvh,
                parent_bvh=b_bvh,
                child_aabb=_aabb(pv[:3]),
                parent_aabb=_aabb(bv),
                max_parent_gap_m=0.008,
                max_part_overlap_ratio=0.35,
            )
            self.assertAlmostEqual(cres["contact"]["mesh_gap_m"], 0.040, delta=1e-6)
            self.assertTrue(any("floating_part:panel->base" in f for f in cres["failures"]))

    def test_property_commit_failure_at_every_stage_preserves_existing_and_fresh_targets(self) -> None:
        keys = ("glb", "fbx", "preview_sheet", "qa_report")
        for has_prior in (True, False):
            for fail_idx in range(len(keys)):
                with self.subTest(has_prior=has_prior, fail_idx=fail_idx):
                    with tempfile.TemporaryDirectory() as td:
                        root = Path(td).resolve()
                        out = root / "out"
                        stage = root / "stage"
                        bkp = root / "backup"
                        out.mkdir()
                        stage.mkdir()

                        mapping = {}
                        for k in keys:
                            fp = out / f"{k}.dat"
                            sp = stage / f"{k}.dat"
                            if has_prior:
                                fp.write_bytes(f"OLD_{k}".encode("ascii"))
                            sp.write_bytes(f"NEW_{k}".encode("ascii"))
                            mapping[k] = (sp, fp)

                        real_replace = os.replace
                        target_src = mapping[keys[fail_idx]][0]

                        def fail_at_stage(src, dst):
                            if Path(src) == target_src:
                                raise OSError(f"injected failure at stage {fail_idx} ({keys[fail_idx]})")
                            return real_replace(src, dst)

                        with mock.patch("os.replace", side_effect=fail_at_stage):
                            with self.assertRaisesRegex(OSError, f"stage {fail_idx}"):
                                commit_staged_outputs(mapping, backup_dir=bkp)

                        # Backup directory must be cleaned on successful rollback
                        self.assertFalse(bkp.exists())
                        if has_prior:
                            for k in keys:
                                self.assertEqual((out / f"{k}.dat").read_bytes(), f"OLD_{k}".encode("ascii"))
                        else:
                            self.assertEqual(list(out.iterdir()), [])

    def test_property_lock_path_is_independent_of_temp_env_vars(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td).resolve() / "shared_output"
            dest.mkdir()
            paths = set()
            for idx in range(5):
                fake_tmp = str(Path(td) / f"env_temp_{idx}")
                with mock.patch.dict(os.environ, {"TEMP": fake_tmp, "TMP": fake_tmp, "TMPDIR": fake_tmp}):
                    paths.add(_resolve_commit_lock_path(dest))
            self.assertEqual(len(paths), 1, f"Lock path varied with TEMP env: {paths}")
            lock_p = next(iter(paths))
            self.assertEqual(lock_p.parent, dest.parent)
            self.assertNotEqual(lock_p.parent, dest)


class TestItem03CrossProcessPerJobTempLock(unittest.TestCase):
    def test_two_processes_with_separate_temp_dirs_publish_single_complete_version(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            final = root / "final"
            final.mkdir()

            worker_script = root / "worker.py"
            worker_script.write_text(
                """
import os, sys, time
from pathlib import Path
from unittest.mock import patch
from multiview_qa.qa import assembly as asm

def wait_for(p, sec):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if p.exists():
            return True
        time.sleep(0.01)
    return False

root = Path(sys.argv[1]).resolve()
ver = sys.argv[2]
folder = root / ver
folder.mkdir()
final = root / "final"
mapping = {}
for ext in ("glb", "fbx", "png"):
    sp = folder / f"demo.{ext}"
    sp.write_text(ver, encoding="ascii")
    mapping[ext] = (sp, final / sp.name)

real = os.replace
def step(src, dst):
    real(src, dst)
    if ver == "A" and Path(src) == mapping["glb"][0]:
        (root / "a_paused").touch()
        if not wait_for(root / "b_started", 15.0):
            raise TimeoutError("B did not start")
        if wait_for(root / "b_done", 1.5):
            (root / "b_finished_during_a").touch()

if ver == "B":
    (root / "b_started").touch()
with patch("os.replace", side_effect=step):
    asm.commit_staged_outputs(mapping, folder / "backup")
if ver == "B":
    (root / "b_done").touch()
""".strip() + "\n",
                encoding="utf-8",
            )

            def launch(ver: str) -> subprocess.Popen:
                tmp_dir = root / f"temp_{ver}"
                tmp_dir.mkdir(exist_ok=True)
                env = dict(os.environ, TEMP=str(tmp_dir), TMP=str(tmp_dir), TMPDIR=str(tmp_dir))
                return subprocess.Popen([sys.executable, str(worker_script), str(root), ver], env=env)

            pa = launch("A")
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline and not (root / "a_paused").exists():
                time.sleep(0.01)
            self.assertTrue((root / "a_paused").exists(), "Worker A did not reach pause point")

            pb = launch("B")
            rc_a = pa.wait(timeout=30)
            rc_b = pb.wait(timeout=30)
            self.assertEqual((rc_a, rc_b), (0, 0))
            self.assertFalse((root / "b_finished_during_a").exists(), "Worker B bypassed A's lock across separate TEMP dirs")

            final_state = {ext: (final / f"demo.{ext}").read_text(encoding="ascii") for ext in ("glb", "fbx", "png")}
            self.assertEqual(set(final_state.values()), {"B"}, f"Mixed final state across processes: {final_state}")
            # Destination folder itself must contain ONLY the 3 published files (lock stays in parent)
            self.assertEqual(sorted(p.name for p in final.iterdir()), ["demo.fbx", "demo.glb", "demo.png"])


class TestItems01_02_04BlenderEndToEnd(unittest.TestCase):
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

    def test_item01_rotation_preserves_40mm_gap_and_rejects_rotated_line(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            line_txt = "v 0.005 0.004 0.0\nv 0.006 0.004 0.0\nv 0.007 0.004 0.0\n"
            panel_txt = "v 0.045 0.004 0.0\nv 0.045 0.008 0.0\nv 0.045 0.004 0.003\nf 1 2 3\n"
            (root / "both.obj").write_text(panel_txt + line_txt + "f 4 5 6\n", encoding="ascii")
            (root / "line.obj").write_text(line_txt + "f 1 2 3\n", encoding="ascii")

            for deg in (0, 17, 30, 45):
                with self.subTest(case="mixed", deg=deg):
                    m = root / f"mixed_{deg}.json"
                    m.write_text(
                        json.dumps({
                            "name": "Demo",
                            "qa": {"max_parent_gap_m": 0.008},
                            "parts": [
                                {"id": "base", "size_m": [0.01, 0.01, 0.01], "location_m": [0, 0, 0.005], "rotation_deg": [0, 0, deg]},
                                {"id": "panel", "mesh": "both.obj", "parent": "base", "rotation_deg": [0, 0, deg]},
                            ],
                        }),
                        encoding="utf-8",
                    )
                    out = root / f"out_mixed_{deg}"
                    proc = self._run_asm(m, out)
                    self.assertEqual(proc.returncode, 2, proc.stdout[-600:])
                    rep = _strict_loads((out / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
                    self.assertEqual(rep["verdict"], "FAIL")
                    self.assertAlmostEqual(rep["contacts"][0]["mesh_gap_m"], 0.040, delta=1e-6)
                    self.assertFalse((out / "Models/Demo_Assembled.glb").exists())

            for deg in (0, 17):
                with self.subTest(case="line", deg=deg):
                    m = root / f"line_{deg}.json"
                    m.write_text(
                        json.dumps({"name": "Demo", "parts": [{"id": "wire", "mesh": "line.obj", "rotation_deg": [0, 0, deg]}]}),
                        encoding="utf-8",
                    )
                    out = root / f"out_line_{deg}"
                    proc = self._run_asm(m, out)
                    self.assertEqual(proc.returncode, 2, proc.stdout[-600:])
                    rep = _strict_loads((out / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
                    self.assertEqual(rep["verdict"], "FAIL")
                    self.assertTrue(any("degenerate_mesh" in f for f in rep["failures"]))

    def test_item02_report_save_failure_rolls_back_all_accepted_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            dest = root / "repeat"

            m_orig = root / "orig.json"
            m_orig.write_text(json.dumps({"name": "Demo", "parts": [{"id": "body", "size_m": [0.02, 0.03, 0.01]}]}), encoding="utf-8")
            p1 = self._run_asm(m_orig, dest)
            self.assertEqual(p1.returncode, 0, p1.stdout[-600:])

            targets = {
                "glb": dest / "Models/Demo_Assembled.glb",
                "fbx": dest / "Models/Demo_Assembled.fbx",
                "png": dest / "Preview/assembly_4view.png",
            }
            before = {k: fp.read_bytes() for k, fp in targets.items()}

            m_new = root / "new_90mm.json"
            m_new.write_text(json.dumps({"name": "Demo", "parts": [{"id": "body", "size_m": [0.09, 0.03, 0.01]}]}), encoding="utf-8")
            wrapper = root / "inject_report_fail.py"
            wrapper.write_text(
                """
import importlib.util, sys
from pathlib import Path
args = sys.argv[sys.argv.index("--") + 1:]
spec = importlib.util.spec_from_file_location("asm_under_test", args[0])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
sys.argv = sys.argv[:sys.argv.index("--") + 1] + args[1:]
orig = mod._asm_qa._replace_with_retry
fired = []
def fail_once(src, dst):
    if Path(dst).name == "assembly_qa_report.json" and not fired:
        fired.append(1)
        print("@@INJECTED@@", flush=True)
        raise OSError("synthetic failure saving the QA report")
    return orig(src, dst)
mod._asm_qa._replace_with_retry = fail_once
raise SystemExit(mod.main())
""".strip() + "\n",
                encoding="utf-8",
            )
            p2 = subprocess.run(
                [
                    self.blender_exe, "-b", "--factory-startup", "--python-exit-code", "1",
                    "-P", str(wrapper), "--", str(self.asm_script),
                    "--manifest", str(m_new), "--out-dir", str(dest), "--qa-res", "96", "--qa-samples", "1",
                ],
                capture_output=True, encoding="utf-8", errors="replace", timeout=120,
            )
            self.assertIn("@@INJECTED@@", p2.stdout)
            self.assertEqual(p2.returncode, 2, p2.stdout[-600:])
            rep = _strict_loads((dest / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["verdict"], "FAIL")
            self.assertEqual(rep["outputs"], {"glb": None, "fbx": None, "preview_sheet": None})
            for k, fp in targets.items():
                self.assertEqual(fp.read_bytes(), before[k], f"{k} was overwritten despite report save failure")
            self.assertEqual(list(dest.rglob("*.bak")), [])
            bounds = _inspect_glb_fbx_in_blender(self.blender_exe, root, [targets["glb"], targets["fbx"]])
            for fname in (targets["glb"].name, targets["fbx"].name):
                self.assertAlmostEqual(bounds[fname]["width_mm"], 20.0, delta=0.001)

    def test_item04_exported_vertex_bounds_match_effective_20mm_qa_width(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            (root / "with_outlier.obj").write_text(
                "v 0 0 0\nv 0.02 0 0\nv 0 0.03 0\nf 1 2 3\n"
                "v 1 0 0\nv 1.1 0 0\nv 1.2 0 0\nf 4 5 6\n",
                encoding="ascii",
            )
            m = root / "with_outlier.json"
            m.write_text(json.dumps({"name": "Demo", "parts": [{"id": "part", "mesh": "with_outlier.obj"}]}), encoding="utf-8")
            out = root / "out_outlier"
            proc = self._run_asm(m, out)
            self.assertEqual(proc.returncode, 0, proc.stdout[-600:])
            rep = _strict_loads((out / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["verdict"], "WARN")
            self.assertAlmostEqual(rep["dimensions_m"][0] * 1000.0, 20.0, delta=0.001)
            self.assertTrue(any("degenerate_triangles_excluded" in w for w in rep["warnings"]))

            glb_p = out / "Models/Demo_Assembled.glb"
            fbx_p = out / "Models/Demo_Assembled.fbx"
            bounds = _inspect_glb_fbx_in_blender(self.blender_exe, root, [glb_p, fbx_p])
            for fname in (glb_p.name, fbx_p.name):
                self.assertAlmostEqual(bounds[fname]["width_mm"], 20.0, delta=0.001, msg=bounds[fname])
                self.assertEqual(bounds[fname]["triangle_count"], 1, msg=bounds[fname])


if __name__ == "__main__":
    unittest.main()
