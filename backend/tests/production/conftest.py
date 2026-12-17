"""Production tests: the studio_produce database, core-table cleaning and an
output directory. Overrides the root ``database_url`` fixture so migrations
and cleaning target studio_produce (the database this task owns).

Also provides the ``live``-test fixtures: endpoint settings (skipped when
unconfigured) and an inference client, mirroring tests/voice/conftest.py.
"""

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
MODELS_JSON = Path.home() / ".pi" / "agent" / "models.json"

CORE_TABLES = (
    "publish_operation, approval, event, remark, revision, candidate, "
    "claim, source, job_outbox, transcript, artifact, card, message, "
    "task, run, guidance_proposal, guidance_version, setting, project, "
    "capture_event, capture_chunk, transcription_job, capture"
)


@pytest.fixture(scope="session")
def database_url() -> str:
    return os.environ.get(
        "STUDIO_PRODUCE_DATABASE_URL",
        "postgresql+psycopg://studio:studio@127.0.0.1:55440/studio_produce",
    )


@pytest.fixture(autouse=True)
async def _clean_core_tables(database_url: str):
    """Clean core tables before and after every test (the root conftest only
    cleans the capture tables)."""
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
def out_dir() -> Path:
    path = BACKEND_DIR / "out" / "production"
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
async def db_session(database_url: str):
    """A session on studio_produce (used by the store and live tests)."""
    from studio.db import make_engine, make_session_factory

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
    # Development fallback: read the local models.json (never committed).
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
    if not base_url:
        pytest.skip("no STUDIO_INFERENCE_BASE_URL (and no local models.json fallback)")
    if not os.environ.get("LLMC_API_KEY"):
        pytest.skip("LLMC_API_KEY not set; cannot call the live endpoint")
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
