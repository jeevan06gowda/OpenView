"""Collector package for ES Doctor.

Collectors are responsible for *gathering* raw diagnostic data from an
Elasticsearch cluster (cluster health, node stats, shard allocation, etc.).

The :class:`BaseCollector` defines the abstract contract for richer data
gathering (added incrementally). :mod:`collector.client` provides the concrete,
reusable Elasticsearch HTTP client used for connectivity, version detection and
health-endpoint validation.
"""

from .base import BaseCollector
from .client import (
    ConnectionState,
    ElasticsearchClient,
    ESRequestError,
    ProbeResult,
    format_bytes,
    probe_cluster,
)
from .allocation import AllocationEntry, AllocationStatus, collect_allocation
from .breakers import BreakerStat, CircuitBreakerStats, collect_breakers
from .caches import CacheStats, collect_caches
from .cluster import ClusterHealth, collect_cluster_health
from .diagnostics import Diagnostics, collect_diagnostics
from .indices import IndexInfo, collect_indices
from .long_tasks import (
    LongRunningTask,
    LongRunningTasks,
    collect_long_running_tasks,
)
from .nodes import NodeStats, collect_node_stats
from .recovery import RecoveryShard, RecoveryStatus, collect_recovery
from .segments import SegmentStats, collect_segments
from .shards import UnassignedShard, UnassignedShards, collect_unassigned_shards
from .snapshots import (
    SnapshotInfo,
    SnapshotRepo,
    SnapshotStatus,
    collect_snapshots,
)
from .tasks import PendingTask, PendingTasks, collect_pending_tasks
from .threadpools import ThreadPoolSummary, collect_thread_pools

__all__ = [
    "BaseCollector",
    "ConnectionState",
    "ElasticsearchClient",
    "ESRequestError",
    "ProbeResult",
    "probe_cluster",
    "format_bytes",
    # Core models
    "ClusterHealth",
    "NodeStats",
    "IndexInfo",
    "ThreadPoolSummary",
    "PendingTask",
    "PendingTasks",
    "UnassignedShard",
    "UnassignedShards",
    # Advanced models
    "SnapshotRepo",
    "SnapshotInfo",
    "SnapshotStatus",
    "AllocationEntry",
    "AllocationStatus",
    "SegmentStats",
    "CacheStats",
    "BreakerStat",
    "CircuitBreakerStats",
    "RecoveryShard",
    "RecoveryStatus",
    "LongRunningTask",
    "LongRunningTasks",
    "Diagnostics",
    # Collect functions
    "collect_cluster_health",
    "collect_node_stats",
    "collect_indices",
    "collect_thread_pools",
    "collect_pending_tasks",
    "collect_unassigned_shards",
    "collect_snapshots",
    "collect_allocation",
    "collect_segments",
    "collect_caches",
    "collect_breakers",
    "collect_recovery",
    "collect_long_running_tasks",
    "collect_diagnostics",
]
