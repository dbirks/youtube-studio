"""Project, shell, home, and exploration continuation services."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core import events
from studio.core.jobs import JobLauncher
from studio.core.models import (
    Artifact,
    Candidate,
    Card,
    Message,
    Project,
    Revision,
    Run,
    Task,
)
from studio.core.services import shell as shell_service
from studio.core.services.messages import _attach_cards
from studio.core.services.serializers import (
    artifact_dict,
    candidate_dict,
    card_dict,
    name_revision_ids,
    project_dict,
    task_dict,
)
from studio.core.services.status_line import (
    load_video_status_lines,
    status_line_for_candidates,
)
from studio.errors import ApiError

_MEDIA_ARTIFACT_KINDS = frozenset({"video", "poster", "srt", "vtt", "audio"})


def _project_dict_with_line(proj: Project, line: str | None) -> dict:
    data = project_dict(proj)
    if proj.state != "researching" and line is not None:
        data["status_line"] = line
    return data


def _project_dict_with_candidates(proj: Project, candidates: list[dict]) -> dict:
    return _project_dict_with_line(proj, status_line_for_candidates(candidates))


async def _project_dicts_with_video_lines(
    session: AsyncSession, projects: Sequence[Project]
) -> list[dict]:
    lines = await load_video_status_lines(session, [project.id for project in projects])
    return [_project_dict_with_line(project, lines[project.id]) for project in projects]


async def _candidates_for_project(session: AsyncSession, project_id: uuid.UUID) -> list[dict]:
    candidates = (
        (
            await session.execute(
                select(Candidate)
                .where(Candidate.project_id == project_id)
                .order_by(Candidate.position.asc(), Candidate.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    if not candidates:
        return []
    cand_ids = [c.id for c in candidates]
    revisions = (
        (
            await session.execute(
                select(Revision)
                .where(Revision.candidate_id.in_(cand_ids))
                .order_by(Revision.number.desc())
            )
        )
        .scalars()
        .all()
    )
    by_cand: dict[uuid.UUID, list[Revision]] = {}
    for rev in revisions:
        by_cand.setdefault(rev.candidate_id, []).append(rev)
    return [candidate_dict(c, by_cand.get(c.id, [])) for c in candidates]


async def get_shell(session: AsyncSession) -> dict:
    badge = (
        await session.execute(
            select(func.count())
            .select_from(Card)
            .where(
                Card.state == "open",
                Card.kind.in_(("question", "change_to_approve", "idea")),
            )
        )
    ).scalar_one()
    active_projects = (
        (
            await session.execute(
                select(Project)
                .where(Project.state != "archived")
                .order_by(Project.updated_at.desc())
            )
        )
        .scalars()
        .all()
    )
    running_tasks = (
        await session.execute(
            select(func.count()).select_from(Task).where(Task.state.in_(("queued", "running")))
        )
    ).scalar_one()
    # One activity list feeds the header pill, the Home panel and the sidebar
    # (usage review 2); running_tasks stays as the task-row count.
    activity = await shell_service.get_activity(session)
    return {
        "badge": int(badge),
        "active_projects": await _project_dicts_with_video_lines(session, active_projects),
        "running_tasks": int(running_tasks),
        "activity": activity,
        "expectation": await shell_service.research_expectation(session),
    }


async def get_home(session: AsyncSession) -> dict:
    ready_proj = (
        await session.execute(
            select(Project)
            .where(Project.state == "ready")
            .order_by(Project.updated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if ready_proj is None:
        ready_proj = (
            await session.execute(
                select(Project)
                .join(Candidate, Candidate.project_id == Project.id)
                .where(
                    Project.state != "archived",
                    Candidate.latest_ready_revision_id.is_not(None),
                )
                .order_by(Project.updated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    ready = None
    if ready_proj is not None:
        ready_candidates = await _candidates_for_project(session, ready_proj.id)
        ready = {
            "project": _project_dict_with_candidates(ready_proj, ready_candidates),
            "candidates": ready_candidates,
        }
        # Older picks stored the revision id the model chose ("Watch 4bbc8b63
        # first…"); the card names videos by title, so id and title are
        # matched here for rows written before the pick stored titles.
        suggestion = ready["project"]["suggestion"]
        if suggestion:
            titles = {
                revision["id"]: candidate["title"]
                for candidate in ready_candidates
                for revision in candidate["revisions"]
            }
            ready["project"]["suggestion"] = name_revision_ids(suggestion, titles)

    questions = (
        (
            await session.execute(
                select(Card)
                .where(Card.state == "open", Card.kind == "question")
                .order_by(Card.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    ideas = (
        (
            await session.execute(
                select(Card)
                .where(Card.state == "open", Card.kind == "idea")
                .order_by(Card.created_at.desc())
            )
        )
        .scalars()
        .all()
    )

    recent_msgs = list(
        reversed(
            (
                await session.execute(
                    select(Message).order_by(Message.created_at.desc(), Message.id.desc()).limit(20)
                )
            )
            .scalars()
            .all()
        )
    )
    tasks = (
        (
            await session.execute(
                select(Task)
                .where(Task.state.in_(("queued", "running", "failed")))
                .order_by(Task.created_at.desc())
                .limit(20)
            )
        )
        .scalars()
        .all()
    )

    has_sample = (
        await session.execute(
            select(func.count()).select_from(Project).where(Project.is_sample.is_(True))
        )
    ).scalar_one()
    banners = (
        [{"code": "sample_data", "text": "Sample projects are shown for preview."}]
        if has_sample
        else []
    )

    return {
        "ready": ready,
        "questions": [card_dict(c) for c in questions],
        "ideas": [card_dict(c) for c in ideas],
        "messages": await _attach_cards(session, recent_msgs),
        "tasks": [task_dict(t) for t in tasks],
        "banners": banners,
        "activity": await shell_service.get_activity(session),
        "expectation": await shell_service.research_expectation(session),
    }


async def list_projects(session: AsyncSession) -> list[dict]:
    rows = (
        (await session.execute(select(Project).order_by(Project.updated_at.desc()))).scalars().all()
    )
    return await _project_dicts_with_video_lines(session, rows)


async def get_project(session: AsyncSession, project_id: uuid.UUID) -> dict:
    proj = (
        await session.execute(select(Project).where(Project.id == project_id))
    ).scalar_one_or_none()
    if proj is None:
        raise ApiError(404, "not_found", "project not found", project_id=str(project_id))

    candidates = await _candidates_for_project(session, proj.id)
    tasks = (
        (
            await session.execute(
                select(Task).where(Task.project_id == proj.id).order_by(Task.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    cards = (
        (
            await session.execute(
                select(Card).where(Card.project_id == proj.id).order_by(Card.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    msgs = (
        (
            await session.execute(
                select(Message)
                .where(Message.project_id == proj.id)
                .order_by(Message.created_at.asc(), Message.id.asc())
            )
        )
        .scalars()
        .all()
    )
    research = (
        (
            await session.execute(
                select(Artifact)
                .where(
                    Artifact.project_id == proj.id,
                    Artifact.kind.notin_(_MEDIA_ARTIFACT_KINDS),
                )
                .order_by(Artifact.created_at.desc())
            )
        )
        .scalars()
        .all()
    )

    return {
        "project": _project_dict_with_candidates(proj, candidates),
        "candidates": candidates,
        "tasks": [task_dict(t) for t in tasks],
        "cards": [card_dict(c) for c in cards],
        "messages": await _attach_cards(session, list(msgs)),
        "research": [artifact_dict(a) for a in research],
    }


async def request_more(
    session: AsyncSession,
    launcher: JobLauncher,
    project_id: uuid.UUID,
    note: str,
) -> dict:
    cleaned = note.strip()
    if not cleaned:
        raise ApiError(422, "validation_error", "note must not be empty")
    proj = (
        await session.execute(select(Project).where(Project.id == project_id).with_for_update())
    ).scalar_one_or_none()
    if proj is None:
        raise ApiError(404, "not_found", "project not found", project_id=str(project_id))

    now = datetime.now(UTC)
    run = Run(project_id=proj.id, kind="more", state="queued", note=cleaned)
    session.add(run)
    await session.flush()

    proj.state = "researching"
    proj.status_line = "Researching follow-up..."
    proj.updated_at = now
    await session.flush()

    await launcher.start_explore(session, proj.id, run.id, note=cleaned)
    await events.append(session, "project.updated", proj.id, proj.id)
    return {"run_id": str(run.id)}
