"""Cluster health scoring engine.

Turns the raw :class:`collector.Diagnostics` into a single, easy-to-grasp
health score (0-100) plus an overall status (Healthy / Warning / Critical) and
an itemised list of point deductions explaining *why* the score is what it is.

Philosophy
----------
* Start from a perfect score of 100 and subtract for each problem found.
* Every deduction is explicit and explainable (reason + points + severity), so
  the dashboard can show a transparent breakdown rather than a magic number.
* All thresholds live in module-level constants, making the policy easy to tune
  without touching the logic.
* Missing data never crashes scoring; a section we couldn't collect simply
  contributes no deduction.

This module deliberately contains the *only* opinionated thresholds in the app;
the collectors stay purely factual.
"""

from __future__ import annotations

from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field

from collector import Diagnostics
from .base import Severity

# --------------------------------------------------------------------------
# Tunable policy: thresholds and point weights.
# --------------------------------------------------------------------------

MAX_SCORE = 100

# Per-node resource thresholds (percent).
DISK_WARNING_PCT = 85.0
DISK_CRITICAL_PCT = 90.0
HEAP_WARNING_PCT = 80.0
HEAP_CRITICAL_PCT = 85.0

# Point weights for each kind of problem.
DISK_WARNING_POINTS = 12
DISK_CRITICAL_POINTS = 25
HEAP_WARNING_POINTS = 12
HEAP_CRITICAL_POINTS = 25

CLUSTER_YELLOW_POINTS = 10
CLUSTER_RED_POINTS = 30

UNASSIGNED_POINTS_PER_SHARD = 3
UNASSIGNED_POINTS_CAP = 30
UNASSIGNED_CRITICAL_COUNT = 10  # at/above this, treat as critical

PENDING_POINTS_PER_TASK = 1
PENDING_POINTS_CAP = 15
PENDING_CRITICAL_COUNT = 50

REJECTION_POINTS_CAP = 20
REJECTION_CRITICAL_COUNT = 100

SNAPSHOT_POINTS_PER_FAILURE = 10
SNAPSHOT_POINTS_CAP = 20

BREAKER_POINTS_CAP = 15
BREAKER_CRITICAL_TRIPS = 25

LONG_TASK_POINTS_PER_TASK = 3
LONG_TASK_POINTS_CAP = 12

# Score thresholds that map a numeric score to a status band.
HEALTHY_MIN_SCORE = 80
WARNING_MIN_SCORE = 50


class HealthStatus(str, Enum):
    """Overall health band derived from the score."""

    HEALTHY = "healthy"
    WARNING = "warning"
    CRITICAL = "critical"


class Deduction(BaseModel):
    """A single scoring penalty with a human-readable explanation."""

    category: str = Field(description="Grouping, e.g. 'Disk', 'Heap'.")
    points: int = Field(description="Points subtracted from the score.")
    severity: Severity = Field(default=Severity.WARNING)
    detail: str = Field(default="", description="Why the points were deducted.")


class HealthScore(BaseModel):
    """The computed score, status and supporting deductions."""

    score: int = Field(description="Health score from 0 (worst) to 100 (best).")
    status: HealthStatus
    deductions: List[Deduction] = Field(default_factory=list)

    @property
    def status_label(self) -> str:
        return self.status.value.capitalize()

    @property
    def color(self) -> str:
        """Bootstrap contextual colour for the status."""
        return {
            HealthStatus.HEALTHY: "success",
            HealthStatus.WARNING: "warning",
            HealthStatus.CRITICAL: "danger",
        }[self.status]

    @property
    def hex_color(self) -> str:
        """Hex colour (for the CSS gauge) matching :pyattr:`color`."""
        return {
            HealthStatus.HEALTHY: "#198754",
            HealthStatus.WARNING: "#ffc107",
            HealthStatus.CRITICAL: "#dc3545",
        }[self.status]

    @property
    def total_deducted(self) -> int:
        return sum(d.points for d in self.deductions)


