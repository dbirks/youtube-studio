"""HTTP routes for publishing: the page, the draft, approval, resume, list.

Contract: docs/contracts/app.md — ``GET/PUT /api/revisions/{id}/publish``,
``POST /api/revisions/{id}/approve``, ``POST
/api/revisions/{id}/publish/resume`` and ``GET /api/publishing``. All the
behavior lives in ``services/publish_page.py``; uploads run in the durable
``PublishRunner`` (app wiring note in that module). Errors use the contract
envelope: 409 ``intent_changed`` for a stale approval digest, plain-words
refusals when the channel is missing or files moved.
"""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from studio.config import Settings
from studio.core.services import publish_page
from studio.db import session_scope

router = APIRouter(prefix="/api")


async def get_session(request: Request):
    async for session in session_scope(request.app.state.session_factory):
        yield session


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


# Module-level Depends singletons (the repo lints B008 on default-Depends).
SessionDep = Depends(get_session, scope="function")
SettingsDep = Depends(get_settings)


class PublishFieldsRequest(BaseModel):
    fields: dict[str, Any]


class ApproveRequest(BaseModel):
    intent_digest: str


@router.get("/revisions/{revision_id}/publish")
async def get_publish_page(
    revision_id: uuid.UUID,
    session: AsyncSession = SessionDep,
    app_settings: Settings = SettingsDep,
) -> dict[str, Any]:
    return await publish_page.get_page(session, app_settings, revision_id)


@router.put("/revisions/{revision_id}/publish")
async def put_publish_fields(
    revision_id: uuid.UUID,
    body: PublishFieldsRequest,
    session: AsyncSession = SessionDep,
    app_settings: Settings = SettingsDep,
) -> dict[str, Any]:
    return await publish_page.update_fields(session, app_settings, revision_id, body.fields)


@router.post("/revisions/{revision_id}/approve")
async def approve_publish(
    revision_id: uuid.UUID,
    body: ApproveRequest,
    session: AsyncSession = SessionDep,
    app_settings: Settings = SettingsDep,
) -> dict[str, Any]:
    return await publish_page.approve(session, app_settings, revision_id, body.intent_digest)


@router.post("/revisions/{revision_id}/publish/resume")
async def resume_publish(
    revision_id: uuid.UUID,
    session: AsyncSession = SessionDep,
    app_settings: Settings = SettingsDep,
) -> dict[str, Any]:
    return await publish_page.resume(session, app_settings, revision_id)


@router.get("/publishing")
async def list_publishing(session: AsyncSession = SessionDep) -> dict[str, Any]:
    return {"items": await publish_page.list_publishing(session)}
