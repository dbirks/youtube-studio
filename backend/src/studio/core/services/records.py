"""Record reads: per-message transcripts and stored capture context events."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.models import Message
from studio.core.models_content import Transcript
from studio.errors import ApiError
from studio.models import Capture, CaptureEvent

#: Transcript steps exposed by GET /api/messages/{id}/transcripts, in pipeline
#: order. "corrections" has no storage step yet — the director pipeline writes
#: raw, cleaned and interpretation transcripts only — so it stays null until
#: one exists (documented in docs/contracts/app.md).
TRANSCRIPT_VARIANTS = ("raw", "cleaned", "interpretation", "corrections")
#: Variants the pipeline actually stores (a subset of TRANSCRIPT_VARIANTS).
_STORED_VARIANTS = ("raw", "cleaned", "interpretation")


async def message_transcripts(session: AsyncSession, message_id: uuid.UUID) -> dict:
    """The finished transcript text of each step for a message, else null.

    A step counts as finished only in state ``done``; pending, running and
    failed steps are null (the message's own ``transcription`` state carries
    progress and failure detail).
    """
    message = (
        await session.execute(select(Message).where(Message.id == message_id))
    ).scalar_one_or_none()
    if message is None:
        raise ApiError(404, "not_found", "message not found")
    rows = (
        (
            await session.execute(
                select(Transcript)
                .where(
                    Transcript.message_id == message_id,
                    Transcript.variant.in_(_STORED_VARIANTS),
                )
                .order_by(Transcript.updated_at.asc())
            )
        )
        .scalars()
        .all()
    )
    texts = {row.variant: row.text for row in rows if row.state == "done"}
    return {variant: texts.get(variant) for variant in TRANSCRIPT_VARIANTS}


async def capture_events(session: AsyncSession, capture_id: uuid.UUID) -> dict:
    """Stored context events for a capture, in recording order (client_seq)."""
    capture = (
        await session.execute(select(Capture).where(Capture.id == capture_id))
    ).scalar_one_or_none()
    if capture is None:
        raise ApiError(404, "not_found", "capture not found")
    rows = (
        (
            await session.execute(
                select(CaptureEvent)
                .where(CaptureEvent.capture_id == capture_id)
                .order_by(CaptureEvent.client_seq.asc())
            )
        )
        .scalars()
        .all()
    )
    return {
        "events": [
            {
                "client_seq": row.client_seq,
                "at_ms": row.at_ms,
                "type": row.type,
                "payload": row.payload,
                "created_at": row.created_at,
            }
            for row in rows
        ]
    }
