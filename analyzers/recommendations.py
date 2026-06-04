"""Recommendation engine.

Translates the collected :class:`collector.Diagnostics` into plain-English,
actionable recommendations aimed at *junior engineers*: each recommendation
explains what triggered it, why it matters, and a concrete checklist of next
steps (including the relevant — generic — Elasticsearch APIs to look at).

The trigger thresholds are imported from :mod:`analyzers.scoring` so the
recommendations stay perfectly in sync with the health score: if an issue
costs points, it also produces guidance, and vice-versa.

No environment-specific data is referenced here; the API paths mentioned (e.g.
``GET /_nodes/hot_threads``) are standard Elasticsearch endpoints that apply to
any cluster.
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field

from collector import Diagnostics

from .base import Severity
from .scoring import (
    DISK_CRITICAL_PCT,
    DISK_WARNING_PCT,
    HEAP_CRITICAL_PCT,
    HEAP_WARNING_PCT,
    PENDING_CRITICAL_COUNT,
    REJECTION_CRITICAL_COUNT,
    UNASSIGNED_CRITICAL_COUNT,
)


class RecommendationAction(BaseModel):
    """A single suggested next step."""

    label: str = Field(description="Short imperative action, e.g. 'Check JVM GC'.")
    hint: str = Field(
        default="",
        description="Optional one-line explanation or API to run.",
    )


class Recommendation(BaseModel):
    """A grouped set of next steps for one detected issue."""

    category: str = Field(description="Issue category, e.g. 'Heap'.")
    title: str = Field(description="Human-readable headline.")
    severity: Severity = Field(default=Severity.WARNING)
    summary: str = Field(default="", description="What triggered this and why.")
    actions: List[RecommendationAction] = Field(default_factory=list)

    @property
    def color(self) -> str:
        """Bootstrap alert colour for this recommendation's severity."""
        return {
            Severity.CRITICAL: "danger",
            Severity.WARNING: "warning",
            Severity.INFO: "info",
            Severity.OK: "success",
        }.get(self.severity, "secondary")

    @property
    def icon(self) -> str:
        """Bootstrap icon name matching the severity."""
        return {
            Severity.CRITICAL: "exclamation-octagon-fill",
            Severity.WARNING: "exclamation-triangle-fill",
            Severity.INFO: "info-circle-fill",
            Severity.OK: "check-circle-fill",
        }.get(self.severity, "info-circle")


def _worst_node(values):
    """Return ``(name, value)`` for the highest value, or ``None``."""
    if not values:
        return None
    return max(values, key=lambda nv: nv[1])


def _heap_recommendation(diag: Diagnostics) -> Optional[Recommendation]:
    values = [
        (n.name or n.node_id, n.heap_percent)
        for n in diag.nodes
        if n.heap_percent is not None
    ]
    worst = _worst_node(values)
    if not worst or worst[1] < HEAP_WARNING_PCT:
        return None
    name, pct = worst
    critical = pct >= HEAP_CRITICAL_PCT
    return Recommendation(
        category="Heap",
        title="High JVM Heap Usage",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        summary=(
            f"Node '{name}' is using {pct:.0f}% of its JVM heap. Sustained "
            "high heap leads to long GC pauses, node instability and "
            "circuit-breaker errors."
        ),
        actions=[
            RecommendationAction(
                label="Check JVM GC",
                hint="Look for frequent/long old-GC collections in node stats "
                "(GET /_nodes/stats/jvm).",
            ),
            RecommendationAction(
                label="Check Hot Threads",
                hint="Identify what's burning CPU/heap: GET /_nodes/hot_threads.",
            ),
            RecommendationAction(
                label="Review Aggregations",
                hint="Heavy aggregations or large bucket counts can blow up "
                "heap; review recent expensive queries.",
            ),
            RecommendationAction(
                label="Review Fielddata & Circuit Breakers",
                hint="Check fielddata and request breakers: "
                "GET /_nodes/stats/breaker.",
            ),
        ],
    )


