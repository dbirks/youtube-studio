"""Publishing endpoint tests against the fake YouTube only.

Absolute rule: no code path, test or script here contacts a real Google or
YouTube address. Every YouTube call goes to ``tests/publish/fake_youtube.py``
on loopback, and the runner is constructed without ``allow_live``, so the
publisher client refuses anything else. Without a configured channel the page
still works for drafting and the approval is refused with a plain sentence.

Database: ``studio_publish_api`` on 127.0.0.1:55440, created and migrated by
this module's session fixture; every test truncates its own tables.

The SIGKILL test runs a real server subprocess (see ``_serve_main``), kills
it mid-upload against the fake, and checks the restart continues the same
upload and never makes a second video.
"""

from __future__ import annotations

import asyncio
import os
import random
import signal
import socket
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_DIR / "tests" / "publish"))

from fake_youtube import FakeYouTube  # noqa: E402

from studio.app import create_app  # noqa: E402
from studio.config import Settings  # noqa: E402
from studio.core.media import store_bytes  # noqa: E402
from studio.core.models import (  # noqa: E402
    Artifact,
    Candidate,
    Claim,
    Project,
    Revision,
    Setting,
    Source,
)
from studio.core.publish_runner import PublishRunner  # noqa: E402
from studio.db import make_engine, make_session_factory  # noqa: E402

#: One database per test session: created, migrated and dropped again.
PG_NAME = f"studio_publish_api_t{uuid.uuid4().hex[:8]}"
PG_DSN = f"postgresql://studio:studio@127.0.0.1:55440/{PG_NAME}"
ASYNC_DSN = f"postgresql+psycopg://studio:studio@127.0.0.1:55440/{PG_NAME}"
ADMIN_DSN = "postgresql://studio:studio@127.0.0.1:55440/postgres"

#: The fake's token shape is ``fake-<channel>-<scopes>``; chan1 matches the
#: seeded channel config, so the operation's channel check passes.
TOKEN = "fake-chan1-youtube,youtube.upload,youtube.force-ssl,fake-token-marker-9f3a"

WEBVTT = (
    b"WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nHello world\n\n"
    b"00:00:02.000 --> 00:00:04.000\nSecond cue\n"
)

_CLEAN_TABLES = (
    "publish_operation, publish_claim, approval, publish_draft, "
    "revision, candidate, claim, source, artifact, setting, project, "
    "task, run, message, card, transcript, job_outbox, event, "
    "capture_event, capture_chunk, transcription_job, capture"
)


# --- database: create and migrate -------------------------


