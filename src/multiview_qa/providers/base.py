"""Abstract base provider interface for pluggable 3D generation backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class GenerationResult:
    provider: str
    output_path: Path
    status: str
    task_id: str | None = None
    credits_used: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class MeshProvider(ABC):
    name: str = "base"

    @abstractmethod
    def generate(self, input_dir: Path, out_path: Path, **options: Any) -> GenerationResult:
        """Produce or retrieve a 3D mesh at out_path."""

    def supports_resume(self) -> bool:
        return False
