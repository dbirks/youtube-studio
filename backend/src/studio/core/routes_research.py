"""HTTP route for the research page read.

Contract: docs/contracts/app.md — ``GET /api/projects/{id}/research`` returns
what the director found during research (owner note, mental object, claims,
sources, treatments, tasks, open points). Plain read; an unknown project is a
404 in the usual ``{"error": {...}}`` envelope.
"""

import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.services import research_page
from studio.db import session_scope

router = APIRouter(prefix="/api")


async def get_session(request: Request):
    async for session in session_scope(request.app.state.session_factory):
        yield session


# Module-level Depends singleton (the repo lints B008; this file avoids the
# per-file-ignore the way routes_records does).
SessionDep = Depends(get_session, scope="function")


@router.get("/projects/{project_id}/research")
async def get_research_page(project_id: uuid.UUID, session: AsyncSession = SessionDep):
    return await research_page.get_research_page(session, project_id)