def _disk_recommendation(diag: Diagnostics) -> Optional[Recommendation]:
    values = [
        (n.name or n.node_id, n.disk_percent)
        for n in diag.nodes
        if n.disk_percent is not None
    ]
    worst = _worst_node(values)
    if not worst or worst[1] < DISK_WARNING_PCT:
        return None
    name, pct = worst
    critical = pct >= DISK_CRITICAL_PCT
    return Recommendation(
        category="Disk",
        title="High Disk Usage",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        summary=(
            f"Node '{name}' disk is {pct:.0f}% full. Crossing the flood-stage "
            "watermark makes indices read-only and blocks shard allocation."
        ),
        actions=[
            RecommendationAction(
                label="Check Watermarks",
                hint="Review cluster.routing.allocation.disk.watermark.* "
                "settings: GET /_cluster/settings?include_defaults=true.",
            ),
            RecommendationAction(
                label="Review Allocation",
                hint="See where shards sit and disk per node: "
                "GET /_cat/allocation?v.",
            ),
            RecommendationAction(
                label="Review Large Indices",
                hint="Find space hogs (GET /_cat/indices?v&s=store.size:desc) "
                "and delete/close/shrink or use ILM.",
            ),
        ],
    )


def _unassigned_recommendation(diag: Diagnostics) -> Optional[Recommendation]:
    shards = diag.unassigned_shards
    if not shards or not shards.count:
        return None
    has_primary = any(s.primary for s in shards.shards)
    critical = has_primary or shards.count >= UNASSIGNED_CRITICAL_COUNT
    summary = f"{shards.count} shard(s) are unassigned."
    if has_primary:
        summary += (
            " At least one is a PRIMARY shard, so some data is currently "
            "unavailable."
        )
    else:
        summary += " These are replicas, so data is available but not redundant."
    return Recommendation(
        category="Unassigned shards",
        title="Unassigned Shards",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        summary=summary,
        actions=[
            RecommendationAction(
                label="Check Allocation Explain API",
                hint="Ask ES why a shard won't allocate: "
                "GET /_cluster/allocation/explain.",
            ),
            RecommendationAction(
                label="Review Node Availability",
                hint="Confirm all expected nodes are present: "
                "GET /_cat/nodes?v.",
            ),
            RecommendationAction(
                label="Check Disk Watermarks",
                hint="Full disks block allocation — verify free space on each "
                "node.",
            ),
        ],
    )


def _search_rejection_recommendation(
    diag: Diagnostics,
) -> Optional[Recommendation]:
    tp = diag.thread_pools
    if not tp or tp.search_rejected <= 0:
        return None
    critical = tp.search_rejected >= REJECTION_CRITICAL_COUNT
    return Recommendation(
        category="Search rejections",
        title="Search Thread Pool Rejections",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        summary=(
            f"{tp.search_rejected} search request(s) were rejected. The search "
            "thread pool queue is overflowing, so clients are seeing errors."
        ),
        actions=[
            RecommendationAction(
                label="Review Slow Queries",
                hint="Enable/inspect the slow log and look for expensive "
                "queries.",
            ),
            RecommendationAction(
                label="Review Search Thread Pools",
                hint="Check per-node queue/rejected counts: "
                "GET /_cat/thread_pool/search?v.",
            ),
            RecommendationAction(
                label="Review Shard Counts",
                hint="Too many small shards multiply search work; consolidate "
                "with fewer shards or _forcemerge.",
            ),
        ],
    )


def _write_rejection_recommendation(
    diag: Diagnostics,
) -> Optional[Recommendation]:
    tp = diag.thread_pools
    if not tp:
        return None
    total = tp.write_rejected + tp.bulk_rejected
    if total <= 0:
        return None
    critical = total >= REJECTION_CRITICAL_COUNT
    return Recommendation(
        category="Write rejections",
        title="Write / Bulk Thread Pool Rejections",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        summary=(
            f"{total} indexing request(s) were rejected "
            f"(write={tp.write_rejected}, bulk={tp.bulk_rejected}). Indexing "
            "pressure is exceeding what the cluster can absorb."
        ),
        actions=[
            RecommendationAction(
                label="Review Indexing Rate & Bulk Size",
                hint="Smaller, steadier bulk requests with backoff often help.",
            ),
            RecommendationAction(
                label="Review Write Thread Pool",
                hint="Inspect queue/rejected per node: "
                "GET /_cat/thread_pool/write?v.",
            ),
            RecommendationAction(
                label="Reduce Refresh Pressure",
                hint="Consider a larger refresh_interval on heavy-write "
                "indices to cut overhead.",
            ),
        ],
    )


