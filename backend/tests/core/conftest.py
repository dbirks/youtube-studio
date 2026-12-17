"""Shared fixtures for tests/core."""

import asyncio
from pathlib import Path

import pytest
import uvicorn
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from studio.app import create_app
from studio.config import Settings
from studio.db import make_engine, make_session_factory

CORE_TABLES = (
    "publish_operation, approval, event, remark, revision, candidate, "
    "claim, source, job_outbox, transcript, artifact, card, message, "
    "task, run, guidance_proposal, guidance_version, setting, project, "
    "capture_event, capture_chunk, transcription_job, capture"
)


@pytest.fixture(autouse=True)
async def _clean_tables(database_url: str):
    """Clean all core and capture tables before and after every test."""
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {CORE_TABLES} CASCADE"))
        yield
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {CORE_TABLES} CASCADE"))
    finally:
        await engine.dispose()


@pytest.fixture
def core_settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        media_dir=tmp_path / "media",
        allowed_origins="http://testserver,http://localhost",
        sse_heartbeat_s=0.15,
        inference_api_key=None,
    )


@pytest.fixture
async def core_app(core_settings: Settings):
    application = create_app(core_settings)
    try:
        yield application
    finally:
        await application.state.finalize_runner.stop()
        await application.state.engine.dispose()


@pytest.fixture
async def core_client(core_app):
    transport = ASGITransport(app=core_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


@pytest.fixture
async def db_session(database_url: str):
    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    try:
        async with factory() as session:  # type: AsyncSession
            yield session
    finally:
        await engine.dispose()


class _ReadyServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = asyncio.Event()

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets=sockets)
        self.ready.set()


@pytest.fixture
async def live_client(core_app):
    """Client for a real server on a free port.

    Use this for /api/events: ASGITransport only returns once a response has
    finished, so an endless stream blocks it forever.
    """
    server = _ReadyServer(
        uvicorn.Config(core_app, host="127.0.0.1", port=0, log_level="warning", lifespan="off")
    )
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            await server.ready.wait()
        port = server.servers[0].sockets[0].getsockname()[1]
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10) as http_client:
            yield http_client
    finally:
        server.should_exit = True
        server.force_exit = True
        await asyncio.wait_for(serving, timeout=10)
