"""HTTP routes for narration in the owner's own voice and revision export.

Contract: docs/contracts/app.md — the four narration endpoints plus
``GET /api/revisions/{id}/export``. Takes are checked by a background word
check (see ``services/narration.py``); a repeated capture returns the same
take; ``build`` queues one ``start_revise`` job and answers 409
``nothing_chosen`` when nothing is chosen; export streams a zip and refuses
revisions that are not ready, in plain words.
"""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.jobs import JobLauncher
from studio.core.services import export as export_service
from studio.core.services import narration as narration_service
from studio.db import session_scope
from studio.errors import ApiError

router = APIRouter(prefix="/api")


async def get_session(request: Request):
    async for session in session_scope(request.app.state.session_factory):
        yield session


def get_launcher(request: Request) -> JobLauncher:
    return request.app.state.job_launcher


# Module-level Depends singletons (the repo lints B008; only older route files
# carry the per-file-ignore, so this file avoids it like routes_voices does).
SessionDep = Depends(get_session, scope="function")
LauncherDep = Depends(get_launcher)


class TakeRequest(BaseModel):
    capture_id: str
    segment_id: str


class ChooseRequest(BaseModel):
    segment_id: str
    take_id: str | None = None


def _parse_uuid(value: str, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise ApiError(422, "validation_error", f"{field} must be a UUID") from None


@router.get("/revisions/{revision_id}/narration")
async def get_narration(
    revision_id: uuid.UUID, session: AsyncSession = SessionDep
) -> dict[str, Any]:
    return await narration_service.get_narration(session, revision_id)


@router.post("/revisions/{revision_id}/narration/takes", status_code=201)
async def create_take(
    revision_id: uuid.UUID,
    body: TakeRequest,
    session: AsyncSession = SessionDep,
):
    capture_id = _parse_uuid(body.capture_id, "capture_id")
    take, created = await narration_service.create_take(
        session, revision_id, capture_id, body.segment_id
    )
    if not created:
        # Contract: the same capture again returns the same take.
        return JSONResponse(status_code=200, content=take)
    return JSONResponse(status_code=201, content=take)


@router.post("/revisions/{revision_id}/narration/choose")
async def choose_take(
    revision_id: uuid.UUID,
    body: ChooseRequest,
    session: AsyncSession = SessionDep,
) -> dict[str, Any]:
    take_id = _parse_uuid(body.take_id, "take_id") if body.take_id is not None else None
    return await narration_service.choose_take(session, revision_id, body.segment_id, take_id)


@router.post("/revisions/{revision_id}/narration/build", status_code=202)
async def build_narration(
    revision_id: uuid.UUID,
    session: AsyncSession = SessionDep,
    launcher: JobLauncher = LauncherDep,
) -> dict[str, Any]:
    return await narration_service.build_narration(session, launcher, revision_id)


@router.get("/revisions/{revision_id}/export")
async def export_revision(
    revision_id: uuid.UUID,
    request: Request,
    session: AsyncSession = SessionDep,
):
    return await export_service.build_export(
        session, revision_id, request.app.state.settings.media_dir
    )