def _pending_tasks_recommendation(
    diag: Diagnostics,
) -> Optional[Recommendation]:
    pending = diag.pending_tasks
    if not pending or not pending.count:
        return None
    critical = pending.count >= PENDING_CRITICAL_COUNT
    return Recommendation(
        category="Pending tasks",
        title="Pending Cluster Tasks",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        summary=(
            f"{pending.count} cluster task(s) are queued. A growing queue "
            "usually means the master node is overloaded or slow."
        ),
        actions=[
            RecommendationAction(
                label="Check Master Node Health",
                hint="Verify the elected master and its load: "
                "GET /_cat/master?v and node stats.",
            ),
            RecommendationAction(
                label="Inspect the Pending Queue",
                hint="See what's stuck and for how long: "
                "GET /_cluster/pending_tasks.",
            ),
            RecommendationAction(
                label="Look for Large Cluster-State Changes",
                hint="Mass index creation/mapping updates can flood the "
                "master; batch or slow them down.",
            ),
        ],
    )


def _snapshot_recommendation(diag: Diagnostics) -> Optional[Recommendation]:
    snaps = diag.snapshots
    if not snaps or not snaps.failed_count:
        return None
    return Recommendation(
        category="Snapshots",
        title="Failed Snapshots",
        severity=Severity.CRITICAL,
        summary=(
            f"{snaps.failed_count} recent snapshot(s) failed or completed "
            "partially. Backups may be incomplete, putting recovery at risk."
        ),
        actions=[
            RecommendationAction(
                label="Review Snapshot Status",
                hint="Inspect the failing snapshot's shard failures: "
                "GET /_snapshot/<repo>/<snapshot>/_status.",
            ),
            RecommendationAction(
                label="Verify the Repository",
                hint="Confirm the repo is reachable/writable: "
                "POST /_snapshot/<repo>/_verify.",
            ),
            RecommendationAction(
                label="Check Underlying Storage",
                hint="Most failures are storage/permissions/network issues to "
                "the snapshot backend (S3, NFS, etc.).",
            ),
        ],
    )


def _breaker_recommendation(diag: Diagnostics) -> Optional[Recommendation]:
    breakers = diag.breakers
    if not breakers or breakers.total_tripped <= 0:
        return None
    tripped = [b for b in breakers.breakers if b.tripped]
    names = ", ".join(f"{b.name} ({b.tripped})" for b in tripped) or "unknown"
    return Recommendation(
        category="Circuit breakers",
        title="Circuit Breakers Tripping",
        severity=Severity.WARNING,
        summary=(
            f"Circuit breakers tripped {breakers.total_tripped} time(s) "
            f"[{names}]. ES is rejecting requests to avoid running out of heap."
        ),
        actions=[
            RecommendationAction(
                label="Review Breaker Stats",
                hint="See which breaker and how close to its limit: "
                "GET /_nodes/stats/breaker.",
            ),
            RecommendationAction(
                label="Reduce Request Size",
                hint="Large requests/aggregations trip the request breaker; "
                "page results and trim aggregation sizes.",
            ),
            RecommendationAction(
                label="Address Fielddata / Heap",
                hint="If the fielddata breaker trips, prefer doc_values and "
                "avoid text fielddata; otherwise add heap/nodes.",
            ),
        ],
    )


def _fielddata_recommendation(diag: Diagnostics) -> Optional[Recommendation]:
    caches = diag.caches
    if not caches or caches.fielddata_evictions <= 0:
        return None
    return Recommendation(
        category="Fielddata",
        title="Fielddata Evictions",
        severity=Severity.WARNING,
        summary=(
            f"{caches.fielddata_evictions} fielddata eviction(s) detected "
            f"({caches.fielddata_memory_human} in use). Fielddata churn drives "
            "heap pressure and slow aggregations/sorts on text fields."
        ),
        actions=[
            RecommendationAction(
                label="Prefer doc_values / keyword",
                hint="Aggregate/sort on keyword sub-fields instead of enabling "
                "fielddata on text fields.",
            ),
            RecommendationAction(
                label="Review Fielddata Usage",
                hint="See which fields consume fielddata: "
                "GET /_nodes/stats/indices/fielddata?fields=*.",
            ),
            RecommendationAction(
                label="Clear Fielddata Cache",
                hint="Temporary relief only: POST /<index>/_cache/clear"
                "?fielddata=true.",
            ),
        ],
    )


