"""Part-split generation planner for high-risk hard-surface and articulated subjects."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from multiview_qa.config import PRESETS_DIR
from multiview_qa.risk import assess_risk

PART_SPLIT_DIR = PRESETS_DIR / "part_split"


def list_part_split_manifests() -> list[str]:
    if not PART_SPLIT_DIR.is_dir():
        return []
    return sorted(p.stem for p in PART_SPLIT_DIR.glob("*.yaml"))


def load_part_split_manifest(name_or_path: str | Path) -> dict[str, Any]:
    p = Path(name_or_path)
    if not p.is_file():
        cand = PART_SPLIT_DIR / f"{name_or_path}.yaml"
        if cand.is_file():
            p = cand
        else:
            raise FileNotFoundError(
                f"Part-split manifest '{name_or_path}' not found (available: {list_part_split_manifests()})"
            )
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def plan_part_split(subject: str, category: str | None = None) -> dict[str, Any]:
    """Recommend whether to use single-pass 4-view generation or part-split assembly."""
    risk = assess_risk(subject, category=category)
    text = f"{subject} {category or ''}".lower()

    manifest_name: str | None = None
    if any(k in text for k in ("laptop", "notebook", "clamshell", "ノートpc", "ノートパソコン")):
        manifest_name = "laptop_assembly"
    elif any(k in text for k in ("sword", "axe", "blade", "weapon", "剣", "斧", "武器")):
        manifest_name = "weapon_assembly"

    manifest = load_part_split_manifest(manifest_name) if manifest_name and (PART_SPLIT_DIR / f"{manifest_name}.yaml").is_file() else None
    should_split = risk["risk_level"] in ("EXTREME", "HIGH") or manifest is not None

    return {
        "subject": subject,
        "risk": risk,
        "recommend_part_split": should_split,
        "matched_manifest": manifest_name,
        "parts": manifest.get("parts", []) if manifest else [],
        "assembly_command": (
            f"blender -b --factory-startup --python-exit-code 1 -P scripts/blender_assemble_parts.py -- "
            f"--manifest presets/part_split/{manifest_name}.yaml --out-dir out/{manifest_name}"
            if manifest_name
            else None
        ),
    }
