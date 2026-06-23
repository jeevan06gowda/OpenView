"""Index-level statistics collector + metadata enrichment.

Base counts come from ``GET /_cat/indices`` (health, docs, store, shards,
creation date). On top of that we enrich every index with alias, ILM and
template metadata.

Performance
-----------
We **never** query Elasticsearch per index. All metadata is fetched with a
*fixed, small* number of cluster-wide calls and turned into in-memory lookup
maps, so the cost is constant regardless of index count (designed for clusters
with 1000+ indices):

* ``GET /_alias``           -> index -> [alias names]
* ``GET /_all/_ilm/explain`` -> index -> {policy, phase, action} (one call;
  this supersedes per-policy ``_ilm/policy`` lookups for per-index display).
  We use the ``_all`` target form (not the bare ``_ilm/explain``) because the
  bare path is only documented for 8.x, whereas ``_all/_ilm/explain`` works on
  every ILM-capable version (6.6+).
* ``GET /_index_template``  -> composable templates (matched by pattern)
* ``GET /_template``        -> legacy templates (matched by pattern)

Every enrichment call is best-effort: if an endpoint is missing (e.g. ILM on a
6.x OSS build) or fails, the affected fields are simply left empty and the UI
shows ``N/A``. The collector never fails because of metadata.
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Pattern, Tuple

from pydantic import BaseModel, Field

from .client import ElasticsearchClient, format_bytes

_CAT_PATH = "/_cat/indices"
_CAT_PARAMS = {
    "format": "json",
    "bytes": "b",
    "h": "index,health,status,pri,rep,docs.count,store.size,creation.date",
    "s": "index:asc",
}

# Oversharding heuristic: many shards holding very little data each.
OVERSHARD_MIN_SHARDS = 4
OVERSHARD_MAX_AVG_BYTES = 256 * 1024 * 1024  # 256 MiB average shard size
OVERSHARD_MIN_STORE_BYTES = 1024 * 1024  # ignore essentially-empty indices

_GIB = 1024 ** 3
_MS_PER_DAY = 86_400_000.0


class IndexInfo(BaseModel):
    """Structured per-index summary with alias / ILM / template metadata."""

    name: str
    health: Optional[str] = None
    status: Optional[str] = None
    primaries: Optional[int] = None
    replicas: Optional[int] = None
    doc_count: Optional[int] = None
    store_size_bytes: Optional[int] = None
    shard_count: Optional[int] = None
    creation_date_ms: Optional[int] = None

    aliases: List[str] = Field(default_factory=list)
    ilm_policy: Optional[str] = None
    ilm_phase: Optional[str] = None
    ilm_action: Optional[str] = None
    index_template: Optional[str] = None
    legacy_template: Optional[str] = None

    # -- presentation helpers ------------------------------------------------

    @property
    def store_size_human(self) -> str:
        return format_bytes(self.store_size_bytes)

    @property
    def health_color(self) -> str:
        return {
            "green": "success",
            "yellow": "warning",
            "red": "danger",
        }.get((self.health or "").lower(), "secondary")

    @property
    def primary_shards(self) -> Optional[int]:
        return self.primaries

    @property
    def replica_shards(self) -> Optional[int]:
        if self.primaries is None:
            return None
        return self.primaries * (self.replicas or 0)

    @property
    def total_shards(self) -> Optional[int]:
        if self.shard_count is not None:
            return self.shard_count
        if self.primaries is None:
            return None
        return self.primaries * (1 + (self.replicas or 0))

    @property
    def aliases_display(self) -> str:
        return ", ".join(self.aliases) if self.aliases else "N/A"

    @property
    def age_days(self) -> Optional[float]:
        if self.creation_date_ms is None:
            return None
        delta = time.time() * 1000.0 - self.creation_date_ms
        return max(0.0, delta / _MS_PER_DAY)

    @property
    def age_human(self) -> str:
        days = self.age_days
        if days is None:
            return "N/A"
        if days < 1:
            hours = days * 24
            return f"{hours:.0f}h"
        if days < 30:
            return f"{days:.0f}d"
        if days < 365:
            return f"{days / 30:.1f}mo"
        return f"{days / 365:.1f}y"

    @property
    def creation_date_human(self) -> str:
        if self.creation_date_ms is None:
            return "N/A"
        try:
            dt = datetime.utcfromtimestamp(self.creation_date_ms / 1000.0)
        except (OverflowError, OSError, ValueError):
            return "N/A"
        return dt.strftime("%Y-%m-%d")

    @property
    def shard_density(self) -> Optional[float]:
        """Shards per GiB of stored data (high == many tiny shards)."""
        total = self.total_shards
        if not total or not self.store_size_bytes:
            return None
        gib = self.store_size_bytes / _GIB
        if gib <= 0:
            return None
        return total / gib

    @property
    def shard_density_human(self) -> str:
        density = self.shard_density
        if density is None:
            return "N/A"
        return f"{density:.1f}/GB"

    @property
    def oversharded(self) -> bool:
        """True for indices with many shards but very little data each."""
        total = self.total_shards or 0
        store = self.store_size_bytes or 0
        if total < OVERSHARD_MIN_SHARDS or store < OVERSHARD_MIN_STORE_BYTES:
            return False
        avg = store / total
        return avg < OVERSHARD_MAX_AVG_BYTES


def _to_int(value: Any) -> Optional[int]:
    """Parse a _cat string field into an int, tolerating blanks/None."""
    if value in (None, "", "null"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# --- metadata map builders (pure, unit-testable) ---------------------------


def build_alias_map(alias_resp: Any) -> Dict[str, List[str]]:
    """``GET /_alias`` -> ``{index: [alias names]}`` (defensive)."""
    mapping: Dict[str, List[str]] = {}
    if not isinstance(alias_resp, dict):
        return mapping
    for index, body in alias_resp.items():
        if not isinstance(body, dict):
            continue
        aliases = body.get("aliases")
        if isinstance(aliases, dict) and aliases:
            mapping[index] = sorted(str(a) for a in aliases.keys())
    return mapping


def build_ilm_map(explain_resp: Any) -> Dict[str, Dict[str, Optional[str]]]:
    """``GET /_all/_ilm/explain`` -> ``{index: {policy, phase, action}}``."""
    mapping: Dict[str, Dict[str, Optional[str]]] = {}
    if not isinstance(explain_resp, dict):
        return mapping
    indices = explain_resp.get("indices")
    if not isinstance(indices, dict):
        return mapping
    for index, body in indices.items():
        if not isinstance(body, dict) or not body.get("managed"):
            continue
        mapping[index] = {
            "policy": body.get("policy"),
            "phase": body.get("phase"),
            "action": body.get("action"),
        }
    return mapping


def _compile_patterns(patterns: Any) -> List[Pattern[str]]:
    compiled: List[Pattern[str]] = []
    if isinstance(patterns, str):
        patterns = [patterns]
    if not isinstance(patterns, list):
        return compiled
    for pat in patterns:
        if not isinstance(pat, str) or not pat:
            continue
        try:
            compiled.append(re.compile(fnmatch.translate(pat)))
        except re.error:
            continue
    return compiled


def compile_composable_templates(
    resp: Any,
) -> List[Tuple[str, int, List[Pattern[str]]]]:
    """``GET /_index_template`` -> ``[(name, priority, [patterns])]``."""
    out: List[Tuple[str, int, List[Pattern[str]]]] = []
    if not isinstance(resp, dict):
        return out
    items = resp.get("index_templates")
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        tpl = item.get("index_template")
        if not name or not isinstance(tpl, dict):
            continue
        priority = _to_int(tpl.get("priority")) or 0
        patterns = _compile_patterns(tpl.get("index_patterns"))
        if patterns:
            out.append((str(name), priority, patterns))
    return out


def compile_legacy_templates(
    resp: Any,
) -> List[Tuple[str, int, List[Pattern[str]]]]:
    """``GET /_template`` -> ``[(name, order, [patterns])]``."""
    out: List[Tuple[str, int, List[Pattern[str]]]] = []
    if not isinstance(resp, dict):
        return out
    for name, body in resp.items():
        if not isinstance(body, dict):
            continue
        order = _to_int(body.get("order")) or 0
        # 6.x+ uses ``index_patterns`` (list); very old uses ``template`` (str).
        patterns = _compile_patterns(
            body.get("index_patterns") or body.get("template")
        )
        if patterns:
            out.append((str(name), order, patterns))
    return out


def best_template_match(
    index: str, compiled: List[Tuple[str, int, List[Pattern[str]]]]
) -> Optional[str]:
    """Return the highest priority/order template whose pattern matches."""
    best_name: Optional[str] = None
    best_rank = -1
    for name, rank, patterns in compiled:
        if any(p.match(index) for p in patterns) and rank >= best_rank:
            best_rank = rank
            best_name = name
    return best_name


def _parse_row(
    row: Dict[str, Any],
    *,
    alias_map: Dict[str, List[str]],
    ilm_map: Dict[str, Dict[str, Optional[str]]],
    composable: List[Tuple[str, int, List[Pattern[str]]]],
    legacy: List[Tuple[str, int, List[Pattern[str]]]],
) -> IndexInfo:
    name = row.get("index", "")
    pri = _to_int(row.get("pri"))
    rep = _to_int(row.get("rep"))
    shard_count = pri * (1 + (rep or 0)) if pri is not None else None

    ilm = ilm_map.get(name, {})
    return IndexInfo(
        name=name,
        health=row.get("health"),
        status=row.get("status"),
        primaries=pri,
        replicas=rep,
        doc_count=_to_int(row.get("docs.count")),
        store_size_bytes=_to_int(row.get("store.size")),
        shard_count=shard_count,
        creation_date_ms=_to_int(row.get("creation.date")),
        aliases=alias_map.get(name, []),
        ilm_policy=ilm.get("policy"),
        ilm_phase=ilm.get("phase"),
        ilm_action=ilm.get("action"),
        index_template=best_template_match(name, composable),
        legacy_template=best_template_match(name, legacy),
    )


async def _safe(client: ElasticsearchClient, path: str) -> Any:
    """Run a metadata GET that must never fail index collection."""
    try:
        return await client.get_json(path)
    except Exception:
        return None


async def collect_indices(client: ElasticsearchClient) -> List[IndexInfo]:
    """Fetch index summaries enriched with alias/ILM/template metadata.

    Issues a constant number of cluster-wide requests regardless of how many
    indices exist, then resolves all per-index metadata from in-memory maps.
    """

    # Base counts must succeed for the section to be meaningful; metadata is
    # best-effort and fetched concurrently.
    rows, alias_resp, ilm_resp, composable_resp, legacy_resp = (
        await asyncio.gather(
            client.get_json(_CAT_PATH, params=_CAT_PARAMS),
            _safe(client, "/_alias"),
            _safe(client, "/_all/_ilm/explain"),
            _safe(client, "/_index_template"),
            _safe(client, "/_template"),
        )
    )

    if not isinstance(rows, list):
        return []

    alias_map = build_alias_map(alias_resp)
    ilm_map = build_ilm_map(ilm_resp)
    composable = compile_composable_templates(composable_resp)
    legacy = compile_legacy_templates(legacy_resp)

    return [
        _parse_row(
            row,
            alias_map=alias_map,
            ilm_map=ilm_map,
            composable=composable,
            legacy=legacy,
        )
        for row in rows
        if isinstance(row, dict)
    ]
