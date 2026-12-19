"""Shared fixtures and scripted test setup for director fast and crash tests."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from studio.config import Settings
from studio.director.config import set_model_override
from studio.director.db import dispose_engines, ensure_director_tables
from studio.director.explore_steps import set_research_test_hooks, set_runtime_settings
from studio.director.triage_steps import set_asr_override

BACKEND_DIR = Path(__file__).resolve().parents[2]
DIRECTOR_DB_URL = os.environ.get(
    "STUDIO_DIRECTOR_TEST_DB_URL",
    "postgresql+psycopg://studio:studio@127.0.0.1:55440/studio_director",
)

ALL_TABLES = (
    "director_effect, publish_operation, approval, event, remark, revision, candidate, "
    "claim, source, job_outbox, transcript, artifact, card, message, "
    "task, run, guidance_proposal, guidance_version, setting, project, "
    "capture_event, capture_chunk, transcription_job, capture"
)


@pytest.fixture(scope="session")
def database_url(request) -> str:
    """One database per session, created and dropped so parallel runs never collide."""
    import uuid

    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    base = make_url(DIRECTOR_DB_URL)
    live = any(item.get_closest_marker("live") for item in request.session.items)
    suffix = f"live_{uuid.uuid4().hex[:6]}" if live else f"t{uuid.uuid4().hex[:8]}"
    name = f"{base.database}_{suffix}"
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{name}"'))
        yield base.set(database=name).render_as_string(hide_password=False)
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def _apply_migrations(database_url: str) -> None:
    from alembic import command
    from alembic.config import Config

    os.environ["STUDIO_DATABASE_URL"] = database_url
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    command.upgrade(config, "head")
    for name, lgr in logging.Logger.manager.loggerDict.items():
        if isinstance(lgr, logging.Logger) and name.startswith("studio"):
            lgr.disabled = False
    ensure_director_tables(database_url)


@pytest.fixture
def dbos_schema(database_url: str):
    """Per-test DBOS schema name so background threads never deadlock across tests."""
    import uuid

    schema = f"dbos_test_{uuid.uuid4().hex[:8]}"
    yield schema
    from studio.director.db import get_sync_engine

    eng = get_sync_engine(database_url)
    with eng.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))


@pytest.fixture(autouse=True)
async def _clean_tables(database_url: str):
    """Reset app tables cleanly between tests."""
    set_model_override(None)
    set_asr_override(None)
    set_research_test_hooks()
    set_runtime_settings(None)
    dispose_engines()
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {ALL_TABLES} CASCADE"))
        yield
        set_model_override(None)
        set_asr_override(None)
        set_research_test_hooks()
        set_runtime_settings(None)
        dispose_engines()
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {ALL_TABLES} CASCADE"))
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def _reap_leftover_subprocesses():
    """No worker or fake renderer may outlive its test.

    The director crash/render tests spawn real worker subprocesses and fake
    renderers; a leaked subprocess keeps its DBOS pool and spool pollers
    running and holds database connections, which is exactly what breaks the
    next test when several suites share the host. Anything still tracked at
    teardown (a test that raised before its own finally ran) is stopped here.
    """
    yield
    from tests.production_creative.helpers import reap_leftover_procs

    reap_leftover_procs()


@pytest.fixture
def director_settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        media_dir=tmp_path / "media",
        allowed_origins="http://testserver,http://localhost",
        sse_heartbeat_s=0.15,
        inference_api_key=None,
    )
