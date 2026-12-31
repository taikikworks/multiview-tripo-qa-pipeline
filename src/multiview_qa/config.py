"""Preset loader and configuration helpers (package-resource safe for wheel/sdist installs)."""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PRESETS_DIR = Path(__file__).resolve().parent / "presets"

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


def _preset_resource_root():
    return resources.files("multiview_qa").joinpath("presets")


def list_presets() -> list[str]:
    root = _preset_resource_root()
    if not root.is_dir():
        return []
    names: list[str] = []
    for entry in root.iterdir():
        if entry.is_file() and entry.name.endswith(".yaml"):
            names.append(entry.name[:-5])
    return sorted(names)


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

    raw_text: str | None = None
    p = Path(name_or_path)
    if p.is_file():
        raw_text = p.read_text(encoding="utf-8")
    else:
        name = str(name_or_path)
        filename = name if name.endswith(".yaml") else f"{name}.yaml"
        cand = _preset_resource_root().joinpath(filename)
        if cand.is_file():
            raw_text = cand.read_text(encoding="utf-8")
        else:
            raise FileNotFoundError(f"Preset '{name_or_path}' not found (available: {list_presets()})")

    loaded = yaml.safe_load(raw_text) or {}
    return deep_merge(DEFAULT_PRESET, loaded)
