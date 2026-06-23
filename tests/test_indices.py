"""Tests for the index collector: metadata maps, template matching,
oversharding heuristics and defensive enrichment.

The collector must build per-index metadata from a constant number of
cluster-wide responses and never fail when an endpoint is missing or malformed.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from collector.indices import (
    OVERSHARD_MAX_AVG_BYTES,
    IndexInfo,
    _parse_row,
    best_template_match,
    build_alias_map,
    build_ilm_map,
    collect_indices,
    compile_composable_templates,
    compile_legacy_templates,
)

_MIB = 1024 * 1024


# --- alias map -------------------------------------------------------------


def test_build_alias_map_normal():
    resp = {
        "logs-000001": {"aliases": {"logs": {}, "logs-write": {}}},
        "metrics": {"aliases": {}},
    }
    mapping = build_alias_map(resp)
    assert mapping["logs-000001"] == ["logs", "logs-write"]
    assert "metrics" not in mapping  # no aliases -> omitted


@pytest.mark.parametrize("bad", [None, [], "x", {"i": "notadict"}])
def test_build_alias_map_defensive(bad):
    assert build_alias_map(bad) == {}


# --- ilm map ---------------------------------------------------------------


def test_build_ilm_map_managed_only():
    resp = {
        "indices": {
            "managed-idx": {
                "managed": True,
                "policy": "hot-warm",
                "phase": "warm",
                "action": "allocate",
            },
            "unmanaged-idx": {"managed": False},
        }
    }
    mapping = build_ilm_map(resp)
    assert mapping["managed-idx"] == {
        "policy": "hot-warm",
        "phase": "warm",
        "action": "allocate",
    }
    assert "unmanaged-idx" not in mapping


@pytest.mark.parametrize("bad", [None, [], "x", {"indices": "nope"}])
def test_build_ilm_map_defensive(bad):
    assert build_ilm_map(bad) == {}


# --- template matching -----------------------------------------------------


def test_composable_template_match_highest_priority():
    resp = {
        "index_templates": [
            {
                "name": "broad",
                "index_template": {"index_patterns": ["logs-*"], "priority": 10},
            },
            {
                "name": "specific",
                "index_template": {
                    "index_patterns": ["logs-app-*"],
                    "priority": 200,
                },
            },
        ]
    }
    compiled = compile_composable_templates(resp)
    assert best_template_match("logs-app-2024", compiled) == "specific"
    assert best_template_match("logs-db-2024", compiled) == "broad"
    assert best_template_match("metrics-1", compiled) is None


def test_legacy_template_match_and_string_pattern():
    resp = {
        "legacy_a": {"index_patterns": [".monitoring-*"], "order": 0},
        "legacy_old": {"template": "events-*", "order": 5},
    }
    compiled = compile_legacy_templates(resp)
    assert best_template_match(".monitoring-es-7", compiled) == "legacy_a"
    assert best_template_match("events-2024", compiled) == "legacy_old"


@pytest.mark.parametrize("bad", [None, [], "x", {"index_templates": "no"}])
def test_compile_templates_defensive(bad):
    assert compile_composable_templates(bad) == []
    # legacy expects a dict; non-dicts yield empty.
    assert compile_legacy_templates(bad) == []


# --- IndexInfo derived properties -----------------------------------------


def test_shard_math():
    idx = IndexInfo(name="i", primaries=3, replicas=2, store_size_bytes=300 * _MIB)
    assert idx.primary_shards == 3
    assert idx.replica_shards == 6
    assert idx.total_shards == 9  # 3 * (1 + 2)


def test_oversharded_small_index_flagged():
    # 10 shards over 500 MB -> 50 MB/shard, well under the threshold.
    idx = IndexInfo(name="i", primaries=5, replicas=1, store_size_bytes=500 * _MIB)
    assert idx.total_shards == 10
    assert idx.oversharded is True


def test_oversharded_large_index_not_flagged():
    # 6 shards over 60 GB -> 10 GB/shard, healthy.
    idx = IndexInfo(
        name="i", primaries=3, replicas=1, store_size_bytes=60 * 1024 * _MIB
    )
    assert idx.oversharded is False


def test_oversharded_few_shards_not_flagged():
    idx = IndexInfo(name="i", primaries=1, replicas=1, store_size_bytes=10 * _MIB)
    assert idx.total_shards == 2  # below OVERSHARD_MIN_SHARDS
    assert idx.oversharded is False


def test_oversharded_empty_index_not_flagged():
    idx = IndexInfo(name="i", primaries=5, replicas=1, store_size_bytes=0)
    assert idx.oversharded is False


def test_shard_density_and_human():
    idx = IndexInfo(name="i", primaries=5, replicas=1, store_size_bytes=500 * _MIB)
    # 10 shards / ~0.488 GiB ~= 20.5 /GB
    assert idx.shard_density is not None
    assert idx.shard_density > 15
    assert idx.shard_density_human.endswith("/GB")


def test_density_none_when_no_store():
    idx = IndexInfo(name="i", primaries=1, replicas=0, store_size_bytes=None)
    assert idx.shard_density is None
    assert idx.shard_density_human == "N/A"


def test_age_and_creation_human():
    five_days_ago_ms = int((time.time() - 5 * 86400) * 1000)
    idx = IndexInfo(name="i", creation_date_ms=five_days_ago_ms)
    assert 4.5 < idx.age_days < 5.5
    assert idx.age_human.endswith("d")
    # Fixed epoch -> deterministic date.
    fixed = IndexInfo(name="i", creation_date_ms=1_700_000_000_000)
    assert fixed.creation_date_human == "2023-11-14"


def test_missing_metadata_renders_na():
    idx = IndexInfo(name="i")
    assert idx.aliases_display == "N/A"
    assert idx.age_human == "N/A"
    assert idx.creation_date_human == "N/A"


# --- _parse_row integration -----------------------------------------------


def test_parse_row_enriches_from_maps():
    row = {
        "index": "logs-app-2024",
        "health": "green",
        "status": "open",
        "pri": "5",
        "rep": "1",
        "docs.count": "1000",
        "store.size": str(500 * _MIB),
        "creation.date": "1700000000000",
    }
    alias_map = {"logs-app-2024": ["logs"]}
    ilm_map = {
        "logs-app-2024": {"policy": "p", "phase": "hot", "action": "rollover"}
    }
    composable = compile_composable_templates(
        {
            "index_templates": [
                {
                    "name": "logs-tpl",
                    "index_template": {
                        "index_patterns": ["logs-*"],
                        "priority": 1,
                    },
                }
            ]
        }
    )
    legacy = compile_legacy_templates({})

    info = _parse_row(
        row,
        alias_map=alias_map,
        ilm_map=ilm_map,
        composable=composable,
        legacy=legacy,
    )
    assert info.name == "logs-app-2024"
    assert info.aliases == ["logs"]
    assert info.ilm_policy == "p"
    assert info.ilm_phase == "hot"
    assert info.ilm_action == "rollover"
    assert info.index_template == "logs-tpl"
    assert info.legacy_template is None
    assert info.total_shards == 10
    assert info.oversharded is True


# --- collect_indices with a fake client -----------------------------------


class _FakeClient:
    """Minimal client stub: returns canned payloads by path; can raise."""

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


def test_collect_indices_happy_path():
    responses = {
        "/_cat/indices": [
            {
                "index": "logs-1",
                "health": "green",
                "status": "open",
                "pri": "5",
                "rep": "1",
                "docs.count": "10",
                "store.size": str(500 * _MIB),
                "creation.date": "1700000000000",
            }
        ],
        "/_alias": {"logs-1": {"aliases": {"logs": {}}}},
        "/_all/_ilm/explain": {
            "indices": {
                "logs-1": {
                    "managed": True,
                    "policy": "p",
                    "phase": "hot",
                    "action": "rollover",
                }
            }
        },
        "/_index_template": {
            "index_templates": [
                {
                    "name": "logs-tpl",
                    "index_template": {
                        "index_patterns": ["logs-*"],
                        "priority": 1,
                    },
                }
            ]
        },
        "/_template": {},
    }
    result = _run(collect_indices(_FakeClient(responses)))
    assert len(result) == 1
    idx = result[0]
    assert idx.name == "logs-1"
    assert idx.aliases == ["logs"]
    assert idx.ilm_policy == "p"
    assert idx.index_template == "logs-tpl"
    assert idx.oversharded is True


def test_collect_indices_metadata_failures_degrade_gracefully():
    responses = {
        "/_cat/indices": [
            {
                "index": "data-1",
                "health": "yellow",
                "pri": "1",
                "rep": "1",
                "docs.count": "5",
                "store.size": "1000",
            }
        ]
    }
    # All metadata endpoints raise -> enrichment becomes N/A but no crash.
    client = _FakeClient(
        responses,
        raise_paths=[
            "/_alias",
            "/_all/_ilm/explain",
            "/_index_template",
            "/_template",
        ],
    )
    result = _run(collect_indices(client))
    assert len(result) == 1
    idx = result[0]
    assert idx.aliases == []
    assert idx.ilm_policy is None
    assert idx.index_template is None
    assert idx.aliases_display == "N/A"


def test_collect_indices_non_list_cat_returns_empty():
    client = _FakeClient({"/_cat/indices": {"unexpected": "shape"}})
    assert _run(collect_indices(client)) == []