@pytest.fixture(scope="session", autouse=True)
def _publish_api_database() -> Any:  # noqa: D103
    import psycopg
    from alembic import command
    from alembic.config import Config

    try:
        with psycopg.connect(ADMIN_DSN, autocommit=True, connect_timeout=5) as conn:
            conn.execute(f'CREATE DATABASE "{PG_NAME}"')
    except Exception as exc:  # noqa: BLE001 - report any connect failure as a skip
        pytest.skip(f"Postgres unavailable for publish API tests: {exc}")
    old = os.environ.get("STUDIO_DATABASE_URL")
    os.environ["STUDIO_DATABASE_URL"] = ASYNC_DSN
    try:
        config = Config(str(BACKEND_DIR / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
        command.upgrade(config, "head")
    finally:
        if old is None:
            os.environ.pop("STUDIO_DATABASE_URL", None)
        else:
            os.environ["STUDIO_DATABASE_URL"] = old
    yield
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{PG_NAME}" WITH (FORCE)')


@pytest.fixture(autouse=True)
async def _clean_publish_api() -> Any:  # noqa: D103
    engine = create_async_engine(ASYNC_DSN)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {_CLEAN_TABLES} CASCADE"))
        yield
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {_CLEAN_TABLES} CASCADE"))
    finally:
        await engine.dispose()


def _sql(query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    import psycopg

    with psycopg.connect(PG_DSN) as conn:
        cur = conn.execute(query, params)
        rows = cur.fetchall() if cur.description else []
        conn.commit()
        return rows


# --- fixtures -----------------------------------------------------------------


@pytest.fixture()
def pub_settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=ASYNC_DSN,
        media_dir=tmp_path / "media",
        allowed_origins="http://testserver,http://localhost",
        roles="api",
        sse_heartbeat_s=0.15,
        inference_api_key=None,
    )


@pytest.fixture()
async def env(pub_settings: Settings):
    """App + client + runner + fake YouTube.

    The runner's poll interval is long: tests drive ``drain_once`` manually
    so every upload step is deterministic.
    """
    fake = FakeYouTube().start()
    _seed_playlist(fake.base_url)
    # The page and approve() read the upload address from settings; the
    # tests point it at the loopback fake, never at a real YouTube.
    pub_settings.youtube_base_url = fake.base_url
    app = create_app(pub_settings)

    def clock_sleep(seconds: float) -> None:
        # Advance the fake's virtual clock so processing timelines and
        # backoff behave deterministically without real waits.
        httpx.post(
            f"{fake.base_url}/__test/clock/advance",
            json={"seconds": max(seconds, 1.0)},
            timeout=10,
        )

    runner = PublishRunner(
        app.state.engine,
        app.state.session_factory,
        pub_settings,
        youtube_base_url=fake.base_url,
        sleep=clock_sleep,
        lease_ttl_s=10.0,
        poll_interval_s=30.0,
        event_interval_s=0.05,
    )
    app.state.publish_runner = runner
    await runner.start()
    result = SimpleNamespace(app=app, runner=runner, fake=fake, settings=pub_settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        result.client = client
        yield result
    await runner.stop()
    fake.stop()
    await app.state.finalize_runner.stop()
    await app.state.engine.dispose()


# --- seeding ------------------------------------------------------------------


async def _seed(
    session_factory,
    media_dir: Path,
    *,
    render_bytes: bytes | None = None,
    captions_bytes: bytes | None = WEBVTT,
    channel: bool = True,
    with_sources: bool = True,
    title: str = "Growing shelf · rev 3",
) -> SimpleNamespace:
    """A ready revision with real media files, plus a channel setting."""
    render_bytes = render_bytes if render_bytes is not None else b"fake-mp4-bytes!" * 1024
    async with session_factory() as session:
        async with session.begin():
            project = Project(
                id=uuid.uuid4(),
                slug=f"publish-test-{uuid.uuid4().hex[:10]}",
                title="Publish test",
            )
            session.add(project)
            await session.flush()
            candidate = Candidate(
                id=uuid.uuid4(), project_id=project.id, title="candidate", idea=""
            )
            session.add(candidate)
            render_blob = store_bytes(media_dir, render_bytes)
            render_art = Artifact(
                id=uuid.uuid4(),
                project_id=project.id,
                kind="video",
                title="render",
                mime_type="video/mp4",
                path=render_blob.rel_path,
                size_bytes=render_blob.size_bytes,
                sha256=render_blob.sha256,
            )
            session.add(render_art)
            await session.flush()
            rev = Revision(
                id=uuid.uuid4(),
                candidate_id=candidate.id,
                project_id=project.id,
                number=1,
                state="ready",
                title=title,
                mental_object={
                    "summary": "A growing shelf keeps every token's key and value.",
                    "mechanism": "Each token adds one row to every layer's cache.",
                },
                voice={"model": "kokoro-82m", "voice": "af_heart"},
                checks=[
                    {
                        "code": "cues",
                        "label": "Captions verified",
                        "status": "pass",
                        "detail": "ok",
                    }
                ],
                render_sha256=render_blob.sha256,
                video_artifact_id=render_art.id,
                ready_at=datetime.now(UTC),
                detail="Render finished.",
            )
            session.add(rev)
            captions_art = None
            if captions_bytes:
                blob = store_bytes(media_dir, captions_bytes)
                captions_art = Artifact(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    kind="captions",
                    title="captions",
                    mime_type="text/vtt",
                    path=blob.rel_path,
                    size_bytes=blob.size_bytes,
                    sha256=blob.sha256,
                )
                session.add(captions_art)
                await session.flush()
                rev.vtt_artifact_id = captions_art.id
            if with_sources:
                src = Source(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    title="vLLM docs",
                    url="https://docs.vllm.test/kv-cache",
                )
                session.add(src)
                await session.flush()
                claim = Claim(
                    id=uuid.uuid4(),
                    project_id=project.id,
                    source_id=src.id,
                    text="The KV cache grows with every token.",
                    status="sourced",
                    quote_verified=True,
                )
                session.add(claim)
                await session.flush()
                rev.claim_ids = [str(claim.id)]
            if channel:
                session.add(
                    Setting(
                        section="channel",
                        data={
                            "channel_id": "chan1",
                            "channel_title": "Growing shelf",
                            "description_footer": "— Growing shelf, explained simply —",
                            "default_playlists": ["pl1"],
                        },
                        secrets={"youtube_oauth_token": TOKEN},
                    )
                )
    return SimpleNamespace(
        revision_id=rev.id,
        project_id=project.id,
        render_sha=render_blob.sha256,
    )


async def _seed_revision(env, **kwargs) -> SimpleNamespace:
    return await _seed(env.app.state.session_factory, env.settings.media_dir, **kwargs)


# --- small helpers -------------------------------------------------------------


async def _page(env, revision_id) -> dict[str, Any]:
    response = await env.client.get(f"/api/revisions/{revision_id}/publish")
    assert response.status_code == 200, response.text
    return response.json()


def _seed_playlist(base_url: str) -> None:
    """The seeded fields target playlist pl1; the fake rejects unknown ones."""
    httpx.post(
        f"{base_url}/__test/seed", json={"playlists": ["pl1"]}, timeout=10
    ).raise_for_status()


def _fake_state(target) -> dict[str, Any]:
    base = target.fake.base_url if hasattr(target, "fake") else target.base_url
    response = httpx.get(f"{base}/__test/state", timeout=10)
    response.raise_for_status()
    return response.json()


def _set_faults(env, **faults) -> None:
    _set_faults_url(env.fake.base_url, faults)


def _set_faults_url(base_url: str, faults: dict[str, Any]) -> None:
    httpx.post(f"{base_url}/__test/faults", json={"set": faults}, timeout=10).raise_for_status()


def _clear_faults(env, *names: str) -> None:
    httpx.post(
        f"{env.fake.base_url}/__test/faults", json={"clear": list(names)}, timeout=10
    ).raise_for_status()


async def _approve(env, revision_id, digest: str) -> httpx.Response:
    return await env.client.post(
        f"/api/revisions/{revision_id}/approve", json={"intent_digest": digest}
    )


# --- 1. GET the page: fields start from the revision --------------------------


async def test_page_starts_from_the_revision_privately(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    fields = page["fields"]
    assert fields["title"] == "Growing shelf · rev 3"
    # Description from the mental object, with the sources of its claims.
    assert "growing shelf" in fields["description"].lower()
    assert "docs.vllm.test" in fields["description"]
    assert fields["language"] == "en"
    assert fields["privacy"] == "private"
    assert fields["contains_synthetic_media"] is True
    assert fields["channel_id"] == "chan1"
    assert fields["playlist_ids"] == ["pl1"]
    assert fields["publish_at"] is None
    # Final description: with the channel footer, exactly what is sent.
    assert page["final_description"].endswith("— Growing shelf, explained simply —")
    assert page["problems"] == []
    assert page["channel"] == {
        "id": "chan1",
        "title": "Growing shelf",
        "connected": True,
        "test_mode": True,
    }
    assert page["approval"] is None
    assert page["operation"] is None
    assert page["earlier_uploads"] == []
    assert page["revision"]["video_url"].startswith("/api/media/")
    assert page["revision"]["poster_url"] is None
    assert page["revision"]["srt_url"] is None
    assert page["revision"]["render_sha256"] == seed.render_sha
    assert page["revision"]["state"] == "ready"
    assert page["checks"][0]["code"] == "cues"
    assert len(page["intent_digest"]) == 64


async def test_page_not_ready_is_refused_in_plain_words(env):
    seed = await _seed_revision(env)
    async with env.app.state.session_factory() as session:
        async with session.begin():
            rev = await session.get(Revision, seed.revision_id)
            rev.state = "rendering"
    response = await env.client.get(f"/api/revisions/{seed.revision_id}/publish")
    assert response.status_code == 400
    assert "cannot be opened for publishing" in response.json()["error"]["message"]


# --- 2. PUT: validate, save the draft, clear the approval ---------------------


async def test_put_saves_the_draft_and_a_changed_field_clears_approval(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    response = await _approve(env, seed.revision_id, page["intent_digest"])
    assert response.status_code == 200
    page = response.json()
    assert page["approval"]["current"] is True
    assert page["operation"]["state"] == "requested"

    # Same fields again: the approval stays.
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"title": "Growing shelf · rev 3"}},
    )
    assert response.status_code == 200
    assert response.json()["approval"] is not None

    # A changed field clears the approval and says so.
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"title": "A new title"}},
    )
    page = response.json()
    assert page["approval"] is None
    assert page["approval_cleared"] is True
    assert page["fields"]["title"] == "A new title"
    assert page["intent_digest"] != ""
    rows = _sql("SELECT state FROM approval WHERE revision_id = %s", (str(seed.revision_id),))
    assert rows == [("invalidated",)]
    # The draft survives: a fresh GET starts from what the owner typed.
    page2 = await _page(env, seed.revision_id)
    assert page2["fields"]["title"] == "A new title"
    assert page2["intent_digest"] == page["intent_digest"]


