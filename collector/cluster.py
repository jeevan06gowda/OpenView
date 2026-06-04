"""Cluster-level health collector.

Reads ``GET /_cluster/health`` (stable across ES 6.x/7.x/8.x) and maps it into
a typed model. No analysis or recommendations are produced here — this layer
only collects and structures data.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field

from .client import ElasticsearchClient


class ClusterHealth(BaseModel):
    """Structured result of the cluster health endpoint."""

    cluster_name: Optional[str] = None
    status: Optional[str] = Field(
        default=None, description="green / yellow / red."
    )
    number_of_nodes: Optional[int] = None
    number_of_data_nodes: Optional[int] = None
    active_primary_shards: Optional[int] = None
    active_shards: Optional[int] = None
    relocating_shards: Optional[int] = None
    initializing_shards: Optional[int] = None
    unassigned_shards: Optional[int] = None
    delayed_unassigned_shards: Optional[int] = None
    active_shards_percent: Optional[float] = Field(
        default=None,
        description="Percent of active shards (active_shards_percent_as_number).",
    )

    @property
    def status_color(self) -> str:
        """Bootstrap contextual colour for the cluster status."""
        return {
            "green": "success",
            "yellow": "warning",
            "red": "danger",
        }.get((self.status or "").lower(), "secondary")


async def collect_cluster_health(client: ElasticsearchClient) -> ClusterHealth:
    """Fetch and parse cluster health for ``client``'s cluster."""
    data = await client.get_json("/_cluster/health")
    return ClusterHealth(
        cluster_name=data.get("cluster_name"),
        status=data.get("status"),
        number_of_nodes=data.get("number_of_nodes"),
        number_of_data_nodes=data.get("number_of_data_nodes"),
        active_primary_shards=data.get("active_primary_shards"),
        active_shards=data.get("active_shards"),
        relocating_shards=data.get("relocating_shards"),
        initializing_shards=data.get("initializing_shards"),
        unassigned_shards=data.get("unassigned_shards"),
        delayed_unassigned_shards=data.get("delayed_unassigned_shards"),
        active_shards_percent=data.get("active_shards_percent_as_number"),
    )
