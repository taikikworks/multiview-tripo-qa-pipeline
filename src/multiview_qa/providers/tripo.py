"""Tripo3D v2 OpenAPI provider wrapper delegating to resilient scripts/tripo_multiview_runner.py."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from multiview_qa.config import REPO_ROOT
from multiview_qa.providers.base import GenerationResult, MeshProvider


class TripoProvider(MeshProvider):
    name = "tripo3d"

    def supports_resume(self) -> bool:
        return True

    def generate(self, input_dir: Path, out_path: Path, **options: Any) -> GenerationResult:
        runner = REPO_ROOT / "scripts" / "tripo_multiview_runner.py"
        summary_p = Path(out_path).with_suffix(".summary.json")
        cmd = [
            sys.executable,
            str(runner),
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
        if options.get("strict_views"):
            cmd.append("--strict-views")
        if options.get("max_credits") is not None:
            cmd.extend(["--max-credits", str(options["max_credits"])])
        if options.get("model"):
            cmd.extend(["--model", str(options["model"])])

        proc = subprocess.run(cmd, capture_output=True, text=True)
        meta: dict[str, Any] = {}
        if summary_p.is_file():
            meta = json.loads(summary_p.read_text(encoding="utf-8"))
        if proc.returncode != 0:
            raise RuntimeError(f"TripoProvider failed (rc={proc.returncode}): {proc.stderr[-500:]}")
        return GenerationResult(
            provider=self.name,
            output_path=Path(out_path),
            status=meta.get("status", "completed"),
            task_id=meta.get("task_id"),
            credits_used=meta.get("credits_used"),
            metadata=meta,
        )
