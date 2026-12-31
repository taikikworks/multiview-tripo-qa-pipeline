"""Formal regression tests for v0.5.4 fixes (Items 01, 02, 03)."""

from __future__ import annotations

import json
import math
import multiprocessing as mp
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from multiview_qa.part_split import load_part_split_manifest
from multiview_qa.qa.assembly import (
    build_mesh_bvh,
    evaluate_part_contact,
    mesh_surface_distance,
    triangle_triangle_dist_sq,
    validate_manifest_parts,
)
from multiview_qa.qa.gate import (
    ConcurrentStateModificationError,
    CorruptedStateError,
    GateSession,
    StateLockTimeoutError,
    state_file_lock,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _votes_fail_b() -> dict:
    return {
        "blind_reports": [{"agent": a, "verdict": "FAIL" if a == "B" else "PASS"} for a in ("A", "B", "C")],
        "reference_report": {"verdict": "PASS"},
    }


def _mp_worker_ordered(state_path_str: str, conn) -> None:
    with conn:
        try:
            sess = GateSession(Path(state_path_str), "mp_demo")
            conn.send("ready")
            task = conn.recv()
            if task is not None:
                res = sess.evaluate_and_record_phase3(
                    **_votes_fail_b(),
                    attempt_num=1,
                    credits_delta=60,
                    task_id=task,
                    next_attempt_estimated_credits=10,
                )
                conn.send(res["status"])
        except Exception as exc:
            conn.send(f"ERROR:{exc!r}")


def _mp_worker_concurrent(state_path_str: str, task_id: str, start_event, out_queue) -> None:
    try:
        sess = GateSession(Path(state_path_str), "mp_stress")
        start_event.wait(timeout=15.0)
        res = sess.record_evaluation({"status": "RETRY"}, credits_delta=10, task_id=task_id)
        out_queue.put(("ok", task_id, res["status"]))
    except Exception as exc:
        out_queue.put(("err", task_id, repr(exc)))


def _make_rotated_box_mesh(
    size_xyz: tuple[float, float, float],
    center_xyz: tuple[float, float, float],
    rot_z_deg: float,
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]], tuple[tuple[float, float, float], tuple[float, float, float]]]:
    hx, hy, hz = size_xyz[0] * 0.5, size_xyz[1] * 0.5, size_xyz[2] * 0.5
    rad = math.radians(rot_z_deg)
    c, s = math.cos(rad), math.sin(rad)
    cx, cy, cz = center_xyz
    local_corners = [
        (-hx, -hy, -hz),
        (hx, -hy, -hz),
        (hx, hy, -hz),
        (-hx, hy, -hz),
        (-hx, -hy, hz),
        (hx, -hy, hz),
        (hx, hy, hz),
        (-hx, hy, hz),
    ]
    verts = [(cx + c * x - s * y, cy + s * x + c * y, cz + z) for (x, y, z) in local_corners]
    tris = [
        (0, 2, 1), (0, 3, 2),  # bottom
        (4, 5, 6), (4, 6, 7),  # top
        (0, 1, 5), (0, 5, 4),  # -Y
        (2, 3, 7), (2, 7, 6),  # +Y
        (1, 2, 6), (1, 6, 5),  # +X
        (3, 0, 4), (3, 4, 7),  # -X
    ]
    aabb = (
        (min(v[0] for v in verts), min(v[1] for v in verts), min(v[2] for v in verts)),
        (max(v[0] for v in verts), max(v[1] for v in verts), max(v[2] for v in verts)),
    )
    return verts, tris, aabb


