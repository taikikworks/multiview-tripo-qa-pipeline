"""Formal regression tests for v0.5.7 fixes (Items 01, 02, 03, 04)."""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from multiview_qa.part_split import plan_part_split
from multiview_qa.qa.assembly import (
    OutputCommitLockTimeoutError,
    RollbackIncompleteError,
    build_mesh_bvh,
    commit_staged_outputs,
    evaluate_part_contact,
    filter_positive_area_triangles,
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


def _build_mirrored_shared_mesh_glb() -> bytes:
    """Build a valid GLB with 2 nodes sharing a 10x20x30 mm box mesh, where RightBox has scale=[-1, 1, 1]."""
    hx, hy, hz = 0.005, 0.010, 0.015
    positions = [
        (-hx, -hy, -hz), (hx, -hy, -hz), (hx, hy, -hz), (-hx, hy, -hz),
        (-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz),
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

    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0, 1]}],
        "nodes": [
            {"name": "LeftBox", "mesh": 0, "translation": [0.0, 0.0, 0.0]},
            {"name": "RightBox", "mesh": 0, "translation": [0.100, 0.0, 0.0], "scale": [-1.0, 1.0, 1.0]},
        ],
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
                "min": [-hx, -hy, -hz],
                "max": [hx, hy, hz],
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


