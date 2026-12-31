"""Preset loader and configuration helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PRESETS_DIR = REPO_ROOT / "presets"

DEFAULT_PRESET: dict[str, Any] = {
    "name": "default",
    "category": "generic",
    "views": 4,
    "target_tris": 35000,
    "texture_resolution": 2048,
    "normal_format": "opengl",
    "geometry": {
        "bilateral_symmetry": True,
        "allow_open_boundaries": True,
    },
    "qa": {
        "max_height_drift_pct": 2.0,
        "max_ground_drift_pct": 1.5,
        "min_mirror_iou": 0.90,
        "min_bg_white_ratio": 0.95,
        "max_non_manifold_ratio": 0.15,
        "max_degenerate_faces": 50,
        "max_loose_verts": 0,
        "max_uv_overlap_ratio": 0.05,
        "min_uv_coverage": 0.30,
        "max_z_min_abs_m": 0.015,
        "max_retries": 2,
    },
}


def list_presets() -> list[str]:
    if not PRESETS_DIR.is_dir():
        return []
    return sorted(p.stem for p in PRESETS_DIR.glob("*.yaml"))


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_preset(name_or_path: str | Path | None = None) -> dict[str, Any]:
    if name_or_path is None:
        return dict(DEFAULT_PRESET)
    p = Path(name_or_path)
    if not p.is_file():
        cand = PRESETS_DIR / f"{name_or_path}.yaml"
        if cand.is_file():
            p = cand
        else:
            raise FileNotFoundError(f"Preset '{name_or_path}' not found (available: {list_presets()})")
    loaded = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return deep_merge(DEFAULT_PRESET, loaded)
