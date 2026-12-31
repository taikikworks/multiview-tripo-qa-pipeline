"""Part-split generation planner for high-risk hard-surface and articulated subjects."""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from multiview_qa.config import PRESETS_DIR
from multiview_qa.risk import assess_risk

PART_SPLIT_DIR = PRESETS_DIR / "part_split"


def _part_split_resource_root():
    return resources.files("multiview_qa").joinpath("presets", "part_split")


def list_part_split_manifests() -> list[str]:
    root = _part_split_resource_root()
    if not root.is_dir():
        return []
    names: list[str] = []
    for entry in root.iterdir():
        if entry.is_file() and entry.name.endswith(".yaml"):
            names.append(entry.name[:-5])
    return sorted(names)


def load_part_split_manifest(name_or_path: str | Path) -> dict[str, Any]:
    p = Path(name_or_path)
    if p.is_file():
        text = p.read_text(encoding="utf-8")
    else:
        name = str(name_or_path)
        filename = name if name.endswith(".yaml") else f"{name}.yaml"
        cand = _part_split_resource_root().joinpath(filename)
        if cand.is_file():
            text = cand.read_text(encoding="utf-8")
        else:
            raise FileNotFoundError(
                f"Part-split manifest '{name_or_path}' not found (available: {list_part_split_manifests()})"
            )
    return yaml.safe_load(text) or {}


def plan_part_split(subject: str, category: str | None = None) -> dict[str, Any]:
    """Recommend whether to use single-pass 4-view generation or part-split assembly."""
    risk = assess_risk(subject, category=category)
    text = f"{subject} {category or ''}".lower()

    manifest_name: str | None = None
    if any(k in text for k in ("laptop", "notebook", "clamshell", "ノートpc", "ノートパソコン")):
        manifest_name = "laptop_assembly"
    elif any(k in text for k in ("sword", "axe", "blade", "weapon", "剣", "斧", "武器")):
        manifest_name = "weapon_assembly"

    available = set(list_part_split_manifests())
    manifest = load_part_split_manifest(manifest_name) if manifest_name and manifest_name in available else None
    should_split = risk["risk_level"] in ("EXTREME", "HIGH") or manifest is not None

    return {
        "subject": subject,
        "risk": risk,
        "recommend_part_split": should_split,
        "matched_manifest": manifest_name,
        "parts": manifest.get("parts", []) if manifest else [],
        "assembly_command": (
            f"blender -b --factory-startup --python-exit-code 1 -P scripts/blender_assemble_parts.py -- "
            f"--manifest src/multiview_qa/presets/part_split/{manifest_name}.yaml --out-dir out/{manifest_name}"
            if manifest_name
            else None
        ),
    }
