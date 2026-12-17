"""Task service: listing, stopping, and retrying durable tasks."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core import events
from studio.core.jobs import JobLauncher
from studio.core.models import Task
from studio.core.services.serializers import task_dict
from studio.errors import ApiError

_STOPPABLE_STATES = frozenset({"queued", "running"})
_RETRYABLE_STATES = frozenset({"failed", "cancelled"})


async def list_tasks(
    session: AsyncSession,
    *,
    project_id: uuid.UUID | None = None,
    active_only: bool = False,
) -> list[dict]:
    stmt = select(Task).order_by(Task.created_at.desc())
    if project_id is not None:
        stmt = stmt.where(Task.project_id == project_id)
    if active_only:
        stmt = stmt.where(Task.state.in_(("queued", "running")))
    rows = (await session.execute(stmt)).scalars().all()
    return [task_dict(t) for t in rows]


async def stop_task(
    session: AsyncSession,
    launcher: JobLauncher,
    task_id: uuid.UUID,
) -> dict:
    task = (
        await session.execute(select(Task).where(Task.id == task_id).with_for_update())
    ).scalar_one_or_none()
    if task is None:
        raise ApiError(404, "not_found", "task not found", task_id=str(task_id))
    if task.state not in _STOPPABLE_STATES:
        raise ApiError(
            409,
            "invalid_state",
            f"cannot stop task in state {task.state!r}",
            state=task.state,
        )
    now = datetime.now(UTC)
    task.state = "cancelled"
    task.detail = "Stopped by owner"
    task.finished_at = now
    task.updated_at = now
    await session.flush()
    await launcher.stop_task(session, task.id)
    await events.append(session, "task.updated", task.project_id, task.id)
    return task_dict(task)


async def retry_task(
    session: AsyncSession,
    launcher: JobLauncher,
    task_id: uuid.UUID,
) -> dict:
    task = (
        await session.execute(select(Task).where(Task.id == task_id).with_for_update())
    ).scalar_one_or_none()
    if task is None:
        raise ApiError(404, "not_found", "task not found", task_id=str(task_id))
    if task.state not in _RETRYABLE_STATES:
        raise ApiError(
            409,
            "invalid_state",
            f"cannot retry task in state {task.state!r}",
            state=task.state,
        )
    now = datetime.now(UTC)
    task.state = "queued"
    task.error = None
    task.progress = None
    task.detail = "Queued for retry"
    task.started_at = None
    task.finished_at = None
    task.updated_at = now
    await session.flush()
    await launcher.retry_task(session, task.id)
    await events.append(session, "task.updated", task.project_id, task.id)
    return task_dict(task)
