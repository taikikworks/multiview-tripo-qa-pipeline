"""Pluggable 3D asset provider abstractions (Tripo3D, Local Mesh, Meshy, future Hunyuan3D/TRELLIS)."""

from multiview_qa.providers.base import GenerationResult, MeshProvider
from multiview_qa.providers.local import LocalMeshProvider
from multiview_qa.providers.meshy import MeshyProvider
from multiview_qa.providers.registry import get_provider, list_providers
from multiview_qa.providers.tripo import TripoProvider

__all__ = [
    "GenerationResult",
    "MeshProvider",
    "LocalMeshProvider",
    "TripoProvider",
    "MeshyProvider",
    "get_provider",
    "list_providers",
]
