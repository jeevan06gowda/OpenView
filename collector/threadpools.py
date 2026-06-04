"""Thread pool statistics collector.

Reads ``GET /_cat/thread_pool`` and aggregates queue and rejection counts for
the pools engineers watch most: ``search``, ``write`` and ``bulk``.

Version note: the ``bulk`` pool was renamed to ``write`` in ES 6.3+. We fetch
*all* pools and pick out the ones we care about, so this works whether the
cluster exposes ``bulk``, ``write`` or both, without ever requesting a pool
name that might 404.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel

from .client import ElasticsearchClient

_CAT_PATH = "/_cat/thread_pool"
_CAT_PARAMS = {"format": "json", "h": "node_name,name,active,queue,rejected"}

_TRACKED_POOLS = ("search", "write", "bulk")


class ThreadPoolSummary(BaseModel):
    """Cluster-wide queue/rejection totals for the tracked pools."""

    search_queue: int = 0
    search_rejected: int = 0
    write_queue: int = 0
    write_rejected: int = 0
    bulk_queue: int = 0
    bulk_rejected: int = 0

    def rows(self) -> List[Dict[str, Any]]:
        """Return the summary as table-ready rows for the template."""
        return [
            {"pool": "search", "queue": self.search_queue,
             "rejected": self.search_rejected},
            {"pool": "write", "queue": self.write_queue,
             "rejected": self.write_rejected},
            {"pool": "bulk", "queue": self.bulk_queue,
             "rejected": self.bulk_rejected},
        ]


def _to_int(value: Any) -> int:
    if value in (None, "", "null"):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


async def collect_thread_pools(
    client: ElasticsearchClient,
) -> ThreadPoolSummary:
    """Aggregate queue/rejected counts across nodes for tracked pools."""
    rows = await client.get_json(_CAT_PATH, params=_CAT_PARAMS)
    totals: Dict[str, Dict[str, int]] = {
        pool: {"queue": 0, "rejected": 0} for pool in _TRACKED_POOLS
    }

    if isinstance(rows, list):
        for row in rows:
            name: Optional[str] = row.get("name")
            if name in totals:
                totals[name]["queue"] += _to_int(row.get("queue"))
                totals[name]["rejected"] += _to_int(row.get("rejected"))

    return ThreadPoolSummary(
        search_queue=totals["search"]["queue"],
        search_rejected=totals["search"]["rejected"],
        write_queue=totals["write"]["queue"],
        write_rejected=totals["write"]["rejected"],
        bulk_queue=totals["bulk"]["queue"],
        bulk_rejected=totals["bulk"]["rejected"],
    )
