"""Shared test setup: database URL, migrations, per-test table cleaning, app fixtures."""

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from studio.app import create_app
from studio.config import Settings

BACKEND_DIR = Path(__file__).resolve().parent.parent

TABLES = "capture_event, capture_chunk, transcription_job, capture"


@pytest.fixture(scope="session")
def database_url() -> str:
    # Use STUDIO_DATABASE_URL when set; otherwise fall back to the designated
    # development test database (studio_capture) from Settings. This lets the
    # bare `uv run pytest -q` work as well as an explicit override.
    return Settings().database_url


@pytest.fixture(scope="session", autouse=True)
def _apply_migrations(database_url: str) -> None:
    from alembic import command
    from alembic.config import Config

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    command.upgrade(config, "head")


@pytest.fixture(autouse=True)
async def _clean_tables(database_url: str):
    """Clean the capture tables before and after every test."""
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
        yield
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    finally:
        await engine.dispose()


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        media_dir=tmp_path / "media",
        allowed_origins="http://testserver,http://localhost",
        max_chunk_bytes=5 * 1024 * 1024,
        interrupted_after_s=30,
    )


@pytest.fixture
async def app(settings: Settings):
    application = create_app(settings)
    try:
        yield application
    finally:
        await application.state.finalize_runner.stop()
        await application.state.engine.dispose()


@pytest.fixture
async def client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client
