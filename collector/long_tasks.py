"""Long-running tasks collector.

Reads the Tasks API (``GET /_tasks?detailed=true&group_by=none``, available on
6.x/7.x/8.x) and surfaces tasks that have been running longer than a threshold.
Long-running tasks (slow searches, big reindex/force-merge jobs, stuck
operations) are a common source of resource pressure.

The Tasks API returns *different shapes* for the ``tasks`` field depending on
the ``group_by`` parameter and the Elasticsearch version:

* ``group_by=none``    -> ``tasks`` is a **list** of task objects.
* ``group_by=parents`` -> ``tasks`` is a **dict** keyed by task id.
* ``group_by=nodes``   -> tasks live under ``nodes.<nodeId>.tasks`` (dict).

This collector normalises all of these (plus missing/empty/malformed payloads)
into a flat list, and never raises on a structural surprise — at worst it
returns an empty result so the UI can render "No long running tasks found".
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from .client import ElasticsearchClient

# Tasks running longer than this are considered "long running".
LONG_RUNNING_TASK_MS = 30_000  # 30 seconds


class LongRunningTask(BaseModel):
    task_id: str
    action: Optional[str] = None
    node: Optional[str] = None
    running_time_ms: Optional[int] = None
    description: Optional[str] = None
    cancellable: Optional[bool] = None

    @property
    def running_time_human(self) -> str:
        ms = self.running_time_ms or 0
        seconds = ms / 1000.0
        if seconds < 60:
            return f"{seconds:.0f}s"
        minutes = seconds / 60.0
        if minutes < 60:
            return f"{minutes:.1f}m"
        return f"{minutes / 60.0:.1f}h"


class LongRunningTasks(BaseModel):
    tasks: List[LongRunningTask] = Field(default_factory=list)
    count: int = 0
    threshold_ms: int = LONG_RUNNING_TASK_MS


def _task_id_from_body(body: Dict[str, Any]) -> str:
    """Best-effort task id for list-shaped responses (``group_by=none``).

    Elasticsearch identifies a task as ``<nodeId>:<taskNumber>``; fall back to
    whatever identifying fields are present so we always have a stable string.
    """

    node = body.get("node")
    number = body.get("id")
    if node is not None and number is not None:
        return f"{node}:{number}"
    if number is not None:
        return str(number)
    return str(body.get("task_id") or "unknown")


def _parse_nanos(value: Any) -> Optional[int]:
    """Convert ``running_time_in_nanos`` to milliseconds, tolerating junk."""
    if value is None:
        return None
    try:
        return int(float(value) / 1_000_000)
    except (TypeError, ValueError):
        return None


def _iter_task_entries(data: Any) -> List[Tuple[str, Dict[str, Any]]]:
    """Normalise any Tasks-API payload into ``(task_id, body)`` pairs.

    Handles dict-shaped, list-shaped and nodes-grouped responses across ES
    6.x/7.x/8.x, and silently ignores anything malformed (non-dict payloads,
    non-dict task bodies, missing keys) rather than raising.
    """

    entries: List[Tuple[str, Dict[str, Any]]] = []
    if not isinstance(data, dict):
        return entries

    def _add(task_id: str, body: Any) -> None:
        if isinstance(body, dict):
            entries.append((task_id, body))

    tasks = data.get("tasks")
    if isinstance(tasks, dict):
        # group_by=parents (or any dict keyed by task id).
        for task_id, body in tasks.items():
            _add(str(task_id), body)
    elif isinstance(tasks, list):
        # group_by=none -> a flat list of task objects.
        for body in tasks:
            if isinstance(body, dict):
                _add(_task_id_from_body(body), body)

    # group_by=nodes -> nodes.<nodeId>.tasks (dict or list). Also covers
    # responses where both keys happen to be present.
    nodes = data.get("nodes")
    if isinstance(nodes, dict):
        for node_body in nodes.values():
            if not isinstance(node_body, dict):
                continue
            node_tasks = node_body.get("tasks")
            if isinstance(node_tasks, dict):
                for task_id, body in node_tasks.items():
                    _add(str(task_id), body)
            elif isinstance(node_tasks, list):
                for body in node_tasks:
                    if isinstance(body, dict):
                        _add(_task_id_from_body(body), body)

    return entries


async def collect_long_running_tasks(
    client: ElasticsearchClient,
) -> LongRunningTasks:
    data: Any = await client.get_json(
        "/_tasks", params={"detailed": "true", "group_by": "none"}
    )

    tasks: List[LongRunningTask] = []
    for task_id, body in _iter_task_entries(data):
        running_ms = _parse_nanos(body.get("running_time_in_nanos"))
        if running_ms is None or running_ms < LONG_RUNNING_TASK_MS:
            continue
        tasks.append(
            LongRunningTask(
                task_id=task_id,
                action=body.get("action"),
                node=body.get("node"),
                running_time_ms=running_ms,
                description=body.get("description"),
                cancellable=body.get("cancellable"),
            )
        )

    tasks.sort(key=lambda t: t.running_time_ms or 0, reverse=True)
    return LongRunningTasks(tasks=tasks, count=len(tasks))
