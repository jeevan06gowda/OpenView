"""Pending cluster tasks collector.

Reads ``GET /_cluster/pending_tasks``. A persistently non-empty pending-task
queue often indicates a master under pressure. We only collect and structure
the data here; interpretation comes later.
"""

from __future__ import annotations

from typing import Any, List, Optional

from pydantic import BaseModel, Field

from .client import ElasticsearchClient


class PendingTask(BaseModel):
    """A single pending cluster-state task."""

    insert_order: Optional[int] = None
    priority: Optional[str] = None
    source: Optional[str] = None
    time_in_queue_millis: Optional[int] = None
    time_in_queue: Optional[str] = None
    executing: Optional[bool] = None


class PendingTasks(BaseModel):
    """The pending-tasks queue with a convenience count."""

    count: int = 0
    tasks: List[PendingTask] = Field(default_factory=list)


def _parse_task(item: dict) -> PendingTask:
    return PendingTask(
        insert_order=item.get("insert_order"),
        priority=item.get("priority"),
        source=item.get("source"),
        time_in_queue_millis=item.get("time_in_queue_millis"),
        time_in_queue=item.get("time_in_queue"),
        executing=item.get("executing"),
    )


async def collect_pending_tasks(client: ElasticsearchClient) -> PendingTasks:
    """Fetch the cluster's pending tasks."""
    data: Any = await client.get_json("/_cluster/pending_tasks")
    raw_tasks = (data or {}).get("tasks") or []
    tasks = [_parse_task(item) for item in raw_tasks]
    return PendingTasks(count=len(tasks), tasks=tasks)
