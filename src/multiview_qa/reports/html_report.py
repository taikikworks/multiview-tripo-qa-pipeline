"""Self-contained HTML QA dashboard generator with interactive GLB viewer support."""

from __future__ import annotations

import base64
import html
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

BADGE_COLORS = {
    "PASS": "#16a34a",
    "HUMAN_APPROVED": "#2563eb",
    "WARN": "#d97706",
    "RETRY": "#d97706",
    "INVALID_VOTES": "#d97706",
    "ESCALATED": "#ea580c",
    "FAIL": "#dc2626",
    "HUMAN_REJECTED": "#dc2626",
    "BUDGET_EXCEEDED": "#9333ea",
}


def _img_to_data_uri(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    mime = "image/jpeg" if ext in ("jpg", "jpeg") else "image/png"
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def encode_relative_url(rel_path: str) -> str:
    """Convert a POSIX/Windows relative path into a safely percent-encoded relative URL."""
    posix = rel_path.replace("\\", "/")
    parts = posix.split("/")
    encoded_parts = [p if p in ("", ".", "..") else quote(p, safe="-_.~") for p in parts]
    return "/".join(encoded_parts)


def resolve_glb_reference(
    html_out_path: Path,
    *,
    glb_file_path: Path | None = None,
    glb_relative_path: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Compute a working relative GLB URL from html_out_path.parent.

    Returns (encoded_url, display_path, note).
    If glb_file_path resides on a different drive where relative paths cannot be computed,
    safely copies it next to the HTML without overwriting existing files.
    """
    if glb_file_path is not None:
        src = Path(glb_file_path).resolve()
        html_dir = Path(html_out_path).resolve().parent
        html_dir.mkdir(parents=True, exist_ok=True)
        try:
            rel = os.path.relpath(src, html_dir).replace("\\", "/")
            return encode_relative_url(rel), rel, None
        except ValueError:
            # Cross-drive fallback on Windows: copy alongside HTML without clobbering existing files
            if src.is_file():
                base = src.stem
                ext = src.suffix or ".glb"
                cand = html_dir / f"{base}{ext}"
                idx = 1
                while cand.exists():
                    cand = html_dir / f"{base}_copy{idx}{ext}"
                    idx += 1
                shutil.copy2(src, cand)
                rel = cand.name
                note = (
                    f"Source GLB was on a different drive ({src.drive}); copied non-destructively to '{rel}' "
                    "next to the HTML report so HTTP serving works from the report directory."
                )
                return encode_relative_url(rel), rel, note
            return None, None, f"Could not compute relative URL for cross-drive GLB path: {src}"

    if glb_relative_path:
        raw = glb_relative_path.replace("\\", "/")
        return encode_relative_url(raw), raw, None

    return None, None, None


def _bar_html(label: str, score: float | None) -> str:
    if score is None:
        return ""
    pct = max(0.0, min(100.0, score * 10.0))
    color = "#16a34a" if score >= 8.5 else ("#d97706" if score >= 6.5 else "#dc2626")
    return (
        f'<div class="score-row">'
        f'<span class="score-label">{html.escape(label)}</span>'
        f'<div class="bar-bg"><div class="bar-fg" style="width:{pct:.1f}%;background:{color}"></div></div>'
        f'<span class="score-val">{score:.2f} / 10</span>'
        f"</div>"
    )


def generate_html_report(
    out_path: Path,
    *,
    asset_name: str,
    mesh_report: dict[str, Any] | None = None,
    multiview_report: dict[str, Any] | None = None,
    reimport_report: dict[str, Any] | None = None,
    gate_session: dict[str, Any] | None = None,
    preview_images: dict[str, Path] | None = None,
    glb_relative_path: str | None = None,
    glb_file_path: Path | None = None,
    embed_images: bool = True,
) -> Path:
    verdicts = [
        r.get("verdict") or r.get("status")
        for r in (mesh_report, multiview_report, reimport_report, gate_session)
        if r
    ]
    if "FAIL" in verdicts or "HUMAN_REJECTED" in verdicts:
        overall = "FAIL"
    elif "ESCALATED" in verdicts or "BUDGET_EXCEEDED" in verdicts:
        overall = "ESCALATED"
    elif "INVALID_VOTES" in verdicts:
        overall = "INVALID_VOTES"
    elif "HUMAN_APPROVED" in verdicts:
        overall = "HUMAN_APPROVED"
    elif "WARN" in verdicts:
        overall = "WARN"
    else:
        overall = "PASS"

    badge_bg = BADGE_COLORS.get(overall, "#475569")

    # Gather headline KPI cards
    kpis: list[tuple[str, str]] = []
    if mesh_report and mesh_report.get("metrics"):
        m = mesh_report["metrics"]
        kpis.append(("Triangles", f"{m.get('triangles', 0):,}"))
        kpis.append(("Height", f"{m.get('height_m', 0):.3f} m"))
        kpis.append(("Non-Manifold", f"{m.get('non_manifold_edges', 0):,} ({m.get('non_manifold_ratio', 0)*100:.2f}%)"))
        kpis.append(("UV Coverage", f"{m.get('uv_coverage_ratio', 0)*100:.1f}%"))
    if multiview_report and multiview_report.get("metrics"):
        mv = multiview_report["metrics"]
        kpis.append(("Height Drift", f"{mv.get('height_drift_pct', 0):.2f}%"))
        if mv.get("mirror_iou") is not None:
            kpis.append(("Mirror IoU", f"{mv['mirror_iou']:.4f}"))
    if gate_session:
        kpis.append(("Credits Spent", f"{gate_session.get('credits_spent', 0)}"))
        kpis.append(("Gate Rounds", f"{len(gate_session.get('history', []))}"))

    kpi_html = "".join(
        f'<div class="kpi"><div class="kpi-k">{html.escape(k)}</div><div class="kpi-v">{html.escape(v)}</div></div>'
        for k, v in kpis
    )

    scores_html = ""
    if mesh_report and mesh_report.get("score_10") is not None:
        scores_html += _bar_html("Mesh QA", float(mesh_report["score_10"]))
    if multiview_report:
        mv_score = 10.0 - len(multiview_report.get("failures", [])) * 2.5 - len(multiview_report.get("warnings", [])) * 0.7
        scores_html += _bar_html("Multi-View QA", max(0.0, min(10.0, mv_score)))
    if reimport_report:
        ri_score = 10.0 - len(reimport_report.get("failures", [])) * 2.5 - len(reimport_report.get("warnings", [])) * 0.6
        scores_html += _bar_html("Re-Import QA", max(0.0, min(10.0, ri_score)))

    # Checks table
    all_checks: list[tuple[str, dict[str, Any]]] = []
    for src_name, rep in [("Mesh", mesh_report), ("Re-Import", reimport_report)]:
        if rep:
            for c in rep.get("checks", []):
                all_checks.append((src_name, c))
    if multiview_report:
        for f in multiview_report.get("failures", []):
            all_checks.append(("Multi-View", {"name": f.get("view", "view"), "passed": False, "severity": "FAIL", "detail": f.get("reason", "")}))
        for w in multiview_report.get("warnings", []):
            all_checks.append(("Multi-View", {"name": w.get("view", "view"), "passed": False, "severity": "WARN", "detail": w.get("reason", "")}))

    checks_rows = ""
    for src_name, c in all_checks:
        st = "PASS" if c.get("passed") else c.get("severity", "FAIL")
        st_cls = "st-pass" if st == "PASS" else ("st-warn" if st == "WARN" else "st-fail")
        checks_rows += (
            f"<tr><td>{html.escape(src_name)}</td><td>{html.escape(str(c.get('name')))}</td>"
            f'<td class="{st_cls}">{html.escape(st)}</td><td>{html.escape(str(c.get("detail", "")))}</td></tr>'
        )

    # Preview gallery
    gallery_html = ""
    if preview_images:
        cards = []
        for label, img_p in preview_images.items():
            if not img_p.is_file():
                continue
            src = _img_to_data_uri(img_p) if embed_images else encode_relative_url(img_p.name)
            cards.append(
                f'<figure class="card"><img src="{html.escape(src, quote=True)}" alt="{html.escape(label, quote=True)}" loading="lazy"/>'
                f"<figcaption>{html.escape(label)}</figcaption></figure>"
            )
        gallery_html = '<div class="gallery">' + "".join(cards) + "</div>"

    glb_url, glb_display, glb_note = resolve_glb_reference(
        out_path, glb_file_path=glb_file_path, glb_relative_path=glb_relative_path
    )
    viewer_html = ""
    if glb_url:
        note_html = f'<p class="muted">{html.escape(glb_note)}</p>' if glb_note else ""
        viewer_html = f"""
        <section class="panel">
          <h2>Interactive 3D Viewer (Requires HTTP &amp; External Script)</h2>
          <p class="muted">
            Scores, check breakdown, embedded diagnostics, and JSON below work fully offline as a standalone HTML file.
            The interactive 3D preview loads <code>{html.escape(glb_display or glb_url)}</code> via external
            <code>&lt;model-viewer&gt;</code> when served over HTTP from a common parent directory
            (e.g. <code>python -m http.server</code>).
          </p>
          {note_html}
          <script type="module" src="https://ajax.googleapis.com/ajax/libs/model-viewer/3.5.0/model-viewer.min.js"></script>
          <model-viewer src="{html.escape(glb_url, quote=True)}" camera-controls auto-rotate shadow-intensity="1"
            style="width:100%;height:420px;background:#111827;border-radius:10px;"></model-viewer>
        </section>
        """
    elif glb_note:
        viewer_html = f"""
        <section class="panel">
          <h2>Interactive 3D Viewer Unavailable</h2>
          <p class="muted">{html.escape(glb_note)}</p>
        </section>
        """

    raw_bundle = json.dumps(
        {
            "asset_name": asset_name,
            "overall_verdict": overall,
            "glb_reference": glb_display,
            "mesh_report": mesh_report,
            "multiview_report": multiview_report,
            "reimport_report": reimport_report,
            "gate_session": gate_session,
        },
        indent=2,
        ensure_ascii=False,
    )

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>QA Report - {html.escape(asset_name)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; background:#0f172a; color:#e2e8f0; margin:0; padding:24px; }}
  .wrap {{ max-width:1120px; margin:0 auto; }}
  header {{ display:flex; justify-content:space-between; align-items:center; border-bottom:1px solid #334155; padding-bottom:16px; margin-bottom:20px; }}
  .badge {{ padding:6px 14px; border-radius:999px; font-weight:700; color:#fff; background:{badge_bg}; letter-spacing:.04em; }}
  .panel {{ background:#1e293b; border:1px solid #334155; border-radius:12px; padding:18px 20px; margin-bottom:18px; }}
  h1, h2 {{ margin:0 0 10px 0; }}
  .muted {{ color:#94a3b8; font-size:13px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(150px,1fr)); gap:12px; }}
  .kpi {{ background:#0f172a; border:1px solid #334155; border-radius:8px; padding:12px; }}
  .kpi-k {{ font-size:12px; color:#94a3b8; }}
  .kpi-v {{ font-size:20px; font-weight:700; margin-top:4px; }}
  .score-row {{ display:grid; grid-template-columns:130px 1fr 90px; align-items:center; gap:12px; margin:8px 0; }}
  .bar-bg {{ height:12px; background:#0f172a; border-radius:6px; overflow:hidden; }}
  .bar-fg {{ height:100%; border-radius:6px; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ text-align:left; padding:8px 10px; border-bottom:1px solid #334155; }}
  .st-pass {{ color:#4ade80; font-weight:700; }}
  .st-warn {{ color:#fbbf24; font-weight:700; }}
  .st-fail {{ color:#f87171; font-weight:700; }}
  .gallery {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(280px,1fr)); gap:14px; }}
  .card {{ margin:0; background:#0f172a; border:1px solid #334155; border-radius:8px; overflow:hidden; }}
  .card img {{ width:100%; display:block; }}
  .card figcaption {{ padding:8px 10px; font-size:12px; color:#cbd5e1; }}
  pre {{ background:#020617; padding:12px; border-radius:8px; overflow:auto; max-height:360px; font-size:12px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>{html.escape(asset_name)}</h1>
      <div class="muted">Generated {datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")} &middot; Offline dashboard (3D viewer requires HTTP + external script)</div>
    </div>
    <span class="badge">{html.escape(overall)}</span>
  </header>

  <section class="panel">
    <h2>Scores &amp; Key Metrics (Offline)</h2>
    {scores_html}
    <div class="kpis" style="margin-top:14px">{kpi_html}</div>
  </section>

  {viewer_html}

  {f'<section class="panel"><h2>Visual Diagnostics (Offline Embedded)</h2>{gallery_html}</section>' if gallery_html else ''}

  <section class="panel">
    <h2>QA Check Breakdown (Offline)</h2>
    <table>
      <thead><tr><th>Stage</th><th>Check</th><th>Status</th><th>Details</th></tr></thead>
      <tbody>{checks_rows or '<tr><td colspan="4" class="muted">No checks recorded.</td></tr>'}</tbody>
    </table>
  </section>

  <section class="panel">
    <h2>Raw JSON Audit Bundle (Offline)</h2>
    <details><summary>Expand full JSON</summary><pre>{html.escape(raw_bundle)}</pre></details>
  </section>
</div>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    return out_path