def _recovery_recommendation(diag: Diagnostics) -> Optional[Recommendation]:
    rec = diag.recovery
    if not rec or not rec.count:
        return None
    return Recommendation(
        category="Recovery",
        title="Shard Recoveries In Progress",
        severity=Severity.INFO,
        summary=(
            f"{rec.count} shard recovery(ies) are currently active. This is "
            "normal during restarts/rebalancing, but stuck recoveries delay a "
            "return to green."
        ),
        actions=[
            RecommendationAction(
                label="Monitor Recovery Progress",
                hint="Watch percent-complete per shard: "
                "GET /_cat/recovery?active_only=true&v.",
            ),
            RecommendationAction(
                label="Check Recovery Throttling",
                hint="indices.recovery.max_bytes_per_sec may be limiting "
                "speed: GET /_cluster/settings.",
            ),
        ],
    )


def _long_task_recommendation(diag: Diagnostics) -> Optional[Recommendation]:
    lrt = diag.long_running_tasks
    if not lrt or not lrt.count:
        return None
    top = lrt.tasks[0]
    return Recommendation(
        category="Long-running tasks",
        title="Long-Running Tasks",
        severity=Severity.WARNING,
        summary=(
            f"{lrt.count} task(s) have run longer than "
            f"{lrt.threshold_ms // 1000}s (slowest: '{top.action}' for "
            f"{top.running_time_human}). These can hold resources and slow the "
            "cluster."
        ),
        actions=[
            RecommendationAction(
                label="Inspect Running Tasks",
                hint="List detailed tasks and their durations: "
                "GET /_tasks?detailed=true.",
            ),
            RecommendationAction(
                label="Cancel a Runaway Task",
                hint="If safe and cancellable: POST /_tasks/<task_id>/_cancel.",
            ),
            RecommendationAction(
                label="Review Expensive Operations",
                hint="Reindex, force-merge and scroll/search jobs are common "
                "culprits; schedule them off-peak.",
            ),
        ],
    )


def _cluster_red_recommendation(diag: Diagnostics) -> Optional[Recommendation]:
    cluster = diag.cluster
    if not cluster or (cluster.status or "").lower() != "red":
        return None
    return Recommendation(
        category="Cluster status",
        title="Cluster Status is RED",
        severity=Severity.CRITICAL,
        summary=(
            "At least one primary shard is unassigned, so part of your data is "
            "unavailable. This needs attention before anything else."
        ),
        actions=[
            RecommendationAction(
                label="Check Allocation Explain API",
                hint="Find the blocked primary and the reason: "
                "GET /_cluster/allocation/explain.",
            ),
            RecommendationAction(
                label="Review Node Availability",
                hint="A node that left may hold the only primary copy: "
                "GET /_cat/nodes?v.",
            ),
            RecommendationAction(
                label="Consider Restoring from Snapshot",
                hint="If a primary is truly lost, restoring the index may be "
                "the fastest path back to green.",
            ),
        ],
    )


# Ordered so the most fundamental issues are generated first; the final list is
# additionally sorted by severity for display.
_GENERATORS = (
    _cluster_red_recommendation,
    _unassigned_recommendation,
    _disk_recommendation,
    _heap_recommendation,
    _snapshot_recommendation,
    _breaker_recommendation,
    _search_rejection_recommendation,
    _write_rejection_recommendation,
    _pending_tasks_recommendation,
    _fielddata_recommendation,
    _long_task_recommendation,
    _recovery_recommendation,
)

_SEVERITY_RANK = {
    Severity.CRITICAL: 0,
    Severity.WARNING: 1,
    Severity.INFO: 2,
    Severity.OK: 3,
}


def build_recommendations(diagnostics: Diagnostics) -> List[Recommendation]:
    """Produce the full, severity-sorted list of recommendations.

    Returns an empty list when nothing is wrong — the UI then shows an
    "all clear" message instead of cards.
    """

    recs = [r for gen in _GENERATORS if (r := gen(diagnostics)) is not None]
    recs.sort(key=lambda r: _SEVERITY_RANK.get(r.severity, 99))
    return recs
