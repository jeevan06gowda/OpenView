"""Circuit breaker statistics collector.

Aggregates per-breaker stats across nodes from ``GET /_nodes/stats/breaker``.
Circuit breakers (parent, fielddata, request, in_flight_requests, accounting)
guard the JVM heap; a rising ``tripped`` count means requests are being
rejected to prevent OOM.

Compatibility note: the ``accounting`` breaker arrived in ES 7.0, so it simply
won't appear on 6.x — we report whatever breakers the cluster exposes.
"""

from __future__ import annotations

from typing import Any, Dict, List

from pydantic import BaseModel, Field

from .client import ElasticsearchClient, format_bytes

_STATS_PATH = "/_nodes/stats/breaker"


class BreakerStat(BaseModel):
    name: str
    tripped: int = 0
    estimated_bytes: int = 0
    limit_bytes: int = 0

    @property
    def estimated_human(self) -> str:
        return format_bytes(self.estimated_bytes)

    @property
    def limit_human(self) -> str:
        return format_bytes(self.limit_bytes)

    @property
    def used_percent(self) -> float:
        if not self.limit_bytes:
            return 0.0
        return round(self.estimated_bytes / self.limit_bytes * 100, 1)


class CircuitBreakerStats(BaseModel):
    breakers: List[BreakerStat] = Field(default_factory=list)
    total_tripped: int = 0


async def collect_breakers(client: ElasticsearchClient) -> CircuitBreakerStats:
    data: Any = await client.get_json(_STATS_PATH)
    nodes = (data or {}).get("nodes") or {}

    agg: Dict[str, Dict[str, int]] = {}
    for node in nodes.values():
        breakers = (node or {}).get("breakers") or {}
        for name, body in breakers.items():
            entry = agg.setdefault(
                name, {"tripped": 0, "estimated": 0, "limit": 0}
            )
            entry["tripped"] += body.get("tripped") or 0
            entry["estimated"] += body.get("estimated_size_in_bytes") or 0
            entry["limit"] += body.get("limit_size_in_bytes") or 0

    breakers = [
        BreakerStat(
            name=name,
            tripped=vals["tripped"],
            estimated_bytes=vals["estimated"],
            limit_bytes=vals["limit"],
        )
        for name, vals in sorted(agg.items())
    ]
    total_tripped = sum(b.tripped for b in breakers)
    return CircuitBreakerStats(breakers=breakers, total_tripped=total_tripped)
