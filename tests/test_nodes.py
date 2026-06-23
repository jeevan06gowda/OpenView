"""Tests for the node collector: master detection, per-node shards, role
categorisation and defensive enrichment.
"""

from __future__ import annotations

import asyncio

import pytest

from collector.nodes import (
    NodeStats,
    _master_id,
    _parse_node,
    _shards_by_node_name,
    collect_node_stats,
)


# --- master detection ------------------------------------------------------


def test_master_id_from_cat():
    assert _master_id([{"id": "n1", "node": "node-a"}]) == "n1"


@pytest.mark.parametrize("bad", [None, [], "x", [{}], [123]])
def test_master_id_defensive(bad):
    assert _master_id(bad) is None


# --- shards by node --------------------------------------------------------


def test_shards_by_node_skips_unassigned():
    rows = [
        {"node": "node-a", "shards": "12"},
        {"node": "UNASSIGNED", "shards": "3"},
        {"node": "node-b", "shards": "0"},
    ]
    mapping = _shards_by_node_name(rows)
    assert mapping == {"node-a": 12, "node-b": 0}


@pytest.mark.parametrize("bad", [None, {}, "x", [None, 5]])
def test_shards_by_node_defensive(bad):
    assert _shards_by_node_name(bad) == {}


# --- role categories -------------------------------------------------------


def test_role_categories_granular_data():
    n = NodeStats(node_id="x", roles=["data_hot", "data_content", "remote_cluster_client"])
    assert n.role_categories == ["data"]


def test_role_categories_combined():
    n = NodeStats(node_id="x", roles=["data", "master", "ingest"])
    assert set(n.role_categories) == {"data", "master", "ingest"}


def test_role_categories_coordinating_only():
    n = NodeStats(node_id="x", roles=["remote_cluster_client"])
    assert n.role_categories == ["coordinating"]
    assert n.roles_display == "remote_cluster_client"


def test_roles_display_empty():
    n = NodeStats(node_id="x", roles=[])
    assert n.role_categories == ["coordinating"]
    assert n.roles_display == "coordinating"


# --- _parse_node -----------------------------------------------------------


def test_parse_node_extracts_metrics():
    node = {
        "name": "node-a",
        "roles": ["data", "master"],
        "jvm": {
            "mem": {"heap_used_percent": 71},
            "gc": {
                "collectors": {
                    "young": {"collection_count": 100, "collection_time_in_millis": 2000},
                    "old": {"collection_count": 4, "collection_time_in_millis": 800},
                }
            },
        },
        "os": {"cpu": {"percent": 33, "load_average": {"1m": 1.5}}},
        "fs": {"total": {"total_in_bytes": 1000, "free_in_bytes": 250}},
        "process": {"open_file_descriptors": 500, "max_file_descriptors": 65535},
    }
    parsed = _parse_node("n1", node)
    assert parsed.heap_percent == 71
    assert parsed.cpu_percent == 33
    assert parsed.disk_percent == 75.0
    assert parsed.load_average_1m == 1.5
    assert parsed.young_gc_count == 100
    assert parsed.old_gc_millis == 800
    assert parsed.open_file_descriptors == 500


# --- collect_node_stats integration ---------------------------------------


class _FakeClient:
    def __init__(self, responses, raise_paths=()):
        self._responses = responses
        self._raise = set(raise_paths)

    async def get_json(self, path, params=None):
        if path in self._raise:
            raise RuntimeError("boom")
        return self._responses.get(path)


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _stats_payload():
    return {
        "nodes": {
            "n1": {"name": "node-a", "roles": ["data", "master"]},
            "n2": {"name": "node-b", "roles": ["data"]},
        }
    }


def test_collect_node_stats_marks_master_and_shards():
    responses = {
        "/_nodes/stats/os,jvm,fs,process": _stats_payload(),
        "/_cat/master": [{"id": "n1", "node": "node-a"}],
        "/_cat/allocation": [
            {"node": "node-a", "shards": "10"},
            {"node": "node-b", "shards": "8"},
        ],
    }
    nodes = _run(collect_node_stats(_FakeClient(responses)))
    by_id = {n.node_id: n for n in nodes}
    assert by_id["n1"].is_master is True
    assert by_id["n2"].is_master is False
    assert by_id["n1"].shards == 10
    assert by_id["n2"].shards == 8


def test_collect_node_stats_degrades_when_master_and_alloc_fail():
    responses = {"/_nodes/stats/os,jvm,fs,process": _stats_payload()}
    client = _FakeClient(responses, raise_paths=["/_cat/master", "/_cat/allocation"])
    nodes = _run(collect_node_stats(client))
    assert len(nodes) == 2
    assert all(n.is_master is False for n in nodes)
    assert all(n.shards is None for n in nodes)