class TestItem01GateSessionConcurrencyAndLocking(unittest.TestCase):
    def test_overlapping_snapshots_match_serial_and_preserve_human_and_stricter_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()

            # 1. Two pre-opened snapshots produce identical result to serial order
            p = base / "overlap.json"
            s1 = GateSession(p, "demo", max_credits=110)
            s2 = GateSession(p, "demo")

            r_a = s1.evaluate_and_record_phase3(
                **_votes_fail_b(), attempt_num=1, credits_delta=60, task_id="A", next_attempt_estimated_credits=10
            )
            self.assertEqual(r_a["status"], "RETRY")
            # s2.remaining_budget() & can_afford() reflect s1's write immediately
            self.assertEqual(s2.remaining_budget(), 50.0)
            can_60, _ = s2.can_afford(60.0)
            self.assertFalse(can_60)

            r_b = s2.evaluate_and_record_phase3(
                **_votes_fail_b(), attempt_num=1, credits_delta=60, task_id="B", next_attempt_estimated_credits=10
            )
            self.assertEqual(r_b["status"], "BUDGET_EXCEEDED")
            self.assertTrue(r_b["do_not_regenerate_asset"])
            saved = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(saved["credits_spent"], 120.0)
            self.assertEqual(sorted(saved["accounted_task_ids"]), ["A", "B"])
            self.assertEqual(len(saved["history"]), 2)

            # 2. Duplicate replay from stale handle stays 120 (no double-count)
            s1.evaluate_and_record_phase3(
                **_votes_fail_b(), attempt_num=1, credits_delta=60, task_id="A", next_attempt_estimated_credits=10
            )
            saved_after_dup = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(saved_after_dup["credits_spent"], 120.0)
            self.assertEqual(sorted(saved_after_dup["accounted_task_ids"]), ["A", "B"])

            # 3. Stale reviewer recording human decision does NOT wipe prior charges/history
            p_human = base / "human.json"
            h_writer = GateSession(p_human, "demo", max_credits=110)
            h_reviewer = GateSession(p_human, "demo")
            h_writer.evaluate_and_record_phase3(
                **_votes_fail_b(), attempt_num=1, credits_delta=60, task_id="A", next_attempt_estimated_credits=10
            )
            h_reviewer.record_human_decision(approved=False, reviewer="rev", note="hold")
            st_h = json.loads(p_human.read_text(encoding="utf-8"))
            self.assertEqual(
                (st_h["credits_spent"], st_h["accounted_task_ids"], len(st_h["history"]), len(st_h["human_decisions"])),
                (60.0, ["A"], 1, 1),
            )

            # 4. Direct record_evaluation from stale handle preserves stricter cap (90) and never rewinds spend
            p_cap = base / "cap.json"
            c1 = GateSession(p_cap, "demo", max_credits=110)
            c2 = GateSession(p_cap, "demo")
            GateSession(p_cap, "demo", max_credits=90)
            c1.record_evaluation({"status": "RETRY"}, credits_delta=30, task_id="T1")
            c2.record_evaluation({"status": "RETRY"}, credits_delta=5, task_id="T2", base_spent_override=0.0)
            st_c = json.loads(p_cap.read_text(encoding="utf-8"))
            self.assertEqual(st_c["max_credits"], 90.0)
            self.assertEqual(st_c["credits_spent"], 35.0)
            self.assertEqual(sorted(st_c["accounted_task_ids"]), ["T1", "T2"])

            # 5. Direct save() on stale snapshot raises ConcurrentStateModificationError
            p_save = base / "direct_save.json"
            d1 = GateSession(p_save, "demo", max_credits=110)
            d2 = GateSession(p_save, "demo")
            d1.record_evaluation({"status": "RETRY"}, credits_delta=20, task_id="X")
            with self.assertRaises(ConcurrentStateModificationError):
                d2.save()
            self.assertEqual(json.loads(p_save.read_text(encoding="utf-8"))["credits_spent"], 20.0)

    def test_independent_processes_and_synchronized_concurrent_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()

            # 1. Two independent OS processes open before either writes (ordered stale-read repro)
            p_mp = base / "mp_ordered.json"
            GateSession(p_mp, "mp_demo", max_credits=110)
            ctx = mp.get_context("spawn")
            children = []
            try:
                for _ in range(2):
                    parent_conn, child_conn = ctx.Pipe()
                    proc = ctx.Process(target=_mp_worker_ordered, args=(str(p_mp), child_conn))
                    proc.start()
                    child_conn.close()
                    children.append((proc, parent_conn))
                for _, conn in children:
                    self.assertTrue(conn.poll(25))
                    self.assertEqual(conn.recv(), "ready")
                outcomes = []
                for (_, conn), tid in zip(children, ("A", "B")):
                    conn.send(tid)
                    self.assertTrue(conn.poll(25))
                    outcomes.append(conn.recv())
                self.assertEqual(outcomes, ["RETRY", "BUDGET_EXCEEDED"])
            finally:
                for proc, conn in children:
                    conn.close()
                    proc.join(5)
                    if proc.is_alive():
                        proc.terminate()
                        proc.join(5)

            st_mp = json.loads(p_mp.read_text(encoding="utf-8"))
            self.assertEqual(st_mp["credits_spent"], 120.0)
            self.assertEqual(sorted(st_mp["accounted_task_ids"]), ["A", "B"])
            self.assertEqual(len(st_mp["history"]), 2)

            # 2. Synchronized multi-thread concurrent writes (8 threads start simultaneously via Barrier)
            p_thr = base / "threads.json"
            GateSession(p_thr, "thr", max_credits=500)
            n_threads = 8
            barrier = threading.Barrier(n_threads)
            errors: list[Exception] = []

            def thr_worker(idx: int) -> None:
                try:
                    sess = GateSession(p_thr, "thr")
                    barrier.wait(timeout=10.0)
                    sess.record_evaluation({"status": "RETRY"}, credits_delta=15, task_id=f"T{idx}")
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=thr_worker, args=(i,)) for i in range(n_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=20.0)
                self.assertFalse(t.is_alive(), "Thread deadlocked")
            self.assertEqual(errors, [])
            st_thr = json.loads(p_thr.read_text(encoding="utf-8"))
            self.assertEqual(st_thr["credits_spent"], float(n_threads * 15))
            self.assertEqual(len(st_thr["accounted_task_ids"]), n_threads)
            self.assertEqual(len(st_thr["history"]), n_threads)
            self.assertEqual(list(base.glob("*.tmp")), [])

            # 3. Synchronized multi-process concurrent writes (4 processes start simultaneously via mp.Event)
            p_proc = base / "procs.json"
            GateSession(p_proc, "mp_stress", max_credits=500)
            n_procs = 4
            ev = ctx.Event()
            q = ctx.Queue()
            procs = [ctx.Process(target=_mp_worker_concurrent, args=(str(p_proc), f"P{i}", ev, q)) for i in range(n_procs)]
            for pr in procs:
                pr.start()
            ev.set()
            results = [q.get(timeout=25.0) for _ in range(n_procs)]
            for pr in procs:
                pr.join(timeout=10.0)
                self.assertFalse(pr.is_alive())
            self.assertTrue(all(r[0] == "ok" for r in results), results)
            st_p = json.loads(p_proc.read_text(encoding="utf-8"))
            self.assertEqual(st_p["credits_spent"], float(n_procs * 10))
            self.assertEqual(len(st_p["accounted_task_ids"]), n_procs)
            self.assertEqual(len(st_p["history"]), n_procs)
            self.assertEqual(list(base.glob("*.tmp")), [])

    def test_lock_timeout_and_corrupted_state_preserve_original_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            p = base / "locked.json"
            sess = GateSession(p, "demo", max_credits=110)
            sess.record_evaluation({"status": "RETRY"}, credits_delta=40, task_id="T0")
            before = p.read_bytes()

            # Holding lock on a thread causes another thread with short timeout to fail cleanly
            acquired = threading.Event()
            release = threading.Event()

            def holder() -> None:
                with state_file_lock(p, timeout=5.0):
                    acquired.set()
                    release.wait(timeout=5.0)

            t = threading.Thread(target=holder)
            t.start()
            try:
                self.assertTrue(acquired.wait(timeout=5.0))
                contender = GateSession.__new__(GateSession)
                contender.state_path = p.resolve()
                contender.asset_name = "demo"
                contender.lock_timeout = 0.08
                contender.budget_conflict_note = None
                contender._state_fingerprint = None
                contender.data = {}
                with self.assertRaises(StateLockTimeoutError):
                    contender.record_evaluation({"status": "RETRY"}, credits_delta=20, task_id="T1")
            finally:
                release.set()
                t.join(timeout=5.0)

            self.assertEqual(p.read_bytes(), before)

            # Corrupted state still rejected byte-for-byte
            bad_p = base / "bad.json"
            bad_p.write_text(json.dumps({"asset_name": "x", "max_credits": 110}), encoding="utf-8")
            bad_before = bad_p.read_bytes()
            with self.assertRaises(CorruptedStateError):
                GateSession(bad_p, "x", max_credits=90)
            self.assertEqual(bad_p.read_bytes(), bad_before)