async def test_put_problems_are_plain_words_and_block_approval(env):
    seed = await _seed_revision(env)
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={
            "fields": {
                "title": "x" * 101,
                "category_id": "zzz!",
                "language": "??",
                "privacy": "secret",
            }
        },
    )
    page = response.json()
    texts = {problem["field"]: problem["text"] for problem in page["problems"]}
    assert "101" in texts["title"] and "100" in texts["title"]
    assert "category" in texts["category_id"].lower()
    assert "language" in texts["language"]
    assert "privacy" in texts["privacy"]
    # An expired schedule is a problem too, in plain words.
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"privacy": "private", "publish_at": past}},
    )
    page = response.json()
    texts = {problem["field"]: problem["text"] for problem in page["problems"]}
    assert "past" in texts["publish_at"]
    # Approval is refused while problems exist; nothing is queued.
    response = await _approve(env, seed.revision_id, page["intent_digest"])
    assert response.status_code == 422
    assert "problems" in response.text
    rows = _sql(
        "SELECT count(*) FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == 0


# --- 3. approve: exact hashes, fields, channel; one upload ---------------------


async def test_approve_stores_hashes_fields_channel_and_uploads_once(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    response = await _approve(env, seed.revision_id, page["intent_digest"])
    assert response.status_code == 200
    page = response.json()
    assert page["approval"]["current"] is True
    assert page["operation"]["state"] == "requested"
    # The approval row stores the exact file hash and the channel.
    rows = _sql(
        "SELECT render_sha256, intent->>'channel_id', intent->>'privacy',"
        " intent->>'title', intent->>'contains_synthetic_media'"
        " FROM approval WHERE revision_id = %s AND state = 'active'",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == seed.render_sha
    assert rows[0][1] == "chan1"
    assert rows[0][2] == "private"
    assert rows[0][3] == "Growing shelf · rev 3"
    assert rows[0][4] == "true"  # JSONB ->> returns text
    op_rows = _sql(
        "SELECT state, intent_digest FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert len(op_rows) == 1
    assert op_rows[0][0] == "requested"
    # The queued upload runs exactly once, to the fake only.
    ran = await env.runner.drain_once()
    assert ran == 1
    assert _fake_state(env)["video_count"] == 1
    page = await _page(env, seed.revision_id)
    assert page["operation"]["state"] == "complete"
    assert page["operation"]["youtube_url"].startswith("https://www.youtube.com/watch?v=")
    assert page["operation"]["progress"] is None
    assert page["operation"]["can_resume"] is False
    # Progress and state reach the page through publish.updated events.
    rows = _sql(
        "SELECT count(*) FROM event WHERE name = 'publish.updated' AND entity_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] >= 1


async def test_approve_wrong_digest_is_409_intent_changed(env):
    seed = await _seed_revision(env)
    response = await _approve(env, seed.revision_id, "0" * 64)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "intent_changed"
    # After a field change the old digest is not current either.
    page = await _page(env, seed.revision_id)
    old_digest = page["intent_digest"]
    await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish", json={"fields": {"title": "other"}}
    )
    response = await _approve(env, seed.revision_id, old_digest)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "intent_changed"


async def test_two_simultaneous_approvals_make_one_upload(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    digest = page["intent_digest"]
    results = await asyncio.gather(
        _approve(env, seed.revision_id, digest), _approve(env, seed.revision_id, digest)
    )
    assert [result.status_code for result in results] == [200, 200]
    await env.runner.drain_once()
    # Two quick clicks or two tabs give one upload.
    assert _fake_state(env)["video_count"] == 1
    rows = _sql(
        "SELECT count(*) FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == 1
    rows = _sql(
        "SELECT count(*) FROM approval WHERE revision_id = %s AND state = 'active'",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == 1


# --- 4. durable runner: files changed after approval ---------------------------


async def test_changed_file_after_approval_stops_before_uploading(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    response = await _approve(env, seed.revision_id, page["intent_digest"])
    assert response.status_code == 200
    # Swap the render bytes after the approval.
    from studio.core.media import resolve_artifact_path

    render_path = resolve_artifact_path(
        env.settings.media_dir,
        _sql(
            "SELECT a.path FROM artifact a JOIN revision r ON r.video_artifact_id = a.id"
            " WHERE r.id = %s",
            (str(seed.revision_id),),
        )[0][0],
    )
    render_path.write_bytes(b"different bytes entirely")
    await env.runner.drain_once()
    page = await _page(env, seed.revision_id)
    operation = page["operation"]
    assert operation["state"] == "failed"
    assert "changed after approval" in operation["error"]
    # Nothing reached YouTube: the file is re-hashed before any upload.
    assert _fake_state(env)["video_count"] == 0


async def test_changed_field_after_approval_refuses_the_queued_upload(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    response = await _approve(env, seed.revision_id, page["intent_digest"])
    assert response.status_code == 200
    # Change a field before the upload starts: approval cleared, queue refused.
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"title": "A new title"}},
    )
    page = response.json()
    assert page["approval"] is None
    rows = _sql(
        "SELECT state, error FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == "failed"
    assert "fields changed after approval" in rows[0][1]
    await env.runner.drain_once()
    assert _fake_state(env)["video_count"] == 0
    # Approving the new fields uploads once.
    page = await _page(env, seed.revision_id)
    response = await _approve(env, seed.revision_id, page["intent_digest"])
    assert response.status_code == 200
    await env.runner.drain_once()
    assert _fake_state(env)["video_count"] == 1


# --- 5. expired schedule -------------------------------------------------------


async def test_expired_schedule_is_a_problem_and_blocks_approval(env):
    seed = await _seed_revision(env)
    past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"publish_at": past}},
    )
    page = response.json()
    texts = [problem["text"] for problem in page["problems"] if problem["field"] == "publish_at"]
    assert texts and "past" in texts[0]
    response = await _approve(env, seed.revision_id, page["intent_digest"])
    assert response.status_code == 422
    rows = _sql(
        "SELECT count(*) FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == 0


async def test_future_schedule_uploads_as_scheduled(env):
    seed = await _seed_revision(env)
    future = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"publish_at": future}},
    )
    assert response.json()["problems"] == []
    response = await _approve(env, seed.revision_id, response.json()["intent_digest"])
    assert response.status_code == 200
    await env.runner.drain_once()
    assert _fake_state(env)["video_count"] == 1


# --- 6. without a channel: drafting works, approval is refused plainly ---------


async def test_without_channel_drafting_works_and_approval_is_refused(env):
    seed = await _seed_revision(env, channel=False)
    page = await _page(env, seed.revision_id)
    assert page["channel"] is None
    assert page["fields"]["channel_id"] == ""
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"title": "Still drafting"}},
    )
    assert response.status_code == 200
    assert response.json()["fields"]["title"] == "Still drafting"
    response = await _approve(env, seed.revision_id, response.json()["intent_digest"])
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "channel_not_configured"
    assert "channel" in error["message"].lower()
    rows = _sql(
        "SELECT count(*) FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == 0


# --- 7. resume only when can_resume --------------------------------------------


async def test_resume_only_when_can_resume(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    # No operation yet: nothing to resume.
    response = await env.client.post(f"/api/revisions/{seed.revision_id}/publish/resume")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "cannot_resume"

    # Fail the upload before any byte is sent (scope check refuses the token).
    response = await _approve(env, seed.revision_id, page["intent_digest"])
    assert response.status_code == 200
    _set_faults(env, scope_denied={})
    await env.runner.drain_once()
    page = await _page(env, seed.revision_id)
    operation = page["operation"]
    assert operation["state"] == "failed"
    assert operation["can_resume"] is True
    assert _fake_state(env)["video_count"] == 0

    # Resume continues the same approval; no second video ever appears.
    _clear_faults(env, "scope_denied")
    response = await env.client.post(f"/api/revisions/{seed.revision_id}/publish/resume")
    assert response.status_code == 200
    await env.runner.drain_once()
    page = await _page(env, seed.revision_id)
    assert page["operation"]["state"] == "complete"
    assert _fake_state(env)["video_count"] == 1
    # Now complete: resume is refused.
    response = await env.client.post(f"/api/revisions/{seed.revision_id}/publish/resume")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "cannot_resume"


async def test_resume_refused_when_approval_was_cleared(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    await _approve(env, seed.revision_id, page["intent_digest"])
    await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish", json={"fields": {"title": "new"}}
    )
    response = await env.client.post(f"/api/revisions/{seed.revision_id}/publish/resume")
    assert response.status_code == 409
    assert "approval" in response.json()["error"]["message"].lower()


# --- 8. GET /api/publishing: real operations only ------------------------------


async def test_publishing_lists_real_operations_only(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    await _approve(env, seed.revision_id, page["intent_digest"])
    await env.runner.drain_once()
    # A store-shaped row without an intent is not a real operation.
    _sql(
        "INSERT INTO publish_operation (id, revision_id, project_id, state, intent)"
        " VALUES (gen_random_uuid(), %s, %s, 'requested', '{}'::jsonb)",
        (str(seed.revision_id), str(seed.project_id)),
    )
    response = await env.client.get("/api/publishing")
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["revision_id"] == str(seed.revision_id)
    assert item["project_id"] == str(seed.project_id)
    assert item["title"] == "Growing shelf · rev 3"
    assert item["state"] == "complete"
    assert item["youtube_url"].startswith("https://www.youtube.com/watch?v=")
    assert item["at"] is not None


# --- 9. SIGKILL mid-upload: the restart continues, never a second video --------

_SERVE_CODE = """
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(os.getcwd()) / "tests" / "core"))
from test_publish_api import _serve_main
asyncio.run(_serve_main())
"""


def _serve_main() -> None:
    """Run a real server with the publish runner wired, for the SIGKILL test.

    Reads STUDIO_PUBLISH_TEST_DSN / _MEDIA / _YOUTUBE / _PORT / _LEASE_TTL
    from the environment. The client gets no allow_live: loopback only.
    """
    import uvicorn

    from studio.app import create_app
    from studio.config import Settings
    from studio.core.publish_runner import PublishRunner

    async def run() -> None:
        settings = Settings(
            database_url=os.environ["STUDIO_PUBLISH_TEST_DSN"],
            media_dir=Path(os.environ["STUDIO_PUBLISH_TEST_MEDIA"]),
            roles="api",
            allowed_origins="http://testserver",
            youtube_base_url=os.environ["STUDIO_PUBLISH_TEST_YOUTUBE"],
        )
        app = create_app(settings)
        base_url = os.environ["STUDIO_PUBLISH_TEST_YOUTUBE"]

        def clock_sleep(seconds: float) -> None:
            httpx.post(
                f"{base_url}/__test/clock/advance",
                json={"seconds": max(seconds, 1.0)},
                timeout=10,
            )

        runner = PublishRunner(
            app.state.engine,
            app.state.session_factory,
            settings,
            youtube_base_url=base_url,
            sleep=clock_sleep,
            lease_ttl_s=float(os.environ.get("STUDIO_PUBLISH_TEST_LEASE_TTL", "5")),
            poll_interval_s=0.2,
        )
        app.state.publish_runner = runner
        await runner.start()
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=int(os.environ["STUDIO_PUBLISH_TEST_PORT"]),
            log_level="warning",
        )
        await uvicorn.Server(config).serve()

    asyncio.run(run())


def _free_port() -> int:
    for _ in range(50):
        port = random.randint(9000, 9999)
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("no free port in 9000-9999")


def _start_server(media_dir: Path, base_url: str, port: int) -> subprocess.Popen[bytes]:
    environ = {
        **os.environ,
        "STUDIO_PUBLISH_TEST_DSN": ASYNC_DSN,
        "STUDIO_PUBLISH_TEST_MEDIA": str(media_dir),
        "STUDIO_PUBLISH_TEST_YOUTUBE": base_url,
        "STUDIO_PUBLISH_TEST_PORT": str(port),
        "STUDIO_PUBLISH_TEST_LEASE_TTL": "3",
    }
    return subprocess.Popen(
        [sys.executable, "-c", _SERVE_CODE],
        cwd=str(BACKEND_DIR),
        env=environ,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


async def _wait_health(port: int) -> None:
    deadline = time.monotonic() + 30
    async with httpx.AsyncClient(timeout=2) as client:
        while time.monotonic() < deadline:
            try:
                response = await client.get(f"http://127.0.0.1:{port}/healthz")
                if response.status_code == 200:
                    return
            except Exception:  # noqa: BLE001 - the server is still booting
                pass
            await asyncio.sleep(0.2)
    pytest.fail("server never became healthy")


async def test_sigkill_mid_upload_continues_without_a_second_video(tmp_path):
    fake = FakeYouTube().start()
    _seed_playlist(fake.base_url)
    media_dir = tmp_path / "media"
    procs: list[subprocess.Popen[bytes]] = []
    try:
        engine = make_engine(ASYNC_DSN)
        session_factory = make_session_factory(engine)
        try:
            # 3 MB render: 12 chunks of 256 KB, throttled 0.5 s per chunk so
            # the kill lands deterministically mid-upload.
            seed = await _seed(session_factory, media_dir, render_bytes=b"fake-mp4-bytes!" * 131072)
        finally:
            await engine.dispose()
        _set_faults_url(fake.base_url, {"throttle_chunks": {"seconds": 0.5}})

        port = _free_port()
        proc = _start_server(media_dir, fake.base_url, port)
        procs.append(proc)
        await _wait_health(port)
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30) as client:
            page = (await client.get(f"/api/revisions/{seed.revision_id}/publish")).json()
            response = await client.post(
                f"/api/revisions/{seed.revision_id}/approve",
                json={"intent_digest": page["intent_digest"]},
            )
            assert response.status_code == 200
            # Wait until the upload is really mid-flight, then SIGKILL.
            deadline = time.monotonic() + 60
            mid = None
            while time.monotonic() < deadline:
                rows = _sql(
                    "SELECT state_doc->>'state', state_doc->>'received_bytes',"
                    " state_doc->>'total_bytes' FROM publish_operation"
                    " WHERE revision_id = %s",
                    (str(seed.revision_id),),
                )
                if rows:
                    state, received, total = rows[0]
                    if (
                        state == "uploading"
                        and received
                        and 0 < int(received) < int(total) * 3 // 4
                    ):
                        mid = (received, total)
                        break
                await asyncio.sleep(0.03)
            assert mid is not None, "upload never reached a mid-upload state"
            proc.send_signal(signal.SIGKILL)
            proc.wait(timeout=10)
            # The fake confirms a partial upload: bytes sent, no video yet.
            sessions = _fake_state(fake)["sessions"]
            assert sessions, "no upload session was opened"
            assert int(sessions[0]["received"]) < int(sessions[0]["total"])
            assert _fake_state(fake)["video_count"] == 0

        # Restart: the lease expires, the new runner continues the same
        # session and never makes a second video.
        port2 = _free_port()
        proc2 = _start_server(media_dir, fake.base_url, port2)
        procs.append(proc2)
        await _wait_health(port2)
        async with AsyncClient(base_url=f"http://127.0.0.1:{port2}", timeout=30) as client:
            deadline = time.monotonic() + 120
            page = None
            while time.monotonic() < deadline:
                page = (await client.get(f"/api/revisions/{seed.revision_id}/publish")).json()
                if (page["operation"] or {}).get("state") == "complete":
                    break
                await asyncio.sleep(0.5)
            assert page is not None
            operation = page["operation"]
            assert operation["state"] == "complete", operation
            assert operation["youtube_url"].startswith("https://www.youtube.com/watch?v=")
        state = _fake_state(fake)
        assert state["video_count"] == 1
        # Exactly one resumable session was ever created: the restart reused
        # it instead of opening a second upload.
        requests = (
            await asyncio.to_thread(httpx.get, f"{fake.base_url}/__test/requests", timeout=10)
        ).json()["requests"]
        session_starts = [
            r
            for r in requests
            if r["method"] == "POST"
            and r["path"].endswith("/videos")
            and r["query"].get("uploadType") == "resumable"
        ]
        assert len(session_starts) == 1
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
        fake.stop()


# --- 10. approve again after a start that sent nothing -------------------------


async def test_approve_again_after_a_start_that_sent_nothing_uploads_once(env):
    # A start that failed before anything was sent (no token at start time)
    # leaves a failed row with no state document at all.
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    digest = page["intent_digest"]
    assert (await _approve(env, seed.revision_id, digest)).status_code == 200
    _sql("UPDATE setting SET secrets = secrets - 'youtube_oauth_token' WHERE section = 'channel'")
    await env.runner.drain_once()
    assert _fake_state(env)["video_count"] == 0
    rows = _sql(
        "SELECT state, state_doc->'state' FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows == [("failed", None)]
    # Every message said "approve again": a new approval of the same fields
    # must queue the upload again, not leave the old failed row in place.
    _sql(
        "UPDATE setting SET secrets = secrets ||"
        " jsonb_build_object('youtube_oauth_token', CAST(%s AS text))"
        " WHERE section = 'channel'",
        (TOKEN,),
    )
    response = await _approve(env, seed.revision_id, digest)
    assert response.status_code == 200
    rows = _sql(
        "SELECT state FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows == [("requested",)]
    await env.runner.drain_once()
    assert _fake_state(env)["video_count"] == 1


async def test_title_change_back_and_approve_uploads_exactly_once(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    original = page["intent_digest"]
    assert (await _approve(env, seed.revision_id, original)).status_code == 200
    # Change the title: the approval clears and the queued upload is refused.
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"title": "A new title"}},
    )
    assert response.json()["approval"] is None
    # Change it back: the fields (and the digest) are the approved ones again.
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"title": "Growing shelf · rev 3"}},
    )
    assert response.json()["intent_digest"] == original
    response = await _approve(env, seed.revision_id, original)
    assert response.status_code == 200
    await env.runner.drain_once()
    assert _fake_state(env)["video_count"] == 1


