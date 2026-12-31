"""Unified CLI for multiview-tripo-qa-pipeline (`multiview-qa`).

Commands:
  multiview-qa inspect <model.glb|fbx|obj> --preset unity [--html-out report.html]
  multiview-qa compare <high.glb|obj> <low.glb|obj> [--max-p95-pct 1.5]
  multiview-qa check-views <views_dir> [--preset humanoid] [--no-symmetry]
  multiview-qa check-textures <textures_dir> [--expected-res 2048]
  multiview-qa risk "<subject>" [--category ...]
  multiview-qa report --name MyAsset --mesh-qa mesh.json --out report.html
  multiview-qa benchmark-synthetic
  multiview-qa presets
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from multiview_qa.benchmarks.synthetic_fault_benchmark import run_synthetic_fault_benchmark
from multiview_qa.config import list_presets
from multiview_qa.part_split import list_part_split_manifests, plan_part_split
from multiview_qa.providers import list_providers
from multiview_qa.qa.compare import compare_meshes
from multiview_qa.qa.mesh import inspect_mesh
from multiview_qa.qa.multiview import evaluate_multiview_dir
from multiview_qa.qa.texture import inspect_texture_dir
from multiview_qa.reports.html_report import generate_html_report
from multiview_qa.risk import assess_risk


def _write_json(path: str | None, data: dict[str, Any]) -> None:
    if path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def cmd_inspect(args: argparse.Namespace) -> int:
    res = inspect_mesh(
        Path(args.model),
        preset=args.preset,
        blender_exe=args.blender,
        prefer_blender=args.prefer_blender,
    )
    _write_json(args.json_out, res)
    if args.html_out:
        model_p = Path(args.model)
        glb_file = model_p if model_p.suffix.lower() == ".glb" else None
        generate_html_report(
            Path(args.html_out),
            asset_name=model_p.stem,
            mesh_report=res,
            glb_file_path=glb_file,
        )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if res["verdict"] == "FAIL" and not args.no_fail:
        return 2
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    res = compare_meshes(
        Path(args.reference),
        Path(args.candidate),
        max_p95_pct=args.max_p95_pct,
        min_silhouette_iou=args.min_iou,
    )
    _write_json(args.json_out, res)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if res["verdict"] == "FAIL" and not args.no_fail:
        return 2
    return 0


def cmd_check_views(args: argparse.Namespace) -> int:
    sym = False if args.no_symmetry else (True if args.symmetry else None)
    res = evaluate_multiview_dir(Path(args.input_dir), preset=args.preset, bilateral_symmetry=sym)
    _write_json(args.json_out, res)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if res["verdict"] == "FAIL" and not args.no_fail:
        return 2
    return 0


def cmd_check_textures(args: argparse.Namespace) -> int:
    res = inspect_texture_dir(Path(args.textures_dir), expected_res=args.expected_res)
    _write_json(args.json_out, res)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if res["verdict"] == "FAIL" and not args.no_fail:
        return 2
    return 0


def cmd_risk(args: argparse.Namespace) -> int:
    res = assess_risk(args.subject, category=args.category)
    _write_json(args.json_out, res)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    def _load(p: str | None) -> dict[str, Any] | None:
        return json.loads(Path(p).read_text(encoding="utf-8")) if p else None

    previews: dict[str, Path] = {}
    if args.preview_dir:
        pdir = Path(args.preview_dir)
        for img in sorted(pdir.glob("*.png")) + sorted(pdir.glob("*.jpg")):
            previews[img.stem] = img

    glb_file = None
    glb_rel = args.glb_path
    if args.glb_path:
        cand_glb = Path(args.glb_path)
        if cand_glb.is_file():
            glb_file = cand_glb
            glb_rel = None

    out = generate_html_report(
        Path(args.out),
        asset_name=args.name,
        mesh_report=_load(args.mesh_qa),
        multiview_report=_load(args.multiview_qa),
        reimport_report=_load(args.reimport_qa),
        gate_session=_load(args.gate_state),
        preview_images=previews or None,
        glb_relative_path=glb_rel,
        glb_file_path=glb_file,
    )
    print(f"HTML QA report generated: {out}")
    return 0


def cmd_benchmark_synthetic(args: argparse.Namespace) -> int:
    res = run_synthetic_fault_benchmark()
    _write_json(args.json_out, res)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res["summary"]["f1_score"] >= 0.99 else 2


def cmd_presets(_args: argparse.Namespace) -> int:
    print(json.dumps({"presets": list_presets(), "part_split_manifests": list_part_split_manifests()}, indent=2))
    return 0


def cmd_plan_parts(args: argparse.Namespace) -> int:
    res = plan_part_split(args.subject, category=args.category)
    _write_json(args.json_out, res)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


def cmd_providers(_args: argparse.Namespace) -> int:
    print(json.dumps({"providers": list_providers()}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="multiview-qa", description="Quantitative 3D Asset & Multi-View QA CLI")
    sub = ap.add_subparsers(dest="command", required=True)

    p_ins = sub.add_parser("inspect", help="Inspect a 3D model (.glb/.obj/.fbx) against a preset")
    p_ins.add_argument("model", help="Path to 3D model file")
    p_ins.add_argument("--preset", default="unity", help="Preset name or path to YAML (default: unity)")
    p_ins.add_argument("--blender", help="Optional Blender executable path for bmesh/FBX inspection")
    p_ins.add_argument("--prefer-blender", action="store_true", help="Force Blender bmesh backend when available")
    p_ins.add_argument("--json-out", help="Write JSON report to path")
    p_ins.add_argument("--html-out", help="Write standalone HTML QA report to path")
    p_ins.add_argument("--no-fail", action="store_true", help="Always exit 0 even on FAIL")
    p_ins.set_defaults(func=cmd_inspect)

    p_cmp = sub.add_parser("compare", help="Compare high-poly reference vs decimated/LOD candidate mesh")
    p_cmp.add_argument("reference", help="Reference .glb/.obj path")
    p_cmp.add_argument("candidate", help="Candidate/LOD .glb/.obj path")
    p_cmp.add_argument("--max-p95-pct", type=float, default=1.5, help="Max 95th-percentile deviation %% of diagonal")
    p_cmp.add_argument("--min-iou", type=float, default=0.90, help="Minimum 3-axis silhouette IoU")
    p_cmp.add_argument("--json-out", help="Write JSON report to path")
    p_cmp.add_argument("--no-fail", action="store_true", help="Always exit 0 even on FAIL")
    p_cmp.set_defaults(func=cmd_compare)

    p_mv = sub.add_parser("check-views", help="Run quantitative QA on orthographic multi-view images")
    p_mv.add_argument("input_dir", help="Directory containing 01_front..06_bottom or front..bottom images")
    p_mv.add_argument("--preset", default="humanoid", help="Preset name or YAML path")
    p_mv.add_argument("--symmetry", action="store_true", help="Force bilateral symmetry Mirror IoU check")
    p_mv.add_argument("--no-symmetry", action="store_true", help="Disable bilateral symmetry Mirror IoU check")
    p_mv.add_argument("--json-out", help="Write JSON report to path")
    p_mv.add_argument("--no-fail", action="store_true", help="Always exit 0 even on FAIL")
    p_mv.set_defaults(func=cmd_check_views)

    p_tx = sub.add_parser("check-textures", help="Audit PBR texture maps (resolution, PoT, normals, albedo)")
    p_tx.add_argument("textures_dir", help="Directory containing PBR texture maps")
    p_tx.add_argument("--expected-res", type=int, default=None, help="Require exact square resolution (e.g. 2048)")
    p_tx.add_argument("--json-out", help="Write JSON report to path")
    p_tx.add_argument("--no-fail", action="store_true", help="Always exit 0 even on FAIL")
    p_tx.set_defaults(func=cmd_check_textures)

    p_r = sub.add_parser("risk", help="Estimate pre-generation Image-to-3D failure risk before billing")
    p_r.add_argument("subject", help="Subject description (e.g. 'fictional 14-inch laptop', 'medieval knight')")
    p_r.add_argument("--category", help="Optional category hint")
    p_r.add_argument("--json-out", help="Write JSON output to path")
    p_r.set_defaults(func=cmd_risk)

    p_rep = sub.add_parser("report", help="Generate standalone HTML QA dashboard from JSON artifacts")
    p_rep.add_argument("--name", required=True, help="Asset display name")
    p_rep.add_argument("--out", required=True, help="Output HTML file path")
    p_rep.add_argument("--mesh-qa", help="Path to mesh QA JSON")
    p_rep.add_argument("--multiview-qa", help="Path to multiview QA JSON")
    p_rep.add_argument("--reimport-qa", help="Path to Blender reimport_qa_report.json")
    p_rep.add_argument("--gate-state", help="Path to qa_gate state JSON")
    p_rep.add_argument("--preview-dir", help="Directory of preview PNG/JPG images to embed")
    p_rep.add_argument("--glb-path", help="Relative GLB path for interactive <model-viewer>")
    p_rep.set_defaults(func=cmd_report)

    p_bench = sub.add_parser("benchmark-synthetic", help="Run zero-API synthetic fault injection QA benchmark")
    p_bench.add_argument("--json-out", help="Write benchmark JSON to path")
    p_bench.set_defaults(func=cmd_benchmark_synthetic)

    p_pr = sub.add_parser("presets", help="List available QA presets and part-split manifests")
    p_pr.set_defaults(func=cmd_presets)

    p_pp = sub.add_parser("plan-parts", help="Assess risk and recommend part-split assembly plan")
    p_pp.add_argument("subject", help="Subject description (e.g. 'fictional 14-inch laptop', 'longsword')")
    p_pp.add_argument("--category", help="Optional category hint")
    p_pp.add_argument("--json-out", help="Write JSON output to path")
    p_pp.set_defaults(func=cmd_plan_parts)

    p_pv = sub.add_parser("providers", help="List registered 3D generation/input providers")
    p_pv.set_defaults(func=cmd_providers)
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