class TestItem02ExactMeshSurfaceGap(unittest.TestCase):
    def test_rotated_45deg_boxes_79_80_81_mm_with_overlapping_aabbs(self) -> None:
        size = (0.025, 0.010, 0.010)
        base_v, base_t, base_bb = _make_rotated_box_mesh(size, (0.0, 0.0, 0.005), 45.0)
        base_bvh = build_mesh_bvh(base_v, base_t)

        for gap_mm, expect_fail in ((7.9, False), (8.0, False), (8.1, True)):
            shift = (0.010 + gap_mm / 1000.0) / math.sqrt(2.0)
            child_v, child_t, child_bb = _make_rotated_box_mesh(size, (-shift, shift, 0.005), 45.0)
            child_bvh = build_mesh_bvh(child_v, child_t)

            res = evaluate_part_contact(
                part_id="child",
                parent_id="base",
                child_bvh=child_bvh,
                parent_bvh=base_bvh,
                child_aabb=child_bb,
                parent_aabb=base_bb,
                max_parent_gap_m=0.008,
                max_part_overlap_ratio=0.35,
            )
            contact = res["contact"]
            # AABBs overlap (aabb_gap_m == 0.0), yet exact mesh distance matches design gap!
            self.assertEqual(contact["aabb_gap_m"], 0.0)
            self.assertAlmostEqual(contact["mesh_gap_m"] * 1000.0, gap_mm, delta=0.0005)
            self.assertEqual(contact["gap_m"], contact["mesh_gap_m"])
            if expect_fail:
                self.assertEqual(len(res["failures"]), 1)
                self.assertIn("child", res["failures"][0])
                self.assertIn("base", res["failures"][0])
            else:
                self.assertEqual(res["failures"], [])

    def test_intersecting_faces_skew_edges_and_unmeasurable_meshes(self) -> None:
        # 1. Two non-coplanar triangles piercing each other in an X (no vertex inside either, edges separated)
        tri_x1 = ((-1.0, 0.0, -1.0), (1.0, 0.0, -1.0), (0.0, 0.0, 1.0))
        tri_x2 = ((0.0, -1.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 2.0))
        self.assertEqual(triangle_triangle_dist_sq(tri_x1, tri_x2), 0.0)
        bvh_x1 = build_mesh_bvh(list(tri_x1), [(0, 1, 2)])
        bvh_x2 = build_mesh_bvh(list(tri_x2), [(0, 1, 2)])
        self.assertEqual(mesh_surface_distance(bvh_x1, bvh_x2), 0.0)

        # 2. Skew edges as unique closest points:
        #    Edge A lies on z=0 along X: (-1,0,0)-(1,0,0) with apex at (0,-1,-1)
        #    Edge B lies on z=0.05 along Y: (0,-1,0.05)-(0,1,0.05) with apex at (1,0,1.05)
        #    Closest points are (0,0,0) and (0,0,0.05) -> exact distance = 0.05 m (all vertices are > 1.0 m away!)
        tri_s1 = ((-1.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, -1.0, -1.0))
        tri_s2 = ((0.0, -1.0, 0.05), (0.0, 1.0, 0.05), (1.0, 0.0, 1.05))
        d_skew = math.sqrt(triangle_triangle_dist_sq(tri_s1, tri_s2))
        self.assertAlmostEqual(d_skew, 0.05, places=9)
        self.assertAlmostEqual(
            mesh_surface_distance(build_mesh_bvh(list(tri_s1), [(0, 1, 2)]), build_mesh_bvh(list(tri_s2), [(0, 1, 2)])),
            0.05,
            places=9,
        )

        # 3. Empty or non-finite meshes are rejected (never treated as 0 distance)
        with self.assertRaises(ValueError):
            build_mesh_bvh([], [])
        with self.assertRaises(ValueError):
            build_mesh_bvh([(0.0, float("nan"), 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)], [(0, 1, 2)])


