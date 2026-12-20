"""Message service: cursor pagination and owner note submission."""

import uuid
from datetime import datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core import events
from studio.core.jobs import JobLauncher
from studio.core.models import Card, Message, Project, Run
from studio.core.models_content import Transcript
from studio.core.services.serializers import message_dict
from studio.errors import ApiError
from studio.models import TranscriptionJob


async def _attach_transcription_jobs(
    session: AsyncSession, messages: list[Message], payloads: list[dict]
) -> None:
    """Derive a voice note's transcription state so it is true at every moment.

    The director writes ``message.transcription_state`` through idempotent
    effects keyed per capture, so a retried note's workflow skips those
    updates; the job row (written directly, reset by the Retry endpoint) is
    the source of truth. But the job only moves to ``done`` when triage
    finishes, so between "transcript saved" and "director answered" it still
    reads pending/running while the transcript already exists. A finished
    transcript row for the capture is the truth for the "Transcribed" step,
    so it reads as ``done`` unless the job says otherwise:

    - ``failed`` wins over everything (the failure can land after a transcript
      was saved); its one-line ``failure`` rides along for "Try again".
    - ``queued`` (a Retry press) reads as ``pending``: the note is back to the
      waiting text even if a previous attempt left a transcript.
    - Otherwise a done transcript reads as ``done``, and the job's own state
      (``pending``/``running``/``done``) covers the moments before it.
    """
    capture_ids = [m.capture_id for m in messages if m.capture_id is not None]
    if not capture_ids:
        return
    rows = (
        await session.execute(
            select(
                TranscriptionJob.capture_id,
                TranscriptionJob.state,
                TranscriptionJob.failure,
            ).where(TranscriptionJob.capture_id.in_(capture_ids))
        )
    ).all()
    jobs = {row.capture_id: row for row in rows}
    transcribed = set(
        (
            await session.execute(
                select(Transcript.capture_id)
                .where(
                    Transcript.capture_id.in_(capture_ids),
                    Transcript.state == "done",
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    for msg, payload in zip(messages, payloads, strict=True):
        # Only the owner's own voice note has a transcription; a director reply linked to the
        # same recording (message.capture_id, for the review dock) must not read as one.
        if msg.capture_id is None or msg.role != "owner":
            continue
        job = jobs.get(msg.capture_id)
        if job is None:
            continue
        if job.state == "failed":
            state = "failed"
        elif job.state == "queued":
            state = "pending"
        elif msg.capture_id in transcribed:
            state = "done"
        elif job.state == "pending":
            state = "pending"
        else:
            state = job.state
        if payload["transcription"] is None:
            payload["transcription"] = {"state": state, "progress": None, "failure": None}
        else:
            payload["transcription"]["state"] = state
        payload["transcription"]["failure"] = job.failure if job.state == "failed" else None


async def _attach_cards(session: AsyncSession, messages: list[Message]) -> list[dict]:
    if not messages:
        return []
    msg_ids = [m.id for m in messages]
    cards = (
        (
            await session.execute(
                select(Card).where(Card.message_id.in_(msg_ids)).order_by(Card.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    by_msg: dict[uuid.UUID, list[Card]] = {}
    for card in cards:
        if card.message_id is not None:
            by_msg.setdefault(card.message_id, []).append(card)
    payloads = [message_dict(m, by_msg.get(m.id, [])) for m in messages]
    await _attach_transcription_jobs(session, messages, payloads)
    return payloads


async def list_messages(
    session: AsyncSession,
    *,
    project_id: uuid.UUID | None = None,
    before: str | None = None,
    limit: int = 50,
) -> dict:
    if limit < 1 or limit > 200:
        raise ApiError(422, "validation_error", "limit must be between 1 and 200")

    stmt = select(Message)
    if project_id is not None:
        stmt = stmt.where(Message.project_id == project_id)

    if before:
        cursor_dt: datetime | None = None
        cursor_id: uuid.UUID | None = None
        try:
            cursor_id = uuid.UUID(before)
        except ValueError:
            try:
                cursor_dt = datetime.fromisoformat(before.replace("Z", "+00:00"))
            except ValueError:
                raise ApiError(
                    422, "validation_error", "before must be a message UUID or RFC3339 timestamp"
                ) from None
        if cursor_id is not None:
            ref = (
                await session.execute(select(Message).where(Message.id == cursor_id))
            ).scalar_one_or_none()
            if ref is None:
                raise ApiError(404, "not_found", "cursor message not found")
            stmt = stmt.where(
                or_(
                    Message.created_at < ref.created_at,
                    and_(Message.created_at == ref.created_at, Message.id < ref.id),
                )
            )
        elif cursor_dt is not None:
            stmt = stmt.where(Message.created_at < cursor_dt)

    rows = (
        (
            await session.execute(
                stmt.order_by(Message.created_at.desc(), Message.id.desc()).limit(limit + 1)
            )
        )
        .scalars()
        .all()
    )
    has_more = len(rows) > limit
    page = list(reversed(rows[:limit]))
    return {
        "messages": await _attach_cards(session, page),
        "has_more": has_more,
    }


async def create_message(
    session: AsyncSession,
    launcher: JobLauncher,
    *,
    text: str,
    project_id: uuid.UUID | None = None,
) -> dict:
    cleaned = text.strip()
    if not cleaned:
        raise ApiError(422, "validation_error", "text must not be empty")
    if project_id is not None:
        exists = (
            await session.execute(select(Project.id).where(Project.id == project_id))
        ).scalar_one_or_none()
        if exists is None:
            raise ApiError(404, "not_found", "project not found", project_id=str(project_id))

    msg = Message(role="owner", project_id=project_id, text=cleaned)
    session.add(msg)
    await session.flush()

    run = Run(project_id=project_id, kind="triage", state="queued", note=cleaned)
    session.add(run)
    await session.flush()

    await launcher.start_explore(session, project_id, run.id, note=cleaned)
    await events.append(session, "message.created", project_id, msg.id)
    return message_dict(msg, [])
