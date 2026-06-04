"""Cache and fielddata statistics collector.

Aggregates query cache, request cache and fielddata stats across nodes from
``GET /_nodes/stats/indices/query_cache,request_cache,fielddata``. All three
stat groups exist on ES 6.x/7.x/8.x.

Fielddata is collected here too (it is a memory cache) but surfaced as its own
dashboard section, since fielddata growth/evictions are a common cause of heap
pressure and circuit-breaker trips.
"""

from __future__ import annotations

from typing import Any, Dict

from pydantic import BaseModel

from .client import ElasticsearchClient, format_bytes

_STATS_PATH = "/_nodes/stats/indices/query_cache,request_cache,fielddata"


def _ratio(hit: int, miss: int) -> float:
    total = hit + miss
    if total <= 0:
        return 0.0
    return round(hit / total * 100, 1)


class CacheStats(BaseModel):
    query_cache_memory_bytes: int = 0
    query_cache_hits: int = 0
    query_cache_misses: int = 0
    query_cache_evictions: int = 0

    request_cache_memory_bytes: int = 0
    request_cache_hits: int = 0
    request_cache_misses: int = 0
    request_cache_evictions: int = 0

    fielddata_memory_bytes: int = 0
    fielddata_evictions: int = 0

    # --- query cache helpers ---
    @property
    def query_cache_memory_human(self) -> str:
        return format_bytes(self.query_cache_memory_bytes)

    @property
    def query_cache_hit_ratio(self) -> float:
        return _ratio(self.query_cache_hits, self.query_cache_misses)

    # --- request cache helpers ---
    @property
    def request_cache_memory_human(self) -> str:
        return format_bytes(self.request_cache_memory_bytes)

    @property
    def request_cache_hit_ratio(self) -> float:
        return _ratio(self.request_cache_hits, self.request_cache_misses)

    # --- fielddata helpers ---
    @property
    def fielddata_memory_human(self) -> str:
        return format_bytes(self.fielddata_memory_bytes)


def _add(target: Dict[str, int], src: Dict[str, Any], keys: Dict[str, str]) -> None:
    for dest_key, src_key in keys.items():
        target[dest_key] += src.get(src_key) or 0


async def collect_caches(client: ElasticsearchClient) -> CacheStats:
    data: Any = await client.get_json(_STATS_PATH)
    nodes = (data or {}).get("nodes") or {}

    acc = {
        "qc_mem": 0, "qc_hit": 0, "qc_miss": 0, "qc_evict": 0,
        "rc_mem": 0, "rc_hit": 0, "rc_miss": 0, "rc_evict": 0,
        "fd_mem": 0, "fd_evict": 0,
    }

    for node in nodes.values():
        indices = (node or {}).get("indices") or {}
        qc = indices.get("query_cache") or {}
        rc = indices.get("request_cache") or {}
        fd = indices.get("fielddata") or {}
        _add(acc, qc, {
            "qc_mem": "memory_size_in_bytes", "qc_hit": "hit_count",
            "qc_miss": "miss_count", "qc_evict": "evictions",
        })
        _add(acc, rc, {
            "rc_mem": "memory_size_in_bytes", "rc_hit": "hit_count",
            "rc_miss": "miss_count", "rc_evict": "evictions",
        })
        _add(acc, fd, {
            "fd_mem": "memory_size_in_bytes", "fd_evict": "evictions",
        })

    return CacheStats(
        query_cache_memory_bytes=acc["qc_mem"],
        query_cache_hits=acc["qc_hit"],
        query_cache_misses=acc["qc_miss"],
        query_cache_evictions=acc["qc_evict"],
        request_cache_memory_bytes=acc["rc_mem"],
        request_cache_hits=acc["rc_hit"],
        request_cache_misses=acc["rc_miss"],
        request_cache_evictions=acc["rc_evict"],
        fielddata_memory_bytes=acc["fd_mem"],
        fielddata_evictions=acc["fd_evict"],
    )
