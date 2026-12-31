"""Local existing-mesh provider (zero API dependency; passes existing GLB/OBJ/FBX into QA)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from multiview_qa.providers.base import GenerationResult, MeshProvider


class LocalMeshProvider(MeshProvider):
    name = "local"

    def generate(self, input_dir: Path, out_path: Path, **options: Any) -> GenerationResult:
        src = Path(options.get("source_model") or input_dir)
        if not src.is_file():
            raise FileNotFoundError(f"Local source model not found: {src}")
        dst = Path(out_path)
        if src.resolve() != dst.resolve():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        return GenerationResult(
            provider=self.name,
            output_path=dst,
            status="completed",
            credits_used=0.0,
            metadata={"source": str(src)},
        )
