"""Node-level statistics collector.

Reads ``GET /_nodes/stats/os,jvm,fs,process`` and extracts the handful of
metrics engineers reach for first: heap, CPU, disk, load average, JVM GC and
file descriptors. The endpoint shape is stable across ES 6.x/7.x/8.x; fields
that a given node/version does not expose are simply left as ``None``.

It also enriches each node with:

* whether it is the currently elected master (``GET /_cat/master``), and
* how many shards it holds (``GET /_cat/allocation``),

both fetched once for the whole cluster. These calls are best-effort: if they
fail (permissions, version quirks) the extra fields are simply left empty.
"""

from __future__ import annotations

import asyncio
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

    is_master: bool = Field(
        default=False, description="True if this is the elected master."
    )
    shards: Optional[int] = Field(
        default=None, description="Number of shards allocated to this node."
    )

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

    @property
    def role_categories(self) -> List[str]:
        """Coarse role buckets used by the UI filters.

        Maps granular 8.x roles (``data_hot``, ``data_content``, ...) down to
        ``data``/``master``/``ingest``. A node with none of those is treated as
        a ``coordinating`` (coordinating-only) node.
        """

        roles = [str(r).lower() for r in self.roles]
        cats: List[str] = []
        if any(r == "data" or r.startswith("data_") for r in roles):
            cats.append("data")
        if "master" in roles:
            cats.append("master")
        if "ingest" in roles:
            cats.append("ingest")
        if not cats:
            cats.append("coordinating")
        return cats

    @property
    def roles_display(self) -> str:
        return ", ".join(self.roles) if self.roles else "coordinating"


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


def _to_int(value: Any) -> Optional[int]:
    if value in (None, "", "null"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_node(node_id: str, node: Dict[str, Any]) -> NodeStats:
    gc_young = _get(node, "jvm", "gc", "collectors", "young") or {}
    gc_old = _get(node, "jvm", "gc", "collectors", "old") or {}
    process = node.get("process") if isinstance(node.get("process"), dict) else {}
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
        open_file_descriptors=process.get("open_file_descriptors"),
        max_file_descriptors=process.get("max_file_descriptors"),
    )


def _master_id(cat_master: Any) -> Optional[str]:
    """Extract the elected master's node id from ``_cat/master`` output."""
    if isinstance(cat_master, list) and cat_master:
        first = cat_master[0]
        if isinstance(first, dict):
            return first.get("id") or None
    return None


def _shards_by_node_name(cat_allocation: Any) -> Dict[str, int]:
    """Map node name -> shard count from ``_cat/allocation`` output."""
    mapping: Dict[str, int] = {}
    if not isinstance(cat_allocation, list):
        return mapping
    for row in cat_allocation:
        if not isinstance(row, dict):
            continue
        name = row.get("node")
        if not name or name == "UNASSIGNED":
            continue
        count = _to_int(row.get("shards"))
        if count is not None:
            mapping[name] = count
    return mapping


async def _safe(client: ElasticsearchClient, path: str, params=None) -> Any:
    """Run a GET that should never abort node collection on failure."""
    try:
        return await client.get_json(path, params=params)
    except Exception:
        return None


async def collect_node_stats(client: ElasticsearchClient) -> List[NodeStats]:
    """Fetch per-node stats enriched with master + shard info."""
    stats_data, cat_master, cat_alloc = await asyncio.gather(
        client.get_json(_STATS_PATH),
        _safe(client, "/_cat/master", params={"format": "json"}),
        _safe(
            client,
            "/_cat/allocation",
            params={"format": "json", "bytes": "b"},
        ),
    )

    nodes = (stats_data or {}).get("nodes") or {}
    master_id = _master_id(cat_master)
    shard_map = _shards_by_node_name(cat_alloc)

    result: List[NodeStats] = []
    for node_id, node in nodes.items():
        if not isinstance(node, dict):
            continue
        parsed = _parse_node(node_id, node)
        parsed.is_master = master_id is not None and node_id == master_id
        if parsed.name and parsed.name in shard_map:
            parsed.shards = shard_map[parsed.name]
        result.append(parsed)

    result.sort(key=lambda n: (n.name or n.node_id))
    return result
