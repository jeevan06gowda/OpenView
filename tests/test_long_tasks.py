"""Tests for the long-running tasks collector.

These exercise the normalisation of every Tasks-API response shape across
Elasticsearch 6.x/7.x/8.x (dict, list, nodes-grouped) plus empty and malformed
payloads. The collector must never raise on a structural surprise.
"""

from __future__ import annotations

import asyncio

import pytest

from collector.long_tasks import (
    LONG_RUNNING_TASK_MS,
    LongRunningTasks,
    collect_long_running_tasks,
)

# A nanosecond value comfortably above the 30s threshold (60s) and below it (5s).
SIXTY_S_NANOS = 60_000_000_000
FIVE_S_NANOS = 5_000_000_000


class FakeClient:
    """Minimal stand-in for ElasticsearchClient.get_json."""

    def __init__(self, payload):
        self._payload = payload

    async def get_json(self, path, params=None):
        return self._payload


def _collect(payload) -> LongRunningTasks:
    return asyncio.run(collect_long_running_tasks(FakeClient(payload)))


class TestEmptyResponses:
    @pytest.mark.parametrize(
        "payload",
        [
            None,
            {},
            {"tasks": {}},
            {"tasks": []},
            {"nodes": {}},
            {"something_else": 1},
        ],
    )
    def test_empty_or_missing_yields_no_tasks(self, payload):
        result = _collect(payload)
        assert isinstance(result, LongRunningTasks)
        assert result.count == 0
        assert result.tasks == []
        assert result.threshold_ms == LONG_RUNNING_TASK_MS


class TestDictTasks:
    def test_dict_keyed_by_task_id(self):
        payload = {
            "tasks": {
                "node-a:1": {
                    "node": "node-a",
                    "action": "indices:data/read/search",
                    "running_time_in_nanos": SIXTY_S_NANOS,
                    "description": "slow search",
                    "cancellable": True,
                }
            }
        }
        result = _collect(payload)
        assert result.count == 1
        task = result.tasks[0]
        assert task.task_id == "node-a:1"
        assert task.action == "indices:data/read/search"
        assert task.node == "node-a"
        assert task.running_time_ms == 60_000
        assert task.cancellable is True

    def test_below_threshold_is_filtered_out(self):
        payload = {
            "tasks": {
                "node-a:1": {"running_time_in_nanos": FIVE_S_NANOS},
                "node-a:2": {"running_time_in_nanos": SIXTY_S_NANOS},
            }
        }
        result = _collect(payload)
        assert result.count == 1
        assert result.tasks[0].running_time_ms == 60_000


class TestListTasks:
    def test_group_by_none_list_shape(self):
        # This is the shape that originally triggered the
        # "'list' object has no attribute 'items'" crash.
        payload = {
            "tasks": [
                {
                    "node": "node-a",
                    "id": 42,
                    "action": "indices:data/write/reindex",
                    "running_time_in_nanos": 120_000_000_000,
                    "cancellable": True,
                    "description": "reindex",
                }
            ]
        }
        result = _collect(payload)
        assert result.count == 1
        task = result.tasks[0]
        assert task.task_id == "node-a:42"
        assert task.node == "node-a"
        assert task.action == "indices:data/write/reindex"
        assert task.running_time_ms == 120_000

    def test_list_sorted_by_running_time_desc(self):
        payload = {
            "tasks": [
                {"node": "n", "id": 1, "running_time_in_nanos": SIXTY_S_NANOS},
                {"node": "n", "id": 2, "running_time_in_nanos": 90_000_000_000},
            ]
        }
        result = _collect(payload)
        assert [t.running_time_ms for t in result.tasks] == [90_000, 60_000]


class TestNodesGrouped:
    def test_nodes_grouped_shape(self):
        payload = {
            "nodes": {
                "node-a": {
                    "tasks": {
                        "node-a:7": {
                            "node": "node-a",
                            "action": "indices:admin/forcemerge",
                            "running_time_in_nanos": SIXTY_S_NANOS,
                        }
                    }
                }
            }
        }
        result = _collect(payload)
        assert result.count == 1
        assert result.tasks[0].task_id == "node-a:7"


class TestMalformedResponses:
    @pytest.mark.parametrize(
        "payload",
        [
            ["not", "a", "dict"],
            "a string",
            42,
            {"tasks": "weird"},
            {"tasks": 123},
            {"tasks": [1, 2, 3, None, "x"]},
            {"tasks": {"a": "not-a-dict", "b": 5}},
            {"nodes": {"node-a": "not-a-dict"}},
            {"nodes": {"node-a": {"tasks": "nope"}}},
        ],
    )
    def test_malformed_never_crashes(self, payload):
        result = _collect(payload)
        assert result.count == 0
        assert result.tasks == []

    def test_missing_running_time_is_skipped(self):
        payload = {"tasks": {"a": {"action": "x"}}}
        assert _collect(payload).count == 0

    def test_non_numeric_running_time_is_skipped(self):
        payload = {
            "tasks": [{"node": "n", "id": 1, "running_time_in_nanos": "bad"}]
        }
        assert _collect(payload).count == 0

    def test_mixed_valid_and_invalid_entries(self):
        payload = {
            "tasks": [
                "garbage",
                None,
                {"node": "n", "id": 1, "running_time_in_nanos": SIXTY_S_NANOS},
                {"node": "n", "id": 2},  # no running time -> skipped
            ]
        }
        result = _collect(payload)
        assert result.count == 1
        assert result.tasks[0].task_id == "n:1"
