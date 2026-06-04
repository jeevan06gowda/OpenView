"""Aggregation layer that runs all collectors for a cluster.

This ties the individual collectors together so the web layer can request a
single :class:`Diagnostics` object. Each section is collected independently and
failures are captured per-section (rather than aborting the whole page), so a
single failing endpoint still lets the rest of the diagnostics render.

No analysis or recommendations are produced here — only collection.
"""

from __future__ import annotations

import asyncio
from typing import Dict, List, Optional

from pydantic import BaseModel, Field

from .allocation import AllocationStatus, collect_allocation
from .breakers import CircuitBreakerStats, collect_breakers
from .caches import CacheStats, collect_caches
from .client import ElasticsearchClient, ESRequestError
from .cluster import ClusterHealth, collect_cluster_health
from .indices import IndexInfo, collect_indices
from .long_tasks import LongRunningTasks, collect_long_running_tasks
from .nodes import NodeStats, collect_node_stats
from .recovery import RecoveryStatus, collect_recovery
from .segments import SegmentStats, collect_segments
from .shards import UnassignedShards, collect_unassigned_shards
from .snapshots import SnapshotStatus, collect_snapshots
from .tasks import PendingTasks, collect_pending_tasks
from .threadpools import ThreadPoolSummary, collect_thread_pools


class Diagnostics(BaseModel):
    """Bundle of all collected data for a single cluster."""

    cluster: Optional[ClusterHealth] = None
    nodes: List[NodeStats] = Field(default_factory=list)
    indices: List[IndexInfo] = Field(default_factory=list)
    thread_pools: Optional[ThreadPoolSummary] = None
    pending_tasks: Optional[PendingTasks] = None
    unassigned_shards: Optional[UnassignedShards] = None

    # Advanced operational checks.
    snapshots: Optional[SnapshotStatus] = None
    allocation: Optional[AllocationStatus] = None
    segments: Optional[SegmentStats] = None
    caches: Optional[CacheStats] = None
    breakers: Optional[CircuitBreakerStats] = None
    recovery: Optional[RecoveryStatus] = None
    long_running_tasks: Optional[LongRunningTasks] = None

    # Maps a section name to a human-readable error if its collection failed.
    errors: Dict[str, str] = Field(default_factory=dict)


async def collect_diagnostics(client: ElasticsearchClient) -> Diagnostics:
    """Run every collector concurrently and assemble a :class:`Diagnostics`.

    Uses ``asyncio.gather(..., return_exceptions=True)`` so one failing section
    never prevents the others from being shown.
    """

    sections = (
        ("cluster", collect_cluster_health),
        ("nodes", collect_node_stats),
        ("indices", collect_indices),
        ("thread_pools", collect_thread_pools),
        ("pending_tasks", collect_pending_tasks),
        ("unassigned_shards", collect_unassigned_shards),
        ("snapshots", collect_snapshots),
        ("allocation", collect_allocation),
        ("segments", collect_segments),
        ("caches", collect_caches),
        ("breakers", collect_breakers),
        ("recovery", collect_recovery),
        ("long_running_tasks", collect_long_running_tasks),
    )

    results = await asyncio.gather(
        *(collector(client) for _, collector in sections),
        return_exceptions=True,
    )

    diagnostics = Diagnostics()
    for (name, _), outcome in zip(sections, results):
        if isinstance(outcome, Exception):
            message = (
                str(outcome)
                if isinstance(outcome, ESRequestError)
                else f"Unexpected error: {outcome}"
            )
            diagnostics.errors[name] = message
            continue
        setattr(diagnostics, name, outcome)

    return diagnostics
