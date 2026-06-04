"""Abstract collector interface.

This defines the contract a real collector will fulfil once Elasticsearch API
calls are implemented. Keeping the interface separate from the implementation
means the web layer and analyzers can be built and tested against this stable
shape without any network access.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict

from config import ClusterConfig


class BaseCollector(ABC):
    """Gathers raw diagnostic data for a single cluster.

    Concrete implementations will translate these methods into Elasticsearch
    API calls. For now they are abstract placeholders only.
    """

    def __init__(self, cluster: ClusterConfig) -> None:
        self.cluster = cluster

    @abstractmethod
    async def collect_health(self) -> Dict[str, Any]:
        """Return cluster health information (e.g. _cluster/health)."""
        raise NotImplementedError

    @abstractmethod
    async def collect_nodes(self) -> Dict[str, Any]:
        """Return node-level statistics (e.g. _nodes/stats)."""
        raise NotImplementedError

    @abstractmethod
    async def collect_indices(self) -> Dict[str, Any]:
        """Return index-level statistics (e.g. _cat/indices)."""
        raise NotImplementedError
