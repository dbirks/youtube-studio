"""One place that says what is running right now.

The header pill, the Home "Working now" panel and the sidebar all read the
same ``get_activity`` list (usage review 2026-12: the three disagreed —
the pill counted tasks, the panel counted other tasks, the sidebar showed a
project status line). Everything here is derived from stored rows; nothing
is invented. ``research_expectation`` answers "how long does this usually
take?" from runs this studio actually finished, and returns ``None`` when
there is no stored evidence rather than a made-up number.
"""

import statistics
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.models import Message, Project, Run, Task
from studio.core.services.status_line import load_video_status_lines

#: Projects in these states are "being worked on" even between tasks.
_ACTIVE_PROJECT_STATES = ("researching", "producing")
#: Owner messages with these transcription states are work in progress.
_TRANSCRIBING_STATES = ("pending", "running")


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=None)
    return value.isoformat().replace("+00:00", "Z")


def activity_item(
    *,
    kind: str,
    item_id: uuid.UUID,
    label: str,
    state: str,
    started_at: datetime | None,
    project_id: uuid.UUID | None = None,
    project_title: str | None = None,
    task_id: uuid.UUID | None = None,
    progress: float | None = None,
    detail: str = "",
) -> dict:
    return {
        "kind": kind,
        "id": str(item_id),
        "label": label,
        "detail": detail,
        "state": state,
        "started_at": _iso(started_at),
        "project_id": str(project_id) if project_id is not None else None,
        "project_title": project_title,
        "task_id": str(task_id) if task_id is not None else None,
        "progress": progress,
    }


async def get_activity(session: AsyncSession) -> list[dict]:
    """Every piece of work the studio is doing right now, in plain words.

    Kinds: ``task`` (a queued/running task row), ``transcription`` (an owner
    note the server is still transcribing), ``phase`` (a project between
    tasks — planning, researching, reviewing, writing the brief — shown from
    its status line with the time its run began).
    """
    items: list[dict] = []

    projects = (
        (
            await session.execute(
                select(Project).where(
                    Project.state.in_(_ACTIVE_PROJECT_STATES),
                    Project.is_sample.is_(False),
                )
            )
        )
        .scalars()
        .all()
    )
    video_lines = await load_video_status_lines(session, [p.id for p in projects])
    titles = {p.id: p.title for p in projects}

    tasks = (
        (
            await session.execute(
                select(Task)
                .where(Task.state.in_(("queued", "running")))
                .order_by(Task.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    projects_with_tasks: set[uuid.UUID] = set()
    for task in tasks:
        if task.project_id is not None:
            projects_with_tasks.add(task.project_id)
        items.append(
            activity_item(
                kind="task",
                item_id=task.id,
                label=task.title,
                state=task.state,
                started_at=task.started_at,
                project_id=task.project_id,
                project_title=titles.get(task.project_id) if task.project_id is not None else None,
                task_id=task.id,
                progress=task.progress,
                detail=task.detail,
            )
        )

    transcribing = (
        (
            await session.execute(
                select(Message)
                .where(
                    Message.role == "owner",
                    Message.transcription_state.in_(_TRANSCRIBING_STATES),
                )
                .order_by(Message.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    for message in transcribing:
        items.append(
            activity_item(
                kind="transcription",
                item_id=message.id,
                label="Transcribing your note",
                state=message.transcription_state or "pending",
                started_at=message.created_at,
                project_id=message.project_id,
                project_title=titles.get(message.project_id) if message.project_id else None,
                detail="the director reads it next",
            )
        )

    # A project between tasks still shows its phase (planning, reviewing,
    # writing the brief) so "Working now" never goes empty mid-run.
    for project in projects:
        if project.id in projects_with_tasks:
            continue
        run = (
            await session.execute(
                select(Run)
                .where(
                    Run.project_id == project.id,
                    Run.state.in_(("queued", "running")),
                )
                .order_by(Run.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        label = project.status_line.strip()
        if project.state == "producing":
            label = (video_lines.get(project.id) or label).strip()
        if label == "":
            label = "Working" if project.state == "producing" else "Planning the research"
        items.append(
            activity_item(
                kind="phase",
                item_id=project.id,
                label=label,
                state=project.state,
                started_at=run.started_at if run is not None else project.updated_at,
                project_id=project.id,
                project_title=project.title,
            )
        )

    items.sort(key=lambda item: (item["started_at"] is None, item["started_at"] or ""))
    return items


def _round_duration(seconds: float) -> str:
    minutes = max(1, round(seconds / 60 / 5) * 5)
    if minutes < 60:
        return f"about {minutes} minute{'s' if minutes != 1 else ''}"
    hours = round(minutes / 60)
    return f"about {hours} hour{'s' if hours != 1 else ''}"


async def research_expectation(session: AsyncSession) -> str | None:
    """ "Research usually takes about N minutes", from finished explore runs.

    ``None`` when this studio has no finished research runs yet: an honest
    expectation comes from stored runs only, never invented (usage
    review 3).
    """
    rows = (
        await session.execute(
            select(Run.started_at, Run.finished_at).where(
                Run.kind == "explore",
                Run.state == "done",
                Run.started_at.is_not(None),
                Run.finished_at.is_not(None),
            )
        )
    ).all()
    durations = [
        (finished - started).total_seconds()
        for started, finished in rows
        if finished is not None and started is not None and finished > started
    ]
    if not durations:
        return None
    median = statistics.median(durations)
    return f"Research usually takes {_round_duration(median)}."
