"""Shard recovery status collector.

Reads ``GET /_recovery?active_only=true`` (supported on 6.x/7.x/8.x) to list
shard recoveries currently in progress. Ongoing recoveries are normal during
restarts/rebalancing, but a large or stuck set is worth surfacing.
"""

from __future__ import annotations

from typing import Any, List, Optional

from pydantic import BaseModel, Field

from .client import ElasticsearchClient


class RecoveryShard(BaseModel):
    index: str
    shard: Optional[int] = None
    stage: Optional[str] = None
    type: Optional[str] = None
    primary: Optional[bool] = None
    bytes_percent: Optional[float] = None
    source_node: Optional[str] = None
    target_node: Optional[str] = None


class RecoveryStatus(BaseModel):
    shards: List[RecoveryShard] = Field(default_factory=list)
    count: int = 0


def _percent(value: Any) -> Optional[float]:
    """Parse strings like '45.2%' (or numbers) into a float."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).rstrip("%"))
    except (TypeError, ValueError):
        return None


async def collect_recovery(client: ElasticsearchClient) -> RecoveryStatus:
    data: Any = await client.get_json(
        "/_recovery", params={"active_only": "true"}
    )
    shards: List[RecoveryShard] = []
    if isinstance(data, dict):
        for index, body in data.items():
            for sh in (body or {}).get("shards") or []:
                size = ((sh.get("index") or {}).get("size") or {})
                shards.append(
                    RecoveryShard(
                        index=index,
                        shard=sh.get("id"),
                        stage=sh.get("stage"),
                        type=sh.get("type"),
                        primary=sh.get("primary"),
                        bytes_percent=_percent(size.get("percent")),
                        source_node=(sh.get("source") or {}).get("name"),
                        target_node=(sh.get("target") or {}).get("name"),
                    )
                )
    return RecoveryStatus(shards=shards, count=len(shards))
