"""Provider registry for dynamically selecting 3D generation or local mesh backends."""

from __future__ import annotations

from multiview_qa.providers.base import MeshProvider
from multiview_qa.providers.local import LocalMeshProvider
from multiview_qa.providers.meshy import MeshyProvider
from multiview_qa.providers.tripo import TripoProvider

_REGISTRY: dict[str, type[MeshProvider]] = {
    "tripo3d": TripoProvider,
    "tripo": TripoProvider,
    "local": LocalMeshProvider,
    "meshy": MeshyProvider,
}


def list_providers() -> list[str]:
    return sorted({"tripo3d", "local", "meshy"})


def get_provider(name: str) -> MeshProvider:
    cls = _REGISTRY.get(name.strip().lower())
    if cls is None:
        raise KeyError(f"Unknown provider '{name}' (available: {list_providers()})")
    return cls()
