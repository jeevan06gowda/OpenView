"""Long-running tasks collector.

Reads the Tasks API (``GET /_tasks?detailed=true&group_by=none``, available on
6.x/7.x/8.x) and surfaces tasks that have been running longer than a threshold.
Long-running tasks (slow searches, big reindex/force-merge jobs, stuck
operations) are a common source of resource pressure.
"""

from __future__ import annotations

from typing import Any, List, Optional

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


async def collect_long_running_tasks(
    client: ElasticsearchClient,
) -> LongRunningTasks:
    data: Any = await client.get_json(
        "/_tasks", params={"detailed": "true", "group_by": "none"}
    )
    raw = (data or {}).get("tasks") or {}

    tasks: List[LongRunningTask] = []
    for task_id, body in raw.items():
        nanos = body.get("running_time_in_nanos")
        running_ms = int(nanos / 1_000_000) if nanos is not None else None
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
