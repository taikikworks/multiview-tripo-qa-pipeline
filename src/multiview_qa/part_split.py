"""Part-split generation planner for high-risk hard-surface and articulated subjects."""

from __future__ import annotations

import os
import shlex
import subprocess
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from multiview_qa.config import PRESETS_DIR
from multiview_qa.qa.assembly import validate_manifest_numeric_fields, validate_manifest_parts
from multiview_qa.risk import assess_risk

PART_SPLIT_DIR = PRESETS_DIR / "part_split"


def _part_split_resource_root():
    return resources.files("multiview_qa").joinpath("presets", "part_split")


def _resolve_packaged_file(*relative_parts: str) -> Path:
    """Resolve a packaged file inside multiview_qa to a persistent on-disk absolute Path."""
    res = resources.files("multiview_qa").joinpath(*relative_parts)
    candidate = Path(str(res))
    if candidate.is_file():
        return candidate.resolve()
    raise FileNotFoundError(
        f"Packaged resource 'multiview_qa/{'/'.join(relative_parts)}' is missing or not backed by an on-disk file "
        f"(resolved candidate: {candidate}). Reinstall the wheel/sdist package cleanly."
    )


def format_shell_command(argv: list[str]) -> str:
    """Format an argument vector into a copy-pasteable shell command for the current OS."""
    if os.name == "nt":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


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
    doc = yaml.safe_load(text) or {}
    part_check = validate_manifest_parts(doc)
    num_check = validate_manifest_numeric_fields(doc)
    all_errors = part_check["errors"] + num_check["errors"]
    if all_errors:
        raise ValueError(f"Invalid part-split manifest '{name_or_path}': {'; '.join(all_errors)}")
    return doc


def plan_part_split(subject: str, category: str | None = None) -> dict[str, Any]:
    """Recommend whether to use single-pass 4-view generation or part-split assembly.

    Returns both `assembly_argv` (programmatic execution list) and `assembly_command`
    (OS-quoted copy/paste string) referencing persistent absolute paths to the packaged
    Blender assembly script and YAML manifest, without invoking Blender or importing `bpy`.
    """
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

    assembly_argv: list[str] | None = None
    assembly_command: str | None = None
    if manifest_name and manifest is not None:
        script_path = _resolve_packaged_file("blender", "blender_assemble_parts.py")
        manifest_path = _resolve_packaged_file("presets", "part_split", f"{manifest_name}.yaml")
        assembly_argv = [
            "blender",
            "-b",
            "--factory-startup",
            "--python-exit-code",
            "1",
            "-P",
            str(script_path),
            "--",
            "--manifest",
            str(manifest_path),
            "--out-dir",
            str(Path("out") / manifest_name),
        ]
        assembly_command = format_shell_command(assembly_argv)

    return {
        "subject": subject,
        "risk": risk,
        "recommend_part_split": should_split,
        "matched_manifest": manifest_name,
        "parts": manifest.get("parts", []) if manifest else [],
        "assembly_argv": assembly_argv,
        "assembly_command": assembly_command,
    }
