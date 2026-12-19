"""Fixtures for creative production tests (database studio_creative).

Overrides the root database_url fixture, applies migrations, clears core +
director_effect tables and gives each test a fresh DBOS test schema. Live
fixtures reuse the local models.json/LLMC_API_KEY fallback like production tests.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from studio.config import Settings
from studio.db import make_engine, make_session_factory
from studio.director.config import set_model_override
from studio.director.db import dispose_engines, ensure_director_tables
from studio.director.explore_steps import set_runtime_settings
from studio.production.creative.config import (
    clear_creative_overrides,
    set_creative_settings,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
MODELS_JSON = Path.home() / ".pi" / "agent" / "models.json"

CORE_TABLES = (
    "director_effect, publish_operation, approval, event, remark, revision, candidate, "
    "claim, source, job_outbox, transcript, artifact, card, message, "
    "task, run, guidance_proposal, guidance_version, setting, project, "
    "capture_event, capture_chunk, transcription_job, capture"
)


@pytest.fixture(scope="session")
def database_url(request):
    """One database per test session, so that parallel sessions never meet.

    The offline tests truncate every table and any worker takes any pending
    outbox row: a shared database lets one session wipe or steal the jobs of
    another. Live runs keep theirs (``studio_creative_live``) so that a ready
    revision can be reused; offline runs get a fresh one, dropped at the end.
    """
    import uuid

    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    base = make_url(
        os.environ.get(
            "STUDIO_CREATIVE_TEST_DB_URL",
            "postgresql+psycopg://studio:studio@127.0.0.1:55440/studio_creative",
        )
    )
    live = any(item.get_closest_marker("live") for item in request.session.items)
    name = f"{base.database}_live" if live else f"{base.database}_t{uuid.uuid4().hex[:8]}"
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{name}"'))
        yield base.set(database=name).render_as_string(hide_password=False)
        if not live:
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
    ensure_director_tables(database_url)


@pytest.fixture
def dbos_schema(database_url: str):
    import uuid

    schema = f"creative_dbos_{uuid.uuid4().hex[:8]}"
    yield schema
    from studio.director.db import get_sync_engine

    eng = get_sync_engine(database_url)
    with eng.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))


@pytest.fixture(autouse=True)
async def _clean_tables(request, database_url: str):
    live = request.node.get_closest_marker("live") is not None
    clear_creative_overrides()
    set_model_override(None)
    set_runtime_settings(None)
    set_creative_settings(None)
    dispose_engines()
    engine = create_async_engine(database_url)
    try:
        if not live:
            async with engine.begin() as conn:
                await conn.execute(text(f"TRUNCATE {CORE_TABLES} CASCADE"))
        yield
        clear_creative_overrides()
        set_model_override(None)
        set_creative_settings(None)
        dispose_engines()
        if not live:
            async with engine.begin() as conn:
                await conn.execute(text(f"TRUNCATE {CORE_TABLES} CASCADE"))
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def _reap_leftover_subprocesses():
    """No worker or fake renderer may outlive its test.

    A leaked subprocess keeps its DBOS pool and spool pollers running and
    holds database connections, which is exactly what breaks the next test
    when several suites share the host. Anything still tracked at teardown
    (a test that raised before its own finally ran) is stopped here.
    """
    yield
    from tests.production_creative.helpers import reap_leftover_procs

    reap_leftover_procs()


@pytest.fixture
def creative_settings(database_url: str, tmp_path: Path) -> Settings:
    settings = Settings(
        database_url=database_url,
        media_dir=tmp_path / "media",
        allowed_origins="http://testserver",
        inference_api_key=None,
    )
    set_creative_settings(settings)
    return settings


@pytest.fixture
async def db_session(database_url: str):
    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    try:
        async with factory() as session:  # type: AsyncSession
            yield session
    finally:
        await engine.dispose()


def _resolve_base_url() -> str | None:
    base_url = os.environ.get("STUDIO_INFERENCE_BASE_URL")
    if base_url:
        return base_url.rstrip("/")
    if MODELS_JSON.exists():
        try:
            data = json.loads(MODELS_JSON.read_text())
            provider = data.get("providers", {}).get("collective", {})
            url = provider.get("baseUrl")
            if url:
                return url.rstrip("/")
        except (ValueError, KeyError, AttributeError):
            pass
    return None


@pytest.fixture
def live_base_url() -> str:
    base_url = _resolve_base_url()
    if not base_url or not os.environ.get("LLMC_API_KEY"):
        pytest.skip("live endpoint/key not configured")
    return base_url


@pytest.fixture
def inference_client(live_base_url: str):
    from studio.voice.client import InferenceClient

    client = InferenceClient(
        live_base_url,
        api_key=os.environ["LLMC_API_KEY"],
        timeout_s=300.0,
        connect_timeout_s=15.0,
        max_retries=2,
    )
    yield client