async def test_approve_again_after_something_was_sent_points_to_resume(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    digest = page["intent_digest"]
    assert (await _approve(env, seed.revision_id, digest)).status_code == 200
    # The shape a mid-upload failure leaves: bytes were sent, nothing finished.
    _sql(
        "UPDATE publish_operation SET state = 'failed', error = 'connection lost',"
        " state_doc = CAST(%s AS jsonb) WHERE revision_id = %s",
        (
            '{"state": "failed", "pending_step": "upload",'
            ' "received_bytes": 4096, "all_bytes_sent": false}',
            str(seed.revision_id),
        ),
    )
    response = await _approve(env, seed.revision_id, digest)
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "already_started"
    assert "resume" in error["message"].lower()
    # Nothing was queued a second time and the old approval stands.
    rows = _sql(
        "SELECT count(*) FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == 1
    rows = _sql(
        "SELECT count(*) FROM approval WHERE revision_id = %s AND state = 'active'",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == 1


# --- 11. claim and a field change exclude each other ---------------------------


async def test_put_cannot_sneak_between_claim_and_run(env, monkeypatch):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    digest = page["intent_digest"]
    assert (await _approve(env, seed.revision_id, digest)).status_code == 200
    # Pause the runner right after it claimed the row, before the run.
    gate = asyncio.Event()
    reached = asyncio.Event()
    original_token = env.runner._channel_token

    async def paused_token():
        reached.set()
        await gate.wait()
        return await original_token()

    monkeypatch.setattr(env.runner, "_channel_token", paused_token)
    task = asyncio.create_task(env.runner.drain_once())
    await asyncio.wait_for(reached.wait(), 10)
    # The row is claimed now (not_before is in the future). A PUT in this
    # window clears the approval; the runner must not upload the old fields.
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"title": "A new title"}},
    )
    page = response.json()
    assert page["approval"] is None
    operation = page["operation"]
    # The upload has not started: the page must not claim it has.
    assert operation["state"] == "requested"
    assert not operation.get("warning")
    gate.set()
    ran = await asyncio.wait_for(task, 30)
    assert ran == 1
    rows = _sql(
        "SELECT state, error FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == "failed"
    assert "before this upload started" in rows[0][1]
    assert _fake_state(env)["video_count"] == 0
    # The new fields upload once after a fresh approval.
    page = await _page(env, seed.revision_id)
    response = await _approve(env, seed.revision_id, page["intent_digest"])
    assert response.status_code == 200
    await env.runner.drain_once()
    assert _fake_state(env)["video_count"] == 1


async def test_put_during_a_running_upload_says_it_already_started(env):
    seed = await _seed_revision(env, render_bytes=b"fake-mp4-bytes!" * 51200)
    page = await _page(env, seed.revision_id)
    await _approve(env, seed.revision_id, page["intent_digest"])
    _set_faults(env, throttle_chunks={"seconds": 1.0})
    task = asyncio.create_task(env.runner.drain_once())
    # Wait until the upload is really running.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        rows = _sql(
            "SELECT state_doc->>'state' FROM publish_operation WHERE revision_id = %s",
            (str(seed.revision_id),),
        )
        if rows and rows[0][0] == "uploading":
            break
        await asyncio.sleep(0.05)
    else:
        pytest.fail("upload never reached 'uploading'")
    response = await env.client.put(
        f"/api/revisions/{seed.revision_id}/publish",
        json={"fields": {"title": "A new title"}},
    )
    page = response.json()
    assert page["approval"] is None
    operation = page["operation"]
    assert operation["state"] not in ("complete", "failed", "needs_attention")
    warning = operation.get("warning") or ""
    assert "already started" in warning.lower()
    assert "approve again" in warning.lower() or "YouTube" in warning
    ran = await asyncio.wait_for(task, 180)
    assert ran == 1
    state = _fake_state(env)
    assert state["video_count"] == 1
    titles = {video["snippet"]["title"] for video in state["videos"].values()}
    # The upload carried the earlier text, not the new one.
    assert titles == {"Growing shelf · rev 3"}