class TestItem03ParentPartIdValidation(unittest.TestCase):
    def test_validate_manifest_parts_and_loader_parity(self) -> None:
        laptop = load_part_split_manifest("laptop_assembly")
        self.assertTrue(validate_manifest_parts(laptop)["ok"])
        self.assertEqual(validate_manifest_parts(laptop)["expected_contact_count"], 4)

        # Child declared before parent is valid
        reversed_laptop = dict(laptop, parts=list(reversed(laptop["parts"])))
        chk_rev = validate_manifest_parts(reversed_laptop)
        self.assertTrue(chk_rev["ok"])
        self.assertEqual(chk_rev["expected_contact_count"], 4)

        # Weapon manifest: 4 parts, 3 contacts
        weapon = load_part_split_manifest("weapon_assembly")
        self.assertEqual(validate_manifest_parts(weapon)["expected_contact_count"], 3)

        # Undefined parent fails naming both child & missing parent ID
        typo_doc = json.loads(json.dumps(laptop))
        for p in typo_doc["parts"]:
            if p["id"] == "display_lid":
                p["parent"] = "hinge_typo"
        chk_typo = validate_manifest_parts(typo_doc)
        self.assertFalse(chk_typo["ok"])
        joined = " | ".join(chk_typo["errors"])
        self.assertIn("display_lid", joined)
        self.assertIn("hinge_typo", joined)

        # load_part_split_manifest raises ValueError on undefined parent too
        with tempfile.TemporaryDirectory() as td:
            bad_yaml = Path(td) / "bad_parent.yaml"
            bad_yaml.write_text(json.dumps(typo_doc), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "display_lid.*hinge_typo"):
                load_part_split_manifest(bad_yaml)

        # Duplicate ID, empty ID, self-reference rejected; parentless root allowed
        self.assertFalse(validate_manifest_parts({"parts": [{"id": "a"}, {"id": "a"}]})["ok"])
        self.assertFalse(validate_manifest_parts({"parts": [{"id": ""}]})["ok"])
        self.assertFalse(validate_manifest_parts({"parts": [{"id": "a", "parent": "a"}]})["ok"])
        root_only = validate_manifest_parts({"parts": [{"id": "root", "parent": None}, {"id": "root2"}]})
        self.assertTrue(root_only["ok"])
        self.assertEqual(root_only["expected_contact_count"], 0)


if __name__ == "__main__":
    unittest.main()