def _status_for_score(score: int) -> HealthStatus:
    if score >= HEALTHY_MIN_SCORE:
        return HealthStatus.HEALTHY
    if score >= WARNING_MIN_SCORE:
        return HealthStatus.WARNING
    return HealthStatus.CRITICAL


def _score_cluster_status(diagnostics: Diagnostics) -> Optional[Deduction]:
    cluster = diagnostics.cluster
    if not cluster or not cluster.status:
        return None
    status = cluster.status.lower()
    if status == "red":
        return Deduction(
            category="Cluster status",
            points=CLUSTER_RED_POINTS,
            severity=Severity.CRITICAL,
            detail="Cluster status is RED (one or more primary shards "
            "unavailable).",
        )
    if status == "yellow":
        return Deduction(
            category="Cluster status",
            points=CLUSTER_YELLOW_POINTS,
            severity=Severity.WARNING,
            detail="Cluster status is YELLOW (one or more replica shards "
            "unassigned).",
        )
    return None


def _score_disk(diagnostics: Diagnostics) -> Optional[Deduction]:
    values = [
        (n.name or n.node_id, n.disk_percent)
        for n in diagnostics.nodes
        if n.disk_percent is not None
    ]
    if not values:
        return None
    worst_node, worst = max(values, key=lambda nv: nv[1])
    over_warn = [name for name, v in values if v >= DISK_WARNING_PCT]
    if worst >= DISK_CRITICAL_PCT:
        return Deduction(
            category="Disk",
            points=DISK_CRITICAL_POINTS,
            severity=Severity.CRITICAL,
            detail=f"Disk usage critical: {worst:.0f}% on '{worst_node}' "
            f"({len(over_warn)} node(s) above {DISK_WARNING_PCT:.0f}%).",
        )
    if worst >= DISK_WARNING_PCT:
        return Deduction(
            category="Disk",
            points=DISK_WARNING_POINTS,
            severity=Severity.WARNING,
            detail=f"Disk usage high: {worst:.0f}% on '{worst_node}'.",
        )
    return None


def _score_heap(diagnostics: Diagnostics) -> Optional[Deduction]:
    values = [
        (n.name or n.node_id, n.heap_percent)
        for n in diagnostics.nodes
        if n.heap_percent is not None
    ]
    if not values:
        return None
    worst_node, worst = max(values, key=lambda nv: nv[1])
    over_warn = [name for name, v in values if v >= HEAP_WARNING_PCT]
    if worst >= HEAP_CRITICAL_PCT:
        return Deduction(
            category="Heap",
            points=HEAP_CRITICAL_POINTS,
            severity=Severity.CRITICAL,
            detail=f"JVM heap critical: {worst:.0f}% on '{worst_node}' "
            f"({len(over_warn)} node(s) above {HEAP_WARNING_PCT:.0f}%).",
        )
    if worst >= HEAP_WARNING_PCT:
        return Deduction(
            category="Heap",
            points=HEAP_WARNING_POINTS,
            severity=Severity.WARNING,
            detail=f"JVM heap high: {worst:.0f}% on '{worst_node}'.",
        )
    return None


def _score_unassigned(diagnostics: Diagnostics) -> Optional[Deduction]:
    shards = diagnostics.unassigned_shards
    if not shards or not shards.count:
        return None
    count = shards.count
    points = min(UNASSIGNED_POINTS_CAP, count * UNASSIGNED_POINTS_PER_SHARD)
    has_primary = any(s.primary for s in shards.shards)
    critical = has_primary or count >= UNASSIGNED_CRITICAL_COUNT
    detail = f"{count} unassigned shard(s)."
    if has_primary:
        detail += " Includes unassigned PRIMARY shard(s)."
    return Deduction(
        category="Unassigned shards",
        points=points,
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        detail=detail,
    )


