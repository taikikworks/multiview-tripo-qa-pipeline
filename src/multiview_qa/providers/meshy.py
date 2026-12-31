"""Meshy Multi-Image-to-3D provider adapter (pluggable external provider example).

Requires MESHY_API_KEY for live generation; supports dry-run validation offline.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from multiview_qa.providers.base import GenerationResult, MeshProvider


class MeshyProvider(MeshProvider):
    name = "meshy"
    base_url = "https://api.meshy.ai/openapi/v1"

    def supports_resume(self) -> bool:
        return True

    def generate(self, input_dir: Path, out_path: Path, **options: Any) -> GenerationResult:
        in_dir = Path(input_dir)
        views = sorted(p for p in in_dir.glob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg"))
        if not views:
            raise FileNotFoundError(f"No PNG/JPEG views found in {in_dir}")

        if options.get("dry_run"):
            return GenerationResult(
                provider=self.name,
                output_path=Path(out_path),
                status="dry_run_ok",
                credits_used=0.0,
                metadata={"endpoint": f"{self.base_url}/multi-image-to-3d", "views_detected": [v.name for v in views]},
            )

        api_key = os.environ.get("MESHY_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("MESHY_API_KEY environment variable is not set (use dry_run=True to validate offline).")

        raise NotImplementedError(
            "Live Meshy API submission is an extensible adapter stub; verify Meshy OpenAPI v1 quota/terms "
            "and implement upload+poll here or use provider='tripo3d' / 'local'."
        )
