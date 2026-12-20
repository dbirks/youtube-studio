"""HTTP routes for record reads: message transcripts and capture events.

Contract: docs/contracts/app.md — ``GET /api/messages/{id}/transcripts`` and
``GET /api/captures/{id}/events``. Both are plain reads; unknown ids are 404
in the usual ``{"error": {...}}`` envelope.
"""

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.services import records
from studio.db import session_scope

router = APIRouter(prefix="/api")


async def get_session(request: Request):
    async for session in session_scope(request.app.state.session_factory):
        yield session


# Module-level Depends singleton (the repo lints B008; this file avoids the
# per-file-ignore like routes_narration does).
SessionDep = Depends(get_session, scope="function")


@router.get("/messages/{message_id}/transcripts")
async def get_message_transcripts(message_id: uuid.UUID, session: AsyncSession = SessionDep):
    return await records.message_transcripts(session, message_id)


@router.get("/captures/{capture_id}/events")
async def get_capture_events(capture_id: uuid.UUID, session: AsyncSession = SessionDep):
    return await records.capture_events(session, capture_id)
