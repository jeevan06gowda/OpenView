"""Shard allocation collector (unassigned shards).

Reads ``GET /_cat/shards`` and isolates shards in the ``UNASSIGNED`` state,
capturing the allocation-explanation reason when the cluster provides it.
Works across ES 6.x/7.x/8.x.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from .client import ElasticsearchClient

_CAT_PATH = "/_cat/shards"
_CAT_PARAMS = {
    "format": "json",
    "h": "index,shard,prirep,state,node,unassigned.reason",
    "s": "index:asc,shard:asc",
}


class UnassignedShard(BaseModel):
    """A single shard that is currently unassigned."""

    index: str
    shard: Optional[str] = None
    primary: bool = Field(
        default=False, description="True for primary (p), False for replica (r)."
    )
    state: Optional[str] = None
    reason: Optional[str] = None


class UnassignedShards(BaseModel):
    """Collection of unassigned shards with a convenience count."""

    count: int = 0
    shards: List[UnassignedShard] = Field(default_factory=list)


def _parse_row(row: Dict[str, Any]) -> UnassignedShard:
    return UnassignedShard(
        index=row.get("index", ""),
        shard=row.get("shard"),
        primary=(row.get("prirep") == "p"),
        state=row.get("state"),
        reason=row.get("unassigned.reason"),
    )


async def collect_unassigned_shards(
    client: ElasticsearchClient,
) -> UnassignedShards:
    """Fetch shards and return only those in the UNASSIGNED state."""
    rows = await client.get_json(_CAT_PATH, params=_CAT_PARAMS)
    shards: List[UnassignedShard] = []
    if isinstance(rows, list):
        for row in rows:
            if (row.get("state") or "").upper() == "UNASSIGNED":
                shards.append(_parse_row(row))
    return UnassignedShards(count=len(shards), shards=shards)
