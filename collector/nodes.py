"""Node-level statistics collector.

Reads ``GET /_nodes/stats/os,jvm,fs,process`` and extracts the handful of
metrics engineers reach for first: heap, CPU, disk, load average, JVM GC and
file descriptors. The endpoint shape is stable across ES 6.x/7.x/8.x; fields
that a given node/version does not expose are simply left as ``None``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from .client import ElasticsearchClient

# Metric groups requested from the stats API; limiting them keeps the response
# small and fast.
_STATS_PATH = "/_nodes/stats/os,jvm,fs,process"


class NodeStats(BaseModel):
    """Per-node resource statistics."""

    node_id: str
    name: Optional[str] = None
    roles: List[str] = Field(default_factory=list)

    heap_percent: Optional[int] = Field(
        default=None, description="JVM heap used percentage."
    )
    cpu_percent: Optional[int] = Field(
        default=None, description="OS CPU usage percentage."
    )
    disk_percent: Optional[float] = Field(
        default=None, description="Filesystem used percentage (derived)."
    )
    load_average_1m: Optional[float] = Field(
        default=None, description="1-minute load average."
    )

    young_gc_count: Optional[int] = None
    young_gc_millis: Optional[int] = None
    old_gc_count: Optional[int] = None
    old_gc_millis: Optional[int] = None

    open_file_descriptors: Optional[int] = None
    max_file_descriptors: Optional[int] = None


def _get(d: Any, *keys: str) -> Any:
    """Safely walk nested dicts, returning ``None`` if any key is missing."""
    current = d
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _disk_percent(fs_total: Optional[Dict[str, Any]]) -> Optional[float]:
    """Compute used-disk percentage from fs.total totals."""
    if not isinstance(fs_total, dict):
        return None
    total = fs_total.get("total_in_bytes")
    free = fs_total.get("free_in_bytes")
    if not total or free is None:
        return None
    used = total - free
    return round(used / total * 100, 1)


def _parse_node(node_id: str, node: Dict[str, Any]) -> NodeStats:
    gc_young = _get(node, "jvm", "gc", "collectors", "young") or {}
    gc_old = _get(node, "jvm", "gc", "collectors", "old") or {}
    return NodeStats(
        node_id=node_id,
        name=node.get("name"),
        roles=node.get("roles") or [],
        heap_percent=_get(node, "jvm", "mem", "heap_used_percent"),
        cpu_percent=_get(node, "os", "cpu", "percent"),
        disk_percent=_disk_percent(_get(node, "fs", "total")),
        load_average_1m=_get(node, "os", "cpu", "load_average", "1m"),
        young_gc_count=gc_young.get("collection_count"),
        young_gc_millis=gc_young.get("collection_time_in_millis"),
        old_gc_count=gc_old.get("collection_count"),
        old_gc_millis=gc_old.get("collection_time_in_millis"),
        open_file_descriptors=node.get("process", {}).get(
            "open_file_descriptors"
        ),
        max_file_descriptors=node.get("process", {}).get(
            "max_file_descriptors"
        ),
    )


async def collect_node_stats(client: ElasticsearchClient) -> List[NodeStats]:
    """Fetch per-node stats, sorted by node name for stable display."""
    data = await client.get_json(_STATS_PATH)
    nodes = data.get("nodes") or {}
    result = [_parse_node(node_id, node) for node_id, node in nodes.items()]
    result.sort(key=lambda n: (n.name or n.node_id))
    return result