class TestItem01ZeroAreaTriangleContactFiltering(unittest.TestCase):
    def test_pure_python_positive_area_filter_blocks_fake_zero_area_bridge(self) -> None:
        # Base box face at X = +0.005 m
        base_verts = [
            (0.005, -0.005, 0.0),
            (0.005, 0.005, 0.0),
            (0.005, 0.005, 0.010),
            (0.005, -0.005, 0.010),
        ]
        base_tris = [(0, 1, 2), (0, 2, 3)]
        base_bvh = build_mesh_bvh(base_verts, base_tris, ignore_degenerate=True)

        # Panel: valid triangle at X = +0.045 m (40 mm away) + collinear triangle at X = 0.005..0.007 m touching base
        panel_verts = [
            (0.045, -0.005, 0.0),
            (0.045, 0.005, 0.0),
            (0.045, 0.0, 0.010),
            (0.005, 0.0, 0.005),
            (0.006, 0.0, 0.005),
            (0.007, 0.0, 0.005),
        ]
        panel_tris = [(0, 1, 2), (3, 4, 5)]

        pos_tris, deg_count = filter_positive_area_triangles(panel_verts, panel_tris)
        self.assertEqual(pos_tris, [(0, 1, 2)])
        self.assertEqual(deg_count, 1)

        # With ignore_degenerate=True, contact gap is exact 40 mm (FAIL)
        panel_bvh = build_mesh_bvh(panel_verts, panel_tris, ignore_degenerate=True)
        self.assertAlmostEqual(mesh_surface_distance(panel_bvh, base_bvh), 0.040, delta=1e-9)

        cres = evaluate_part_contact(
            part_id="panel",
            parent_id="base",
            child_bvh=panel_bvh,
            parent_bvh=base_bvh,
            child_aabb=((0.045, -0.005, 0.0), (0.045, 0.005, 0.010)),
            parent_aabb=((-0.005, -0.005, 0.0), (0.005, 0.005, 0.010)),
            max_parent_gap_m=0.008,
            max_part_overlap_ratio=0.35,
        )
        self.assertAlmostEqual(cres["contact"]["mesh_gap_m"], 0.040, delta=1e-6)
        self.assertTrue(any("floating_part:panel->base" in f for f in cres["failures"]))

        # Pure degenerate mesh raises when ignore_degenerate=True, while default stays collinear-compatible
        with self.assertRaisesRegex(ValueError, "0 triangles with positive area"):
            build_mesh_bvh(panel_verts[3:], [(0, 1, 2)], ignore_degenerate=True)
        col_bvh = build_mesh_bvh(panel_verts[3:], [(0, 1, 2)])
        self.assertAlmostEqual(mesh_surface_distance(col_bvh, base_bvh), 0.0, delta=1e-9)

    def test_blender_gap_with_collinear_bridge_rejected_at_40mm(self) -> None:
        blender_exe = _find_blender()
        if not blender_exe:
            self.skipTest("Blender executable not installed in this environment")

        argv = plan_part_split("fictional 14-inch laptop")["assembly_argv"]
        script = Path(argv[argv.index("-P") + 1]).resolve()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            panel_obj = root / "gap_with_line.obj"
            # Note Blender OBJ importer default axes: -Z forward, Y up -> write Y-up coordinates matching Z-up
            panel_obj.write_text(
                "\n".join([
                    "v 0.045 0.000 -0.005",
                    "v 0.045 0.000  0.005",
                    "v 0.045 0.010  0.000",
                    "v 0.005 0.005  0.000",
                    "v 0.006 0.005  0.000",
                    "v 0.007 0.005  0.000",
                    "f 1 2 3",
                    "f 4 5 6",
                ]) + "\n",
                encoding="utf-8",
            )
            manifest = root / "gap_with_line.json"
            manifest.write_text(
                json.dumps({
                    "name": "GapWithLine",
                    "parts": [
                        {"id": "base", "generator": "procedural_box", "size_m": [0.010, 0.010, 0.010], "location_m": [0.0, 0.0, 0.005]},
                        {"id": "panel", "parent": "base", "mesh": panel_obj.name},
                    ],
                    "qa": {"max_parent_gap_m": 0.008},
                }),
                encoding="utf-8",
            )
            out_dir = root / "out"
            proc = subprocess.run(
                [
                    blender_exe, "-b", "--factory-startup", "--python-exit-code", "1",
                    "-P", str(script), "--", "--manifest", str(manifest), "--out-dir", str(out_dir),
                    "--qa-res", "96", "--qa-samples", "1",
                ],
                capture_output=True, encoding="utf-8", errors="replace", timeout=120,
            )
            self.assertEqual(proc.returncode, 2, proc.stdout[-800:])
            rep = _strict_loads((out_dir / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["verdict"], "FAIL")
            self.assertEqual(len(rep["contacts"]), 1)
            self.assertAlmostEqual(rep["contacts"][0]["mesh_gap_m"], 0.040, delta=1e-6)
            self.assertTrue(any("degenerate_triangles_excluded" in w for w in rep["warnings"]))
            self.assertFalse((out_dir / "Models/GapWithLine_Assembled.glb").exists())


class TestItem02RollbackFailurePreservesBackup(unittest.TestCase):
    def test_failed_rollback_preserves_unrecovered_backup_and_reports_incomplete_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            out = root / "out"
            stage = root / "stage"
            backup = root / "backup"
            out.mkdir()
            stage.mkdir()

            f_glb = out / "Model.glb"
            f_fbx = out / "Model.fbx"
            f_png = out / "Preview.png"
            for fp in (f_glb, f_fbx, f_png):
                fp.write_bytes(b"A")

            s_glb = stage / "Model.glb"
            s_fbx = stage / "Model.fbx"
            s_png = stage / "Preview.png"
            for sp in (s_glb, s_fbx, s_png):
                sp.write_bytes(b"B")

            real_replace = os.replace
            real_copy2 = shutil.copy2

            def intercept_replace(src, dst):
                if Path(src) == s_fbx:
                    raise OSError("simulated failure while publishing FBX")
                if Path(src).parent == backup and Path(dst) == f_glb:
                    raise OSError("simulated failure restoring GLB by replacement")
                return real_replace(src, dst)

            def intercept_copy2(src, dst, *a, **kw):
                if Path(src).parent == backup and Path(dst) == f_glb:
                    raise OSError("simulated failure restoring GLB by copy")
                return real_copy2(src, dst, *a, **kw)

            with mock.patch("os.replace", side_effect=intercept_replace), mock.patch(
                "shutil.copy2", side_effect=intercept_copy2
            ):
                with self.assertRaises(RollbackIncompleteError) as ctx:
                    commit_staged_outputs(
                        {"glb": (s_glb, f_glb), "fbx": (s_fbx, f_fbx), "preview_sheet": (s_png, f_png)},
                        backup_dir=backup,
                    )

            err = ctx.exception
            self.assertIn("simulated failure while publishing FBX", str(err))
            self.assertIn("glb", str(err))
            self.assertEqual(err.preserved_backup_dir, backup)
            self.assertEqual(len(err.rollback_failures), 1)
            self.assertEqual(err.rollback_failures[0]["key"], "glb")
            # Backup of unrecovered old GLB is preserved with exact original bytes "A",
            # while unreplaced fbx & preview_sheet were never modified and their backups cleaned up
            self.assertEqual([p.name for p in backup.glob("*")], ["glb.bak"])
            self.assertEqual((backup / "glb.bak").read_bytes(), b"A")
            self.assertEqual(f_fbx.read_bytes(), b"A")
            self.assertEqual(f_png.read_bytes(), b"A")


class TestItem03ConcurrentPublishSerialization(unittest.TestCase):
    def test_overlapping_commits_serialize_to_single_complete_version(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            names = {"glb": "Model.glb", "fbx": "Model.fbx", "preview_sheet": "Preview.png"}

            def make_version(ver: str) -> dict[str, tuple[Path, Path]]:
                d = root / ver
                d.mkdir()
                m: dict[str, tuple[Path, Path]] = {}
                for k, fname in names.items():
                    sp = d / fname
                    sp.write_text(ver, encoding="ascii")
                    m[k] = (sp, root / fname)
                return m

            a = make_version("A")
            b = make_version("B")
            real_replace = os.replace
            paused = threading.Event()
            resume = threading.Event()

            def intercept(src, dst):
                real_replace(src, dst)
                if Path(src) == a["glb"][0]:
                    paused.set()
                    resume.wait(timeout=10.0)

            def publish(ver: str, files: dict[str, tuple[Path, Path]]) -> str:
                commit_staged_outputs(files, root / ver / "backup")
                return "ok"

            with mock.patch("os.replace", side_effect=intercept), concurrent.futures.ThreadPoolExecutor(
                max_workers=2
            ) as pool:
                fa = pool.submit(publish, "A", a)
                self.assertTrue(paused.wait(timeout=5.0))
                fb = pool.submit(publish, "B", b)
                try:
                    # B must remain blocked on destination lock while A holds it
                    done, _ = concurrent.futures.wait([fb], timeout=0.4)
                    self.assertEqual(done, set(), "Concurrent commit B should wait for A's lock")
                finally:
                    resume.set()
                self.assertEqual(fa.result(timeout=10.0), "ok")
                self.assertEqual(fb.result(timeout=10.0), "ok")

            final = {k: (root / fname).read_text(encoding="ascii") for k, fname in names.items()}
            self.assertEqual(set(final.values()), {"B"}, f"Mixed final state detected: {final}")

    def test_output_commit_lock_timeout_and_no_destination_pollution(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td).resolve() / "clean_dest"
            dest.mkdir()
            held = threading.Event()
            release = threading.Event()

            def holder() -> None:
                with output_commit_lock(dest, timeout=5.0):
                    held.set()
                    release.wait(timeout=5.0)

            t = threading.Thread(target=holder)
            t.start()
            try:
                self.assertTrue(held.wait(timeout=3.0))
                with self.assertRaises(OutputCommitLockTimeoutError):
                    with output_commit_lock(dest, timeout=0.1):
                        pass
            finally:
                release.set()
                t.join(timeout=5.0)

            # Lock file lives outside dest so destination directory stays completely clean
            self.assertEqual(list(dest.iterdir()), [])


class TestItem04MirroredMeshOutwardNormals(unittest.TestCase):
    def test_mirrored_shared_mesh_keeps_outward_normals_in_glb_and_fbx(self) -> None:
        blender_exe = _find_blender()
        if not blender_exe:
            self.skipTest("Blender executable not installed in this environment")

        argv = plan_part_split("fictional 14-inch laptop")["assembly_argv"]
        script = Path(argv[argv.index("-P") + 1]).resolve()

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            glb_in = root / "pair_mirror.glb"
            glb_in.write_bytes(_build_mirrored_shared_mesh_glb())
            manifest = root / "pair_mirror.json"
            manifest.write_text(
                json.dumps({"name": "PairMirror", "parts": [{"id": "pair", "mesh": glb_in.name}]}),
                encoding="utf-8",
            )
            out_dir = root / "out"
            proc = subprocess.run(
                [
                    blender_exe, "-b", "--factory-startup", "--python-exit-code", "1",
                    "-P", str(script), "--", "--manifest", str(manifest), "--out-dir", str(out_dir),
                    "--qa-res", "96", "--qa-samples", "1",
                ],
                capture_output=True, encoding="utf-8", errors="replace", timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout[-800:])
            rep = _strict_loads((out_dir / "Preview/assembly_qa_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["verdict"], "PASS")
            self.assertAlmostEqual(rep["dimensions_m"][0] * 1000.0, 110.0, delta=0.01)

            # Verify outward-facing triangle winding in BOTH exported GLB and FBX inside Blender
            inspect_py = root / "inspect_winding.py"
            inspect_py.write_text(
                """
import json, sys, bpy
from pathlib import Path
from mathutils import Vector

def audit(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if path.suffix.lower() == ".glb":
        bpy.ops.import_scene.gltf(filepath=str(path))
    else:
        bpy.ops.import_scene.fbx(filepath=str(path))
    bpy.context.view_layer.update()
    tris_by_side = {"left": [], "right": []}
    for ob in bpy.context.scene.objects:
        if ob.type != "MESH":
            continue
        ob.data.calc_loop_triangles()
        mw = ob.matrix_world
        for lt in ob.data.loop_triangles:
            pts = [mw @ ob.data.vertices[i].co for i in lt.vertices]
            cx = (pts[0].x + pts[1].x + pts[2].x) / 3.0
            tris_by_side["left" if cx < 0.05 else "right"].append(pts)
    res = {}
    for side, tris in tris_by_side.items():
        verts = [p for tri in tris for p in tri]
        center = sum(verts, Vector((0, 0, 0))) / len(verts)
        inward = 0
        for p0, p1, p2 in tris:
            n = (p1 - p0).cross(p2 - p0)
            c = (p0 + p1 + p2) / 3.0
            if n.dot(c - center) < 0.0:
                inward += 1
        res[side] = {
            "count": len(tris),
            "inward": inward,
            "min_x_mm": min(p.x for p in verts) * 1000.0,
            "max_x_mm": max(p.x for p in verts) * 1000.0,
        }
    return res

paths = [Path(p) for p in sys.argv[sys.argv.index("--") + 1:]]
print("@@WINDING@@" + json.dumps({p.name: audit(p) for p in paths}))
""".strip() + "\n",
                encoding="utf-8",
            )
            glb_out = out_dir / "Models/PairMirror_Assembled.glb"
            fbx_out = out_dir / "Models/PairMirror_Assembled.fbx"
            chk = subprocess.run(
                [
                    blender_exe, "-b", "--factory-startup", "--python-exit-code", "1",
                    "-P", str(inspect_py), "--", str(glb_out), str(fbx_out),
                ],
                capture_output=True, encoding="utf-8", errors="replace", timeout=120,
            )
            self.assertEqual(chk.returncode, 0, chk.stdout[-800:])
            marker = [ln for ln in chk.stdout.splitlines() if ln.startswith("@@WINDING@@")][-1]
            data = json.loads(marker.split("@@WINDING@@", 1)[1])
            for fname in (glb_out.name, fbx_out.name):
                self.assertEqual(data[fname]["left"]["count"], 12)
                self.assertEqual(data[fname]["right"]["count"], 12)
                self.assertEqual(data[fname]["left"]["inward"], 0, data[fname])
                self.assertEqual(data[fname]["right"]["inward"], 0, data[fname])
                width_mm = data[fname]["right"]["max_x_mm"] - data[fname]["left"]["min_x_mm"]
                self.assertAlmostEqual(width_mm, 110.0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
