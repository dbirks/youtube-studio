"""Message service: cursor pagination and owner note submission."""

import uuid
from datetime import datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core import events
from studio.core.jobs import JobLauncher
from studio.core.models import Card, Message, Project, Run
from studio.core.services.serializers import message_dict
from studio.errors import ApiError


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
    return [message_dict(m, by_msg.get(m.id, [])) for m in messages]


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
