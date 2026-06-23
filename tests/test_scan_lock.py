"""Unit tests for the per-cluster scan lock."""

from __future__ import annotations

import asyncio

import pytest

from security.scan_lock import (
    ScanInProgress,
    cluster_scan_guard,
    is_scanning,
    reset_scan_locks,
)


@pytest.fixture(autouse=True)
def _clean_locks():
    reset_scan_locks()
    yield
    reset_scan_locks()


def test_concurrent_scan_same_cluster_is_blocked():
    async def main():
        async with cluster_scan_guard("c1"):
            assert is_scanning("c1") is True
            with pytest.raises(ScanInProgress):
                async with cluster_scan_guard("c1"):
                    pass  # pragma: no cover
        # Lock is released after the outer scan finishes.
        assert is_scanning("c1") is False

    asyncio.run(main())


def test_different_clusters_scan_concurrently():
    async def main():
        async with cluster_scan_guard("a"):
            async with cluster_scan_guard("b"):
                assert is_scanning("a") is True
                assert is_scanning("b") is True

    asyncio.run(main())


def test_lock_released_even_on_exception():
    async def main():
        with pytest.raises(ValueError):
            async with cluster_scan_guard("c1"):
                raise ValueError("boom")
        assert is_scanning("c1") is False
        # The cluster can be scanned again afterwards.
        async with cluster_scan_guard("c1"):
            assert is_scanning("c1") is True

    asyncio.run(main())


def test_sequential_scans_allowed():
    async def main():
        async with cluster_scan_guard("c1"):
            pass
        async with cluster_scan_guard("c1"):
            pass

    asyncio.run(main())