def _score_pending(diagnostics: Diagnostics) -> Optional[Deduction]:
    pending = diagnostics.pending_tasks
    if not pending or not pending.count:
        return None
    count = pending.count
    points = min(PENDING_POINTS_CAP, count * PENDING_POINTS_PER_TASK)
    critical = count >= PENDING_CRITICAL_COUNT
    return Deduction(
        category="Pending tasks",
        points=points,
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        detail=f"{count} pending cluster task(s) queued.",
    )


def _score_rejections(diagnostics: Diagnostics) -> Optional[Deduction]:
    tp = diagnostics.thread_pools
    if not tp:
        return None
    total = tp.search_rejected + tp.write_rejected + tp.bulk_rejected
    if total <= 0:
        return None
    points = min(REJECTION_POINTS_CAP, total)
    critical = total >= REJECTION_CRITICAL_COUNT
    return Deduction(
        category="Thread pool rejections",
        points=points,
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        detail=(
            f"{total} rejection(s) "
            f"(search={tp.search_rejected}, write={tp.write_rejected}, "
            f"bulk={tp.bulk_rejected})."
        ),
    )


def _score_snapshots(
    diagnostics: Diagnostics, override: Optional[int]
) -> Optional[Deduction]:
    """Deduct for failed/partial snapshots in the recent history."""
    failed = override
    if failed is None:
        failed = (
            diagnostics.snapshots.failed_count if diagnostics.snapshots else 0
        )
    if not failed:
        return None
    points = min(SNAPSHOT_POINTS_CAP, failed * SNAPSHOT_POINTS_PER_FAILURE)
    return Deduction(
        category="Failed snapshots",
        points=points,
        severity=Severity.CRITICAL,
        detail=f"{failed} recent snapshot(s) failed or completed partially.",
    )


def _score_breakers(diagnostics: Diagnostics) -> Optional[Deduction]:
    """Deduct when circuit breakers have tripped (heap protection events)."""
    breakers = diagnostics.breakers
    if not breakers or breakers.total_tripped <= 0:
        return None
    trips = breakers.total_tripped
    points = min(BREAKER_POINTS_CAP, trips)
    critical = trips >= BREAKER_CRITICAL_TRIPS
    return Deduction(
        category="Circuit breakers",
        points=points,
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        detail=f"Circuit breakers tripped {trips} time(s); requests were "
        "rejected to protect the heap.",
    )


def _score_long_tasks(diagnostics: Diagnostics) -> Optional[Deduction]:
    """Deduct for tasks running longer than the long-running threshold."""
    lrt = diagnostics.long_running_tasks
    if not lrt or not lrt.count:
        return None
    points = min(LONG_TASK_POINTS_CAP, lrt.count * LONG_TASK_POINTS_PER_TASK)
    return Deduction(
        category="Long-running tasks",
        points=points,
        severity=Severity.WARNING,
        detail=f"{lrt.count} task(s) running longer than expected.",
    )


def score_health(
    diagnostics: Diagnostics, *, failed_snapshots: Optional[int] = None
) -> HealthScore:
    """Compute the :class:`HealthScore` for the given diagnostics.

    ``failed_snapshots`` overrides the count derived from the snapshot
    collector; leave it as ``None`` to use the collected value.
    """

    rules = (
        _score_cluster_status(diagnostics),
        _score_disk(diagnostics),
        _score_heap(diagnostics),
        _score_unassigned(diagnostics),
        _score_pending(diagnostics),
        _score_rejections(diagnostics),
        _score_snapshots(diagnostics, failed_snapshots),
        _score_breakers(diagnostics),
        _score_long_tasks(diagnostics),
    )

    deductions = [d for d in rules if d is not None]
    # Show the most impactful problems first.
    deductions.sort(key=lambda d: d.points, reverse=True)

    raw = MAX_SCORE - sum(d.points for d in deductions)
    score = max(0, min(MAX_SCORE, raw))

    return HealthScore(
        score=score,
        status=_status_for_score(score),
        deductions=deductions,
    )
