"""HTTP routes for shell, home, messages, projects, revisions, cards, and tasks."""

import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.jobs import JobLauncher
from studio.core.routes_editorial import router as editorial_router
from studio.core.routes_narration import router as narration_router
from studio.core.routes_publish import router as publish_router
from studio.core.routes_records import router as records_router
from studio.core.routes_research import router as research_router
from studio.core.routes_voices import router as voices_router
from studio.core.schemas import (
    CardOut,
    MessageOut,
    ProjectOut,
    RevisionOut,
    RevisionSummaryOut,
    TaskOut,
)
from studio.core.schemas_api import (
    CardActionRequest,
    CombineRevisionsRequest,
    CreateMessageRequest,
    HomeResponse,
    MessagesResponse,
    MoreRequest,
    MoreResponse,
    ProjectDetailResponse,
    RestoreRevisionRequest,
    ShellResponse,
)
from studio.core.services import captures, cards, messages, projects, revisions, tasks
from studio.db import session_scope
from studio.errors import ApiError

router = APIRouter(prefix="/api")


def get_launcher(request: Request) -> JobLauncher:
    return request.app.state.job_launcher


async def get_session(request: Request):
    async for session in session_scope(request.app.state.session_factory):
        yield session


def _parse_uuid(value: str, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise ApiError(422, "validation_error", f"{field} must be a UUID") from None


@router.get("/shell", response_model=ShellResponse)
async def get_shell(session: AsyncSession = Depends(get_session, scope="function")):
    return await projects.get_shell(session)


@router.get("/home", response_model=HomeResponse)
async def get_home(session: AsyncSession = Depends(get_session, scope="function")):
    return await projects.get_home(session)


@router.get("/messages", response_model=MessagesResponse)
async def list_messages(
    project_id: str | None = Query(default=None),
    before: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session, scope="function"),
):
    pid = _parse_uuid(project_id, "project_id") if project_id else None
    return await messages.list_messages(session, project_id=pid, before=before, limit=limit)


@router.post("/messages", status_code=201, response_model=MessageOut)
async def create_message(
    body: CreateMessageRequest,
    session: AsyncSession = Depends(get_session, scope="function"),
    launcher: JobLauncher = Depends(get_launcher),
):
    pid = _parse_uuid(body.project_id, "project_id") if body.project_id else None
    return await messages.create_message(session, launcher, text=body.text, project_id=pid)


@router.get("/projects", response_model=list[ProjectOut])
async def list_projects(session: AsyncSession = Depends(get_session, scope="function")):
    return await projects.list_projects(session)


@router.get("/projects/{project_id}", response_model=ProjectDetailResponse)
async def get_project(
    project_id: uuid.UUID,
    session: AsyncSession = Depends(get_session, scope="function"),
):
    return await projects.get_project(session, project_id)


@router.get("/revisions/{revision_id}", response_model=RevisionOut)
async def get_revision(
    revision_id: uuid.UUID,
    session: AsyncSession = Depends(get_session, scope="function"),
):
    return await revisions.get_revision(session, revision_id)


@router.post("/revisions/{revision_id}/restore", status_code=201, response_model=RevisionSummaryOut)
async def restore_revision(
    revision_id: uuid.UUID,
    body: RestoreRevisionRequest,
    session: AsyncSession = Depends(get_session, scope="function"),
):
    return await revisions.restore_revision(session, revision_id, body.as_)


@router.post("/revisions/{revision_id}/retry", status_code=202, response_model=RevisionSummaryOut)
async def retry_revision(
    revision_id: uuid.UUID,
    session: AsyncSession = Depends(get_session, scope="function"),
    launcher: JobLauncher = Depends(get_launcher),
):
    return await revisions.retry_revision(session, launcher, revision_id)


@router.post("/captures/{capture_id}/retry", status_code=202)
async def retry_capture_transcription(
    capture_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session, scope="function"),
    launcher: JobLauncher = Depends(get_launcher),
):
    """Queue a failed voice-note transcription again; 202 with the capture.

    Only a capture whose transcription job is ``failed`` can be retried
    (a second press while queued or running is a 409). The worker re-runs
    the capture workflow under a fresh workflow id, so the note's remark is
    produced even though the first attempt's stored outcome was an error.
    """
    return await captures.retry_transcription(
        session, launcher, request.app.state.settings, capture_id
    )


@router.post("/revisions/{revision_id}/stop", status_code=202, response_model=RevisionOut)
async def stop_revision(
    revision_id: uuid.UUID,
    session: AsyncSession = Depends(get_session, scope="function"),
    launcher: JobLauncher = Depends(get_launcher),
):
    """Stop a video being made; the worker cancels it and keeps the work."""
    await revisions.stop_revision(session, launcher, revision_id)
    return await revisions.get_revision(session, revision_id)


@router.post("/projects/{project_id}/combine", status_code=202, response_model=RevisionSummaryOut)
async def combine_revisions(
    project_id: uuid.UUID,
    body: CombineRevisionsRequest,
    session: AsyncSession = Depends(get_session, scope="function"),
    launcher: JobLauncher = Depends(get_launcher),
):
    vis_id = _parse_uuid(body.visuals_revision_id, "visuals_revision_id")
    scr_id = _parse_uuid(body.script_revision_id, "script_revision_id")
    return await revisions.combine_revisions(
        session, launcher, project_id, vis_id, scr_id, note=body.note
    )


@router.post("/projects/{project_id}/more", status_code=202, response_model=MoreResponse)
async def request_more(
    project_id: uuid.UUID,
    body: MoreRequest,
    session: AsyncSession = Depends(get_session, scope="function"),
    launcher: JobLauncher = Depends(get_launcher),
):
    return await projects.request_more(session, launcher, project_id, body.note)


@router.post("/cards/{card_id}/actions", response_model=CardOut)
async def act_on_card(
    card_id: uuid.UUID,
    body: CardActionRequest,
    session: AsyncSession = Depends(get_session, scope="function"),
    launcher: JobLauncher = Depends(get_launcher),
):
    return await cards.act_on_card(session, launcher, card_id, body.intent, body.args)


@router.post("/tasks/{task_id}/stop", response_model=TaskOut)
async def stop_task(
    task_id: uuid.UUID,
    session: AsyncSession = Depends(get_session, scope="function"),
    launcher: JobLauncher = Depends(get_launcher),
):
    return await tasks.stop_task(session, launcher, task_id)


@router.post("/tasks/{task_id}/retry", response_model=TaskOut)
async def retry_task(
    task_id: uuid.UUID,
    session: AsyncSession = Depends(get_session, scope="function"),
    launcher: JobLauncher = Depends(get_launcher),
):
    return await tasks.retry_task(session, launcher, task_id)


def include_core_routes(app) -> None:
    app.include_router(router)
    app.include_router(editorial_router)
    app.include_router(publish_router)
    app.include_router(records_router)
    app.include_router(research_router)
    app.include_router(narration_router)
    app.include_router(voices_router)
