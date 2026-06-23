"""Per-cluster scan locking.

Collecting diagnostics from a cluster ("a scan") is relatively expensive and
hits many Elasticsearch endpoints. Allowing several simultaneous scans of the
*same* cluster wastes resources and can amplify load on a cluster that may
already be unhealthy.

This module guarantees that at most one scan runs per cluster at a time. If a
scan is already in progress for a given cluster, :func:`cluster_scan_guard`
raises :class:`ScanInProgress` immediately (it does **not** queue), so callers
can return a fast ``409 Conflict`` instead of piling up work.

Locks are per-cluster and created on demand. Different clusters scan
concurrently without contention.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator, Dict


class ScanInProgress(RuntimeError):
    """Raised when a scan is requested for a cluster already being scanned."""

    def __init__(self, cluster_id: str) -> None:
        self.cluster_id = cluster_id
        super().__init__(
            f"A diagnostics scan is already running for cluster "
            f"'{cluster_id}'. Please wait for it to finish."
        )


# One lock per cluster id. asyncio.Lock is not safe to share across event
# loops, but within a single running app there is exactly one loop.
_locks: Dict[str, asyncio.Lock] = {}


def _lock_for(cluster_id: str) -> asyncio.Lock:
    lock = _locks.get(cluster_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[cluster_id] = lock
    return lock


@asynccontextmanager
async def cluster_scan_guard(cluster_id: str) -> AsyncIterator[None]:
    """Async context manager that serialises scans of ``cluster_id``.

    Raises :class:`ScanInProgress` *without blocking* if another scan for the
    same cluster is currently running.
    """

    lock = _lock_for(cluster_id)
    # Fast, non-blocking rejection. Acquiring an unlocked asyncio.Lock does not
    # suspend, so there is no await point between this check and acquisition
    # where another coroutine could sneak in.
    if lock.locked():
        raise ScanInProgress(cluster_id)
    await lock.acquire()
    try:
        yield
    finally:
        lock.release()


def is_scanning(cluster_id: str) -> bool:
    """Return ``True`` if a scan is currently running for ``cluster_id``."""
    lock = _locks.get(cluster_id)
    return bool(lock and lock.locked())


def reset_scan_locks() -> None:
    """Drop all known locks (used by tests for isolation)."""
    _locks.clear()
