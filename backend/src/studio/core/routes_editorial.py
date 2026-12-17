"""HTTP routes for library, media, settings, guidance, events, and publish stubs."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.config import Settings
from studio.core import events
from studio.core.media import range_file_response, resolve_artifact_path
from studio.core.models import Artifact
from studio.core.schemas_api import (
    GuidanceActionResponse,
    GuidanceEditRequest,
    GuidanceProjectOnlyRequest,
    GuidanceResponse,
    LibraryResponse,
    SettingResponse,
)
from studio.core.services import guidance, library
from studio.core.services import settings as settings_service
from studio.db import session_scope
from studio.errors import ApiError

router = APIRouter(prefix="/api")


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


async def get_session(request: Request):
    async for session in session_scope(request.app.state.session_factory):
        yield session


@router.get("/library", response_model=LibraryResponse)
async def get_library(
    q: str = Query(default=""),
    filter: str = Query(default=""),
    session: AsyncSession = Depends(get_session),
):
    return await library.search_library(session, q=q, filter_value=filter)


@router.get("/media/{artifact_id}")
async def get_media(
    artifact_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    app_settings: Settings = Depends(get_settings),
):
    art = (
        await session.execute(select(Artifact).where(Artifact.id == artifact_id))
    ).scalar_one_or_none()
    if art is None or not art.path:
        raise ApiError(404, "not_found", "media artifact not found", artifact_id=str(artifact_id))
    resolved = resolve_artifact_path(app_settings.media_dir, art.path)
    return range_file_response(
        resolved,
        art.mime_type or "application/octet-stream",
        request.headers.get("range"),
    )


@router.get("/settings/{section}", response_model=SettingResponse)
async def get_setting(
    section: str,
    session: AsyncSession = Depends(get_session),
    app_settings: Settings = Depends(get_settings),
):
    return await settings_service.get_setting(session, app_settings, section)


@router.put("/settings/{section}", response_model=SettingResponse)
async def put_setting(
    section: str,
    body: dict[str, Any],
    session: AsyncSession = Depends(get_session),
    app_settings: Settings = Depends(get_settings),
):
    return await settings_service.put_setting(session, app_settings, section, body)


@router.get("/guidance", response_model=GuidanceResponse)
async def get_guidance(session: AsyncSession = Depends(get_session)):
    return await guidance.get_guidance(session)


@router.post("/guidance/proposals/{proposal_id}/accept", response_model=GuidanceActionResponse)
async def accept_guidance_proposal(
    proposal_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
):
    return await guidance.accept_proposal(session, proposal_id)


@router.post("/guidance/proposals/{proposal_id}/reject", response_model=GuidanceActionResponse)
async def reject_guidance_proposal(
    proposal_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
):
    return await guidance.reject_proposal(session, proposal_id)


@router.post("/guidance/proposals/{proposal_id}/edit", response_model=GuidanceActionResponse)
async def edit_guidance_proposal(
    proposal_id: uuid.UUID,
    body: GuidanceEditRequest,
    session: AsyncSession = Depends(get_session),
):
    return await guidance.edit_proposal(
        session,
        proposal_id,
        title=body.title,
        diff_text=body.diff_text,
        proposed_content=body.proposed_content,
        apply=body.apply,
    )


@router.post(
    "/guidance/proposals/{proposal_id}/project_only",
    response_model=GuidanceActionResponse,
)
async def project_only_guidance_proposal(
    proposal_id: uuid.UUID,
    body: GuidanceProjectOnlyRequest | None = None,
    session: AsyncSession = Depends(get_session),
):
    pid: uuid.UUID | None = None
    if body and body.project_id:
        try:
            pid = uuid.UUID(body.project_id)
        except ValueError:
            raise ApiError(422, "validation_error", "project_id must be a UUID") from None
    return await guidance.project_only_proposal(session, proposal_id, project_id=pid)


@router.get("/revisions/{revision_id}/publish")
async def get_publish_stub(revision_id: uuid.UUID) -> Response:
    raise ApiError(501, "not_implemented", "publishing endpoints are not implemented yet")


@router.put("/revisions/{revision_id}/publish")
async def put_publish_stub(revision_id: uuid.UUID) -> Response:
    raise ApiError(501, "not_implemented", "publishing endpoints are not implemented yet")


@router.post("/revisions/{revision_id}/approve")
async def approve_publish_stub(revision_id: uuid.UUID) -> Response:
    raise ApiError(501, "not_implemented", "publishing endpoints are not implemented yet")


@router.get("/events")
async def sse_events(
    request: Request,
    after: int = Query(default=0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    app_settings: Settings = Depends(get_settings),
):
    cursor = after
    if last_event_id is not None and last_event_id.strip() != "":
        try:
            parsed = int(last_event_id.strip())
        except ValueError:
            raise ApiError(422, "validation_error", "Last-Event-ID must be an integer") from None
        if parsed < 0:
            raise ApiError(422, "validation_error", "Last-Event-ID must not be negative")
        cursor = parsed

    gen = events.stream_events(
        request,
        request.app.state.session_factory,
        app_settings.database_url,
        after_seq=cursor,
        heartbeat_s=app_settings.sse_heartbeat_s,
    )
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
