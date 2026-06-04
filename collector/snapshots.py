"""Snapshot repository status and snapshot history collector.

Uses endpoints that exist on ES 6.x/7.x/8.x:

* ``GET /_snapshot/_all`` — list configured repositories.
* ``GET /_snapshot/<repo>/_all`` — list snapshots in a repository.

We deliberately avoid 7.7+ pagination so 6.x clusters work; instead we fetch a
repository's snapshots and keep the most recent few. A snapshot in the
``FAILED`` or ``PARTIAL`` state counts as a failure for scoring/recommendations.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from .client import ElasticsearchClient, ESRequestError

# How many recent snapshots (per repo) to keep for the history view.
RECENT_PER_REPO = 10

# States that indicate a problem.
FAILED_STATES = {"FAILED", "PARTIAL"}


class SnapshotRepo(BaseModel):
    name: str
    type: Optional[str] = None


class SnapshotInfo(BaseModel):
    repository: str
    snapshot: str
    state: Optional[str] = None
    start_time_millis: Optional[int] = None
    duration_millis: Optional[int] = None
    total_shards: Optional[int] = None
    failed_shards: Optional[int] = None
    successful_shards: Optional[int] = None

    @property
    def is_failed(self) -> bool:
        return (self.state or "").upper() in FAILED_STATES

    @property
    def state_color(self) -> str:
        state = (self.state or "").upper()
        if state == "SUCCESS":
            return "success"
        if state in FAILED_STATES:
            return "danger"
        if state == "IN_PROGRESS":
            return "info"
        return "secondary"


class SnapshotStatus(BaseModel):
    repositories: List[SnapshotRepo] = Field(default_factory=list)
    snapshots: List[SnapshotInfo] = Field(default_factory=list)
    failed_count: int = 0


def _parse_snapshot(repo: str, item: Dict[str, Any]) -> SnapshotInfo:
    shards = item.get("shards") or {}
    return SnapshotInfo(
        repository=repo,
        snapshot=item.get("snapshot", "?"),
        state=item.get("state"),
        start_time_millis=item.get("start_time_in_millis"),
        duration_millis=item.get("duration_in_millis"),
        total_shards=shards.get("total"),
        failed_shards=shards.get("failed"),
        successful_shards=shards.get("successful"),
    )


async def collect_snapshots(client: ElasticsearchClient) -> SnapshotStatus:
    """Collect repositories and recent snapshot history."""
    repos_raw = await client.get_json("/_snapshot/_all")
    repositories: List[SnapshotRepo] = []
    if isinstance(repos_raw, dict):
        for name, body in repos_raw.items():
            repositories.append(
                SnapshotRepo(name=name, type=(body or {}).get("type"))
            )

    snapshots: List[SnapshotInfo] = []
    for repo in repositories:
        try:
            data = await client.get_json(f"/_snapshot/{repo.name}/_all")
        except ESRequestError:
            # A single broken repository should not hide the others.
            continue
        items = (data or {}).get("snapshots") or []
        parsed = [_parse_snapshot(repo.name, item) for item in items]
        parsed.sort(key=lambda s: s.start_time_millis or 0, reverse=True)
        snapshots.extend(parsed[:RECENT_PER_REPO])

    snapshots.sort(key=lambda s: s.start_time_millis or 0, reverse=True)
    failed_count = sum(1 for s in snapshots if s.is_failed)
    return SnapshotStatus(
        repositories=repositories,
        snapshots=snapshots,
        failed_count=failed_count,
    )
