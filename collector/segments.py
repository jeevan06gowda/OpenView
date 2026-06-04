"""Lucene segment analysis collector.

Aggregates segment counts and (where reported) segment memory from
``GET /_nodes/stats/indices/segments``. Using node stats rather than
``/_cat/segments`` keeps the payload small and avoids one row per segment.

Compatibility note: ES 8.x moved most segment data structures off-heap, so
``memory_in_bytes`` is typically ~0 there; the segment *count* remains a useful
signal on all versions (too many small segments hurt search performance).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from .client import ElasticsearchClient, format_bytes

_STATS_PATH = "/_nodes/stats/indices/segments"


class SegmentStats(BaseModel):
    total_count: int = 0
    memory_bytes: int = 0
    node_count: int = 0

    @property
    def memory_human(self) -> str:
        return format_bytes(self.memory_bytes)

    @property
    def avg_per_node(self) -> float:
        if not self.node_count:
            return 0.0
        return round(self.total_count / self.node_count, 1)


async def collect_segments(client: ElasticsearchClient) -> SegmentStats:
    data: Any = await client.get_json(_STATS_PATH)
    nodes = (data or {}).get("nodes") or {}
    total_count = 0
    memory_bytes = 0
    for node in nodes.values():
        seg = ((node or {}).get("indices") or {}).get("segments") or {}
        total_count += seg.get("count") or 0
        memory_bytes += seg.get("memory_in_bytes") or 0
    return SegmentStats(
        total_count=total_count,
        memory_bytes=memory_bytes,
        node_count=len(nodes),
    )
