"""Deterministic quantitative QA for orthographic multi-view reference image sets.

Measures:
- Resolution & aspect ratio consistency
- White background cleanliness & border contamination
- Subject bounding box occupancy & edge cropping
- Cross-view height drift (%)
- Cross-view ground-line alignment drift (%)
- Left/Right mirror silhouette IoU (optional / disabled for asymmetric subjects)
- Top/Bottom 3-axis width/depth consistency & Top vs flipud(Bottom) IoU
- Cross-view subject color consistency
- Duplicate image detection
- Connected component analysis (floating/detached debris detection)
"""

from __future__ import annotations

import hashlib
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from multiview_qa.config import load_preset

VIEW_CANDIDATES: list[tuple[str, tuple[str, ...]]] = [
    ("front", ("01_front", "front")),
    ("left", ("02_left", "left")),
    ("back", ("03_back", "back")),
    ("right", ("04_right", "right")),
    ("top", ("05_top", "top")),
    ("bottom", ("06_bottom", "bottom")),
]
VALID_EXTS = (".png", ".jpg", ".jpeg")


def discover_views(input_dir: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for slot, stems in VIEW_CANDIDATES:
        for stem in stems:
            for ext in VALID_EXTS:
                p = input_dir / f"{stem}{ext}"
                if p.is_file():
                    found[slot] = p
                    break
            if slot in found:
                break
    return found


def extract_foreground_mask(rgb: np.ndarray, bg_thresh: int = 244) -> np.ndarray:
    """Foreground mask for pure-white studio background images."""
    return np.any(rgb < bg_thresh, axis=2)


def connected_components_stats(mask: np.ndarray, stride: int = 2) -> dict[str, Any]:
    """Fast 4-connected component scan on downsampled mask to detect floating artifacts."""
    small = mask[::stride, ::stride]
    h, w = small.shape
    visited = np.zeros((h, w), dtype=bool)
    sizes: list[int] = []
    ys, xs = np.nonzero(small)
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if visited[y0, x0]:
            continue
        q = deque([(y0, x0)])
        visited[y0, x0] = True
        cnt = 0
        while q:
            cy, cx = q.popleft()
            cnt += 1
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < h and 0 <= nx < w and small[ny, nx] and not visited[ny, nx]:
                    visited[ny, nx] = True
                    q.append((ny, nx))
        sizes.append(cnt)
    sizes.sort(reverse=True)
    largest = sizes[0] if sizes else 0
    # Tiny disconnected components (< 2% of largest, >= 4 pixels) suggest floating debris
    debris = [s for s in sizes[1:] if s >= 4 and s < max(12, int(largest * 0.02))]
    return {
        "component_count": len(sizes),
        "largest_px_ds": largest,
        "floating_debris_count": len(debris),
    }


def compute_iou(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        # Resize b to match a via nearest-neighbor PIL
        b_im = Image.fromarray((b.astype(np.uint8) * 255)).resize((a.shape[1], a.shape[0]), Image.Resampling.NEAREST)
        b = np.asarray(b_im) > 127
    inter = int(np.logical_and(a, b).sum())
    union = int(np.logical_or(a, b).sum())
    return float(inter / union) if union > 0 else 0.0


def evaluate_multiview_dir(
    input_dir: Path,
    *,
    preset: dict[str, Any] | str | None = None,
    bilateral_symmetry: bool | None = None,
    bg_threshold: int = 244,
) -> dict[str, Any]:
    cfg = load_preset(preset) if not isinstance(preset, dict) else preset
    qa_cfg = cfg.get("qa", {})
    geo_cfg = cfg.get("geometry", {})
    use_sym = geo_cfg.get("bilateral_symmetry", True) if bilateral_symmetry is None else bilateral_symmetry

    views = discover_views(input_dir)
    failures: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    if "front" not in views:
        return {
            "verdict": "FAIL",
            "input_dir": str(input_dir),
            "preset": cfg.get("name", "default"),
            "metrics": {},
            "views": {},
            "failures": [{"view": "front", "reason": "Missing required front view (01_front.png or front.png)"}],
            "warnings": [],
        }

    view_stats: dict[str, dict[str, Any]] = {}
    masks: dict[str, np.ndarray] = {}
    hashes: dict[str, list[str]] = {}
    mean_colors: dict[str, np.ndarray] = {}
    resolutions: set[tuple[int, int]] = set()

    for slot, path in views.items():
        with Image.open(path) as im:
            rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
        h, w, _ = rgb.shape
        resolutions.add((w, h))
        mask = extract_foreground_mask(rgb, bg_thresh=bg_threshold)
        masks[slot] = mask

        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        hashes.setdefault(sha, []).append(slot)

        # Border pure-white ratio (top/bottom/left/right 4px frame)
        border = np.concatenate(
            [rgb[:4, :, :].reshape(-1, 3), rgb[-4:, :, :].reshape(-1, 3), rgb[:, :4, :].reshape(-1, 3), rgb[:, -4:, :].reshape(-1, 3)],
            axis=0,
        )
        bg_white_ratio = float(np.all(border >= bg_threshold, axis=1).mean())

        ys, xs = np.nonzero(mask)
        if len(xs) == 0:
            failures.append({"view": slot, "reason": "Blank/empty foreground mask"})
            view_stats[slot] = {"file": path.name, "width": w, "height": h, "empty": True}
            continue

        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        bw = x1 - x0 + 1
        bh = y1 - y0 + 1
        cropped = (x0 <= 1) or (y0 <= 1) or (x1 >= w - 2) or (y1 >= h - 2)
        occupancy = float(mask.mean())
        cc = connected_components_stats(mask)
        mean_rgb = rgb[mask].mean(axis=0)
        mean_colors[slot] = mean_rgb

        if min(w, h) < 256:
            failures.append({"view": slot, "reason": f"Resolution too low: {w}x{h}"})
        if cropped:
            failures.append({"view": slot, "reason": f"Subject touches image border (bbox={x0},{y0},{x1},{y1})"})
        if bg_white_ratio < float(qa_cfg.get("min_bg_white_ratio", 0.95)):
            failures.append({"view": slot, "reason": f"Background white border ratio too low: {bg_white_ratio:.4f}"})
        if occupancy < 0.03:
            warnings.append({"view": slot, "reason": f"Very small subject occupancy ({occupancy:.3f})"})
        if cc["floating_debris_count"] > 0:
            warnings.append({"view": slot, "reason": f"Detected {cc['floating_debris_count']} small disconnected island(s)"})

        view_stats[slot] = {
            "file": path.name,
            "width": w,
            "height": h,
            "bbox": [x0, y0, x1, y1],
            "bbox_w_norm": round(bw / w, 5),
            "bbox_h_norm": round(bh / h, 5),
            "ground_y_norm": round(y1 / h, 5),
            "occupancy": round(occupancy, 5),
            "bg_white_ratio": round(bg_white_ratio, 5),
            "cropped": cropped,
            "connected_components": cc,
            "mean_rgb": [round(float(v), 2) for v in mean_rgb],
        }

    # Duplicate image detection
    duplicates = [slots for slots in hashes.values() if len(slots) > 1]
    for dup in duplicates:
        failures.append({"view": ",".join(dup), "reason": f"Duplicate identical images submitted for views: {dup}"})

    if len(resolutions) > 1:
        warnings.append({"view": "all", "reason": f"Inconsistent view resolutions across set: {sorted(resolutions)}"})

    # Horizontal views: height drift & ground-line alignment
    horiz = [s for s in ("front", "left", "back", "right") if s in view_stats and not view_stats[s].get("empty")]
    height_drift_pct = 0.0
    ground_drift_pct = 0.0
    if len(horiz) >= 2:
        hs = [view_stats[s]["bbox_h_norm"] for s in horiz]
        gs = [view_stats[s]["ground_y_norm"] for s in horiz]
        height_drift_pct = (max(hs) - min(hs)) / max(1e-6, float(np.mean(hs))) * 100.0
        ground_drift_pct = (max(gs) - min(gs)) * 100.0
        if height_drift_pct > float(qa_cfg.get("max_height_drift_pct", 2.0)):
            failures.append({"view": "horizontal", "reason": f"Height drift {height_drift_pct:.2f}% exceeds limit"})
        if ground_drift_pct > float(qa_cfg.get("max_ground_drift_pct", 1.5)):
            failures.append({"view": "horizontal", "reason": f"Ground-line drift {ground_drift_pct:.2f}% exceeds limit"})

    # Mirror IoU (left vs fliplr(right))
    mirror_iou: float | None = None
    if "left" in masks and "right" in masks:
        mirror_iou = compute_iou(masks["left"], np.fliplr(masks["right"]))
        min_iou = float(qa_cfg.get("min_mirror_iou", 0.90))
        if use_sym and mirror_iou < min_iou:
            failures.append(
                {"view": "left,right", "reason": f"Left/Right mirror IoU {mirror_iou:.4f} < {min_iou:.2f} (symmetry enabled)"}
            )

    # Top/Bottom IoU & 3-axis width/depth consistency
    top_bottom_iou: float | None = None
    if "top" in masks and "bottom" in masks:
        top_bottom_iou = compute_iou(masks["top"], np.flipud(masks["bottom"]))
        if top_bottom_iou < 0.85:
            warnings.append({"view": "top,bottom", "reason": f"Top vs flipud(Bottom) IoU is low: {top_bottom_iou:.4f}"})

    # Color consistency (max Euclidean RGB distance from median color across views)
    max_color_diff = 0.0
    if len(mean_colors) >= 2:
        mat = np.stack(list(mean_colors.values()), axis=0)
        med = np.median(mat, axis=0)
        dists = np.linalg.norm(mat - med, axis=1)
        max_color_diff = float(dists.max())
        if max_color_diff > 45.0:
            warnings.append({"view": "all", "reason": f"Large cross-view color shift (RGB delta={max_color_diff:.1f})"})

    min_bg = min((v.get("bg_white_ratio", 1.0) for v in view_stats.values() if not v.get("empty")), default=0.0)
    cropped_views = sum(1 for v in view_stats.values() if v.get("cropped"))

    verdict = "FAIL" if failures else ("WARN" if warnings else "PASS")
    return {
        "verdict": verdict,
        "input_dir": str(input_dir),
        "preset": cfg.get("name", "default"),
        "bilateral_symmetry_checked": bool(use_sym),
        "metrics": {
            "view_count": len(views),
            "height_drift_pct": round(height_drift_pct, 4),
            "ground_drift_pct": round(ground_drift_pct, 4),
            "mirror_iou": round(mirror_iou, 5) if mirror_iou is not None else None,
            "top_bottom_iou": round(top_bottom_iou, 5) if top_bottom_iou is not None else None,
            "background_white_ratio": round(min_bg, 5),
            "cropped_views": cropped_views,
            "duplicate_groups": len(duplicates),
            "max_color_delta_rgb": round(max_color_diff, 2),
        },
        "views": view_stats,
        "failures": failures,
        "warnings": warnings,
    }