# --- 12. mid-run failures retry with growing pauses, then stop ------------------


class _CrashingOperation:
    """Stands in for a run that dies mid-upload.

    A real crash (see the SIGKILL test) leaves exactly this shape: a state
    document that is not final and no lease. The fake's faults are answered
    inside the operation itself, so the test writes the document directly.
    """

    calls = 0

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def run(self):
        _CrashingOperation.calls += 1
        _sql(
            "UPDATE publish_operation SET state_doc = CAST(%s AS jsonb) WHERE revision_id = %s",
            (
                '{"state": "uploading", "pending_step": "upload"}',
                str(self.kwargs["intent"].revision_id),
            ),
        )
        raise RuntimeError("the upload died mid-flight")

    def resume(self):
        return self.run()


async def _rewind_retry(env, revision_id) -> None:
    _sql(
        "UPDATE publish_operation SET not_before = now() - interval '1 second'"
        " WHERE revision_id = %s",
        (str(revision_id),),
    )


async def test_mid_run_failure_retries_with_growing_pauses_then_stops(env, monkeypatch):
    from studio.core import publish_runner as runner_module

    _CrashingOperation.calls = 0
    monkeypatch.setattr(runner_module, "PublishOperation", _CrashingOperation)
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    await _approve(env, seed.revision_id, page["intent_digest"])

    await env.runner.drain_once()  # the first run dies mid-upload
    rows = _sql(
        "SELECT attempts, extract(epoch FROM not_before - now()), state"
        " FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == 1
    assert 4 <= rows[0][1] <= 6  # the first pause is about 5 s
    assert rows[0][2] != "failed"
    # The page says "trying again at ...", not "failed".
    page = await _page(env, seed.revision_id)
    operation = page["operation"]
    assert operation["state"] != "failed"
    assert operation["will_retry"] is True
    assert operation["retry_at"] is not None
    # Until the pause passes, the runner leaves the row alone.
    assert await env.runner.drain_once() == 0
    assert _CrashingOperation.calls == 1

    # After the pause it tries again, with a longer one next time.
    await _rewind_retry(env, seed.revision_id)
    await env.runner.drain_once()
    assert _CrashingOperation.calls == 2
    rows = _sql(
        "SELECT attempts, extract(epoch FROM not_before - now())"
        " FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == 2
    assert 29 <= rows[0][1] <= 31  # the second pause is about 30 s

    # Six retries in all (5 s, 30 s, 2 min, 10 min, 10 min, 10 min), then it
    # stops with needs_attention and a plain text. It never re-claims at once.
    for _ in range(5):
        await _rewind_retry(env, seed.revision_id)
        await env.runner.drain_once()
    rows = _sql(
        "SELECT state, state_doc->>'state', error, attempts"
        " FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == "unknown"
    assert rows[0][1] == "needs_attention"
    assert rows[0][3] == 6
    assert _CrashingOperation.calls == 7
    assert rows[0][2]  # a plain error text is stored
    page = await _page(env, seed.revision_id)
    operation = page["operation"]
    assert operation["state"] == "needs_attention"
    assert operation["error"]
    assert operation["can_resume"] is True
    assert operation["will_retry"] is False
    # And the row is final: the runner does not pick it up again, ever.
    assert await env.runner.drain_once() == 0
    assert await env.runner.drain_once() == 0


async def test_token_removed_mid_run_retries_with_plain_text(env, monkeypatch):
    from studio.core import publish_runner as runner_module

    _CrashingOperation.calls = 0
    monkeypatch.setattr(runner_module, "PublishOperation", _CrashingOperation)
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    await _approve(env, seed.revision_id, page["intent_digest"])
    await env.runner.drain_once()  # first run dies mid-upload
    # The token is gone in the middle: the next try fails before it starts.
    _sql("UPDATE setting SET secrets = secrets - 'youtube_oauth_token' WHERE section = 'channel'")
    await _rewind_retry(env, seed.revision_id)
    await env.runner.drain_once()
    rows = _sql(
        "SELECT attempts, error FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows[0][0] == 2
    assert "token" in rows[0][1].lower()
    assert _CrashingOperation.calls == 1  # the run never started again
    page = await _page(env, seed.revision_id)
    assert page["operation"]["will_retry"] is True


async def test_finished_failure_does_not_loop_the_runner(env):
    # A persistent server error: the operation stops by itself with a final
    # state document. The runner must not pick the row again, at any speed.
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    digest = page["intent_digest"]
    await _approve(env, seed.revision_id, digest)
    _set_faults(env, http_500={})
    await env.runner.drain_once()
    page = await _page(env, seed.revision_id)
    operation = page["operation"]
    assert operation["state"] == "failed"
    assert operation["error"]
    assert operation["can_resume"] is True
    assert operation["will_retry"] is False
    assert _fake_state(env)["video_count"] == 0
    assert await env.runner.drain_once() == 0
    assert await env.runner.drain_once() == 0
    # Nothing was sent, so a new approval of the same fields queues it again.
    response = await _approve(env, seed.revision_id, digest)
    assert response.status_code == 200
    rows = _sql(
        "SELECT state, attempts FROM publish_operation WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    assert rows == [("requested", 0)]


# --- 13. the runner uses the stored approval time -------------------------------


async def test_runner_uses_the_stored_approval_time(env, monkeypatch):
    from studio.core import publish_runner as runner_module

    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    await _approve(env, seed.revision_id, page["intent_digest"])
    # The stored approval is older than "now" by three days.
    _sql(
        "UPDATE approval SET approved_at = approved_at - interval '3 days' WHERE revision_id = %s",
        (str(seed.revision_id),),
    )
    captured: dict[str, Any] = {}
    real_operation = runner_module.PublishOperation

    class SpyOperation:
        def __init__(self, *, approval, **kwargs):
            captured["approved_at"] = approval.approved_at
            self._inner = real_operation(approval=approval, **kwargs)

        def run(self):
            return self._inner.run()

        def resume(self):
            return self._inner.resume()

    monkeypatch.setattr(runner_module, "PublishOperation", SpyOperation)
    await env.runner.drain_once()
    assert _fake_state(env)["video_count"] == 1
    stored = _sql(
        "SELECT approved_at FROM approval WHERE revision_id = %s AND state = 'active'",
        (str(seed.revision_id),),
    )[0][0]
    assert captured["approved_at"] == stored


# --- 14. uploads switched off: refused at approval already ----------------------


async def test_approval_refused_while_uploads_are_switched_off(pub_settings, tmp_path):
    settings = Settings(
        database_url=ASYNC_DSN,
        media_dir=tmp_path / "media-off",
        allowed_origins="http://testserver,http://localhost",
        roles="api",
        youtube_base_url="",
        inference_api_key=None,
    )
    app = create_app(settings)
    try:
        seed = await _seed(app.state.session_factory, settings.media_dir)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get(f"/api/revisions/{seed.revision_id}/publish")
            assert response.status_code == 200
            digest = response.json()["intent_digest"]
            response = await client.post(
                f"/api/revisions/{seed.revision_id}/approve",
                json={"intent_digest": digest},
            )
            assert response.status_code == 422
            message = response.json()["error"]["message"]
            assert (
                "Uploads to the real YouTube are switched off in this version"
                " of the studio." in message
            )
            assert "The MP4 and captions can be downloaded instead." in message
        rows = _sql(
            "SELECT count(*) FROM publish_operation WHERE revision_id = %s",
            (str(seed.revision_id),),
        )
        assert rows[0][0] == 0
    finally:
        await app.state.engine.dispose()


# --- stopping the app while an upload runs --------------------------------------


async def test_stopping_the_app_mid_upload_continues_without_a_second_video(env):
    seed = await _seed_revision(env, render_bytes=b"fake-mp4-bytes!" * 51200)
    page = await _page(env, seed.revision_id)
    await _approve(env, seed.revision_id, page["intent_digest"])
    _set_faults(env, throttle_chunks={"seconds": 1.0})

    def make_runner() -> PublishRunner:
        return PublishRunner(
            env.app.state.engine,
            env.app.state.session_factory,
            env.settings,
            youtube_base_url=env.fake.base_url,
            sleep=env.runner._sleep,
            lease_ttl_s=3.0,
            poll_interval_s=0.1,
            event_interval_s=0.05,
        )

    async def wait_for(states: tuple[str, ...], seconds: float) -> dict[str, Any]:
        deadline = time.monotonic() + seconds
        doc: dict[str, Any] = {}
        while time.monotonic() < deadline:
            rows = _sql(
                "SELECT state_doc FROM publish_operation WHERE revision_id = %s",
                (str(seed.revision_id),),
            )
            doc = rows[0][0] if rows and rows[0][0] else {}
            if doc.get("state") in states:
                return doc
            await asyncio.sleep(0.05)
        pytest.fail(f"never reached {states}; last: {doc}")

    first = make_runner()
    await first.start()
    await wait_for(("uploading",), 60)
    began = time.monotonic()
    await first.stop()
    assert time.monotonic() - began < 10
    # A stop is not a failure: nothing may be given up on.
    doc = await wait_for(("uploading", "processing", "complete"), 1)
    assert not doc.get("error"), doc

    # The guard after a claim is 60 s; do not wait for it in a test.
    await _rewind_retry(env, seed.revision_id)
    second = make_runner()
    await second.start()
    try:
        await wait_for(("complete",), 120)
    finally:
        await second.stop()
    assert _fake_state(env)["video_count"] == 1


async def test_the_upload_sends_the_description_the_page_showed(env):
    """Approval is for exactly what is sent, the channel footer included."""
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    shown = page["final_description"]
    assert shown != page["fields"]["description"]
    await _approve(env, seed.revision_id, page["intent_digest"])
    await env.runner.drain_once()
    (video,) = _fake_state(env)["videos"].values()
    assert video["snippet"]["description"] == shown


async def test_a_new_footer_needs_a_new_approval(env):
    seed = await _seed_revision(env)
    page = await _page(env, seed.revision_id)
    async with env.app.state.session_factory() as session:
        async with session.begin():
            row = (
                await session.execute(select(Setting).where(Setting.section == "channel"))
            ).scalar_one()
            row.data = {**row.data, "description_footer": "Another footer"}
    response = await _approve(env, seed.revision_id, page["intent_digest"])
    assert response.status_code == 409
    assert (await _page(env, seed.revision_id))["intent_digest"] != page["intent_digest"]
