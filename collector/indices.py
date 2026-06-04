"""Index-level statistics collector.

Reads ``GET /_cat/indices`` with an explicit column list. Requesting bytes as
raw integers (``bytes=b``) lets us format sizes ourselves and keeps sorting
meaningful. Works across ES 6.x/7.x/8.x.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel

from .client import ElasticsearchClient, format_bytes

_CAT_PATH = "/_cat/indices"
_CAT_PARAMS = {
    "format": "json",
    "bytes": "b",
    "h": "index,health,status,pri,rep,docs.count,store.size",
    "s": "index:asc",
}


class IndexInfo(BaseModel):
    """Structured per-index summary."""

    name: str
    health: Optional[str] = None
    status: Optional[str] = None
    primaries: Optional[int] = None
    replicas: Optional[int] = None
    doc_count: Optional[int] = None
    store_size_bytes: Optional[int] = None
    shard_count: Optional[int] = None

    @property
    def store_size_human(self) -> str:
        return format_bytes(self.store_size_bytes)

    @property
    def health_color(self) -> str:
        return {
            "green": "success",
            "yellow": "warning",
            "red": "danger",
        }.get((self.health or "").lower(), "secondary")


def _to_int(value: Any) -> Optional[int]:
    """Parse a _cat string field into an int, tolerating blanks/None."""
    if value in (None, "", "null"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_row(row: Dict[str, Any]) -> IndexInfo:
    pri = _to_int(row.get("pri"))
    rep = _to_int(row.get("rep"))
    shard_count = None
    if pri is not None:
        # Total shards = primaries * (1 + replicas).
        shard_count = pri * (1 + (rep or 0))
    return IndexInfo(
        name=row.get("index", ""),
        health=row.get("health"),
        status=row.get("status"),
        primaries=pri,
        replicas=rep,
        doc_count=_to_int(row.get("docs.count")),
        store_size_bytes=_to_int(row.get("store.size")),
        shard_count=shard_count,
    )


async def collect_indices(client: ElasticsearchClient) -> List[IndexInfo]:
    """Fetch index summaries for the cluster."""
    rows = await client.get_json(_CAT_PATH, params=_CAT_PARAMS)
    if not isinstance(rows, list):
        return []
    return [_parse_row(row) for row in rows]
