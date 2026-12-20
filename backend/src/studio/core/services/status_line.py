"""The owner's short, truthful count of a project's videos.

A candidate is ready when any of its revisions is ready (the candidate's
``latest_ready_revision_id`` is the usual pointer to that revision). Otherwise
its newest revision decides whether it is still being made, failed, or was
stopped by the owner. Keep this classification in one place: the stored
status line, API responses, and the activity list all use it.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

IN_FLIGHT_REVISION_STATES = (
    "queued",
    "running",
    "scripting",
    "voicing",
    "animating",
    "rendering",
    "checking",
)
STOPPED_REVISION_ERROR = "Stopped by owner"


@dataclass(frozen=True)
class VideoCounts:
    ready: int = 0
    failed: int = 0
    in_progress: int = 0
    stopped: int = 0


def count_videos(candidates: Iterable[Mapping[str, Any]]) -> VideoCounts:
    """Count candidates using ready-revision priority and newest-revision truth."""
    ready = failed = in_progress = stopped = 0
    for candidate in candidates:
        revisions = [
            revision
            for revision in (candidate.get("revisions") or [])
            if isinstance(revision, Mapping)
        ]
        if candidate.get("latest_ready_revision_id") is not None or any(
            revision.get("state") == "ready" for revision in revisions
        ):
            ready += 1
            continue
        if not revisions:
            continue
        newest = max(revisions, key=lambda revision: int(revision.get("number", 0)))
        state = str(newest.get("state") or "")
        if state == "ready":
            ready += 1
        elif state in IN_FLIGHT_REVISION_STATES:
            in_progress += 1
        elif state == "failed":
            if newest.get("error") == STOPPED_REVISION_ERROR:
                stopped += 1
            else:
                failed += 1
    return VideoCounts(
        ready=ready,
        failed=failed,
        in_progress=in_progress,
        stopped=stopped,
    )


def video_status_line(counts: VideoCounts) -> str | None:
    """Format counts plainly, or return None when there are no video rows."""
    if counts.ready + counts.failed + counts.in_progress + counts.stopped == 0:
        return None
    parts: list[str] = []
    if counts.ready:
        noun = "video" if counts.ready == 1 else "videos"
        parts.append(f"{counts.ready} {noun} ready")
    else:
        parts.append("No videos ready")
    if counts.failed:
        parts.append(f"{counts.failed} failed")
    if counts.stopped:
        parts.append(f"{counts.stopped} stopped")
    if counts.in_progress:
        parts.append(f"{counts.in_progress} in progress")
    return ", ".join(parts)


def status_line_for_candidates(candidates: Iterable[Mapping[str, Any]]) -> str | None:
    return video_status_line(count_videos(candidates))


async def load_video_status_lines(
    session: AsyncSession, project_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, str | None]:
    """Derive lines from current rows without trusting stale stored text.

    This is deliberately a read-only query. Projects with no candidates have
    no video count and keep their research/phase status line instead.
    """
    ids = list(dict.fromkeys(project_ids))
    if not ids:
        return {}

    # Local imports keep the pure counting helpers usable by the synchronous
    # production worker without initializing the ORM model registry.
    from studio.core.models import Candidate, Revision

    candidates = (
        (await session.execute(select(Candidate).where(Candidate.project_id.in_(ids))))
        .scalars()
        .all()
    )
    revisions = (
        (
            await session.execute(
                select(Revision).where(Revision.project_id.in_(ids)).order_by(Revision.number)
            )
        )
        .scalars()
        .all()
    )
    revisions_by_candidate: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for revision in revisions:
        revisions_by_candidate.setdefault(revision.candidate_id, []).append(
            {
                "number": revision.number,
                "state": revision.state,
                "error": revision.error,
            }
        )
    candidates_by_project: dict[uuid.UUID, list[dict[str, Any]]] = {pid: [] for pid in ids}
    for candidate in candidates:
        if candidate.project_id not in candidates_by_project:
            continue
        candidates_by_project[candidate.project_id].append(
            {
                "latest_ready_revision_id": candidate.latest_ready_revision_id,
                "revisions": revisions_by_candidate.get(candidate.id, []),
            }
        )
    return {pid: status_line_for_candidates(candidates_by_project[pid]) for pid in ids}


async def refresh_status_line(session: AsyncSession, project_id: uuid.UUID) -> str | None:
    """Update a project's stored line inside the caller's transaction."""
    from studio.core.models import Project

    project = await session.get(Project, project_id)
    if project is None:
        return None
    line = (await load_video_status_lines(session, [project_id]))[project_id]
    if line is not None and project.status_line != line:
        project.status_line = line
        project.updated_at = datetime.now(UTC)
    return line
