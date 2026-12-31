"""Tripo3D v2 OpenAPI provider wrapper delegating to installed multiview_qa.providers.tripo_runner."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from multiview_qa.providers.base import GenerationResult, MeshProvider


class TripoProvider(MeshProvider):
    name = "tripo3d"

    def supports_resume(self) -> bool:
        return True

    def generate(self, input_dir: Path, out_path: Path, **options: Any) -> GenerationResult:
        summary_p = Path(out_path).with_suffix(".summary.json")
        cmd = [
            sys.executable,
            "-m",
            "multiview_qa.providers.tripo_runner",
            "--input-dir",
            str(input_dir),
            "--out-glb",
            str(out_path),
            "--output-json",
            str(summary_p),
        ]
        if options.get("dry_run"):
            cmd.append("--dry-run")
        if options.get("resume"):
            cmd.append("--resume")
        if options.get("force_new"):
            cmd.append("--force-new")
        if options.get("strict_views"):
            cmd.append("--strict-views")
        if options.get("no_texture"):
            cmd.append("--no-texture")
        if options.get("no_pbr"):
            cmd.append("--no-pbr")

        # Compare explicitly with None so 0 is preserved as a valid budget/spend value
        for key, flag in (
            ("max_credits", "--max-credits"),
            ("session_budget", "--session-budget"),
            ("session_spent", "--session-spent"),
            ("model", "--model"),
            ("geometry_quality", "--geometry-quality"),
            ("texture_quality", "--texture-quality"),
            ("task_id", "--task-id"),
        ):
            value = options.get(key)
            if value is not None:
                cmd.extend([flag, str(value)])

        proc = subprocess.run(cmd, capture_output=True, text=True)
        meta: dict[str, Any] = {}
        if summary_p.is_file():
            meta = json.loads(summary_p.read_text(encoding="utf-8"))
        if proc.returncode != 0:
            if meta.get("status") == "budget_exceeded" or proc.returncode == 3:
                raise RuntimeError(
                    f"TripoProvider budget exceeded (rc={proc.returncode}, status={meta.get('status')}, "
                    f"estimated_credits={meta.get('estimated_credits')}, max_credits={meta.get('max_credits')}, "
                    f"session_budget={meta.get('session_budget')}, session_spent={meta.get('session_spent')}): "
                    f"{meta.get('error') or proc.stderr[-500:]}"
                )
            raise RuntimeError(f"TripoProvider failed (rc={proc.returncode}): {proc.stderr[-500:]}")
        return GenerationResult(
            provider=self.name,
            output_path=Path(out_path),
            status=meta.get("status", "completed"),
            task_id=meta.get("task_id"),
            credits_used=meta.get("credits_used"),
            metadata=meta,
        )
