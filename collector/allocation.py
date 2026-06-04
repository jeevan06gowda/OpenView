"""Shard allocation / disk distribution collector.

Reads ``GET /_cat/allocation`` (stable on 6.x/7.x/8.x) which reports, per node,
how many shards it holds and its disk usage. The special ``UNASSIGNED`` row is
preserved so the dashboard can show shards that aren't placed anywhere.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from .client import ElasticsearchClient, format_bytes

_CAT_PATH = "/_cat/allocation"
_CAT_PARAMS = {
    "format": "json",
    "bytes": "b",
    "h": "shards,disk.indices,disk.used,disk.avail,disk.total,disk.percent,node",
}


class AllocationEntry(BaseModel):
    node: str
    shards: Optional[int] = None
    disk_used_bytes: Optional[int] = None
    disk_avail_bytes: Optional[int] = None
    disk_total_bytes: Optional[int] = None
    disk_percent: Optional[float] = None

    @property
    def is_unassigned(self) -> bool:
        return self.node.upper() == "UNASSIGNED"

    @property
    def disk_used_human(self) -> str:
        return format_bytes(self.disk_used_bytes)

    @property
    def disk_total_human(self) -> str:
        return format_bytes(self.disk_total_bytes)

    @property
    def disk_color(self) -> str:
        if self.disk_percent is None:
            return "secondary"
        if self.disk_percent >= 90:
            return "danger"
        if self.disk_percent >= 85:
            return "warning"
        return "success"


class AllocationStatus(BaseModel):
    entries: List[AllocationEntry] = Field(default_factory=list)


def _to_int(value: Any) -> Optional[int]:
    if value in (None, "", "null"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_float(value: Any) -> Optional[float]:
    if value in (None, "", "null"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_row(row: Dict[str, Any]) -> AllocationEntry:
    return AllocationEntry(
        node=row.get("node", "?"),
        shards=_to_int(row.get("shards")),
        disk_used_bytes=_to_int(row.get("disk.used")),
        disk_avail_bytes=_to_int(row.get("disk.avail")),
        disk_total_bytes=_to_int(row.get("disk.total")),
        disk_percent=_to_float(row.get("disk.percent")),
    )


async def collect_allocation(client: ElasticsearchClient) -> AllocationStatus:
    rows = await client.get_json(_CAT_PATH, params=_CAT_PARAMS)
    entries: List[AllocationEntry] = []
    if isinstance(rows, list):
        entries = [_parse_row(row) for row in rows]
    # Assigned nodes first (by shard count desc), unassigned row last.
    entries.sort(
        key=lambda e: (e.is_unassigned, -(e.shards or 0)),
    )
    return AllocationStatus(entries=entries)
