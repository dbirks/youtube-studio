"""Orchestrator review: behaviour the first test round did not cover."""

import uuid

import pytest
from sqlalchemy import select

from studio.core.media import store_bytes
from studio.core.models import Artifact, Candidate, Card, JobOutbox, Project, Revision
from studio.core.services import revisions
from studio.errors import ApiError


async def _card(session, kind="question", **payload):
    card = Card(kind=kind, state="open", payload=payload)
    session.add(card)
    await session.commit()
    return card.id


async def _jobs(session, job_type):
    rows = await session.execute(select(JobOutbox).where(JobOutbox.job_type == job_type))
    return [row.target_id for row in rows.scalars()]


async def _candidate(session, states):
    project = Project(slug="sample-p", title="Sample: p", state="producing")
    session.add(project)
    await session.flush()
    cand = Candidate(project_id=project.id, title="c")
    session.add(cand)
    await session.flush()
    ids = []
    for number, state in enumerate(states, 1):
        rev = Revision(
            candidate_id=cand.id, project_id=project.id, number=number, state=state, title="r"
        )
        session.add(rev)
        await session.flush()
        ids.append(rev.id)
    await session.commit()
    return cand.id, ids


async def _make_renderable(session, media_dir, rev_id):
    blob = store_bytes(media_dir, f"video {rev_id}".encode())
    art = Artifact(
        kind="video", path=blob.rel_path, mime_type="video/mp4", sha256=blob.sha256, title="v"
    )
    session.add(art)
    await session.flush()
    rev = await session.get(Revision, rev_id)
    rev.video_artifact_id, rev.render_sha256, rev.duration_ms = art.id, blob.sha256, 1000
    await session.commit()


async def test_an_answer_reaches_the_director(core_client, db_session):
    card_id = await _card(db_session, prompt="Which one?", choices=[{"id": "a", "label": "A"}])
    body = {"intent": "answer", "args": {"choice_id": "a"}}
    assert (await core_client.post(f"/api/cards/{card_id}/actions", json=body)).status_code == 200
    assert await _jobs(db_session, "card_answered") == [card_id]


async def test_answer_by_voice_keeps_the_question_open(core_client, db_session):
    card_id = await _card(db_session, prompt="Which one?")
    body = {"intent": "answer_by_voice", "args": {}}
    reply = (await core_client.post(f"/api/cards/{card_id}/actions", json=body)).json()
    assert reply["state"] == "open"
    assert await _jobs(db_session, "card_answered") == []


async def test_approval_without_the_change_id_is_refused(core_client, db_session):
    card_id = await _card(db_session, "change_to_approve", summary="s", items=[], change_id="v2")
    body = {"intent": "approve", "args": {}}
    assert (await core_client.post(f"/api/cards/{card_id}/actions", json=body)).status_code == 409


async def test_retry_only_for_a_failed_revision(core_client, db_session):
    _, (failed, ready) = await _candidate(db_session, ["failed", "ready"])
    reply = await core_client.post(f"/api/revisions/{failed}/retry")
    assert (reply.status_code, reply.json()["state"]) == (202, "queued")
    assert (await core_client.post(f"/api/revisions/{failed}/retry")).status_code == 409
    assert (await core_client.post(f"/api/revisions/{ready}/retry")).status_code == 409
    assert (await core_client.post(f"/api/revisions/{uuid.uuid4()}/retry")).status_code == 404
    assert await _jobs(db_session, "retry_revision") == [failed]


async def test_ready_needs_a_real_video_file(db_session, core_settings):
    _, (rev_id,) = await _candidate(db_session, ["checking"])
    with pytest.raises(ApiError):
        await revisions.transition_revision(
            db_session, rev_id, "ready", media_dir=core_settings.media_dir
        )


async def test_an_older_revision_finishing_late_is_not_the_latest(db_session, core_settings):
    cand_id, (old, new) = await _candidate(db_session, ["checking", "checking"])
    for rev_id in (new, old):
        await _make_renderable(db_session, core_settings.media_dir, rev_id)
        await revisions.transition_revision(
            db_session, rev_id, "ready", media_dir=core_settings.media_dir
        )
        await db_session.commit()
    cand = await db_session.get(Candidate, cand_id, populate_existing=True)
    assert cand.latest_ready_revision_id == new


async def test_a_retry_is_committed_before_the_response_starts(core_app, db_session, database_url):
    """Seen live: after Try again the page refetched at once and still read "failed".

    FastAPI runs request-scoped dependency exit code (the session commit) after the response
    is sent, so a client acting on the response could read the old row. The session
    dependencies are function-scoped now: the change is committed when the response starts.
    """
    from studio.db import make_engine, make_session_factory

    _, (failed,) = await _candidate(db_session, ["failed"])
    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    seen: dict[str, str | None] = {}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            seen["status"] = str(message["status"])
            async with factory() as other:
                row = await other.get(Revision, failed)
                seen["state"] = row.state if row is not None else None

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": f"/api/revisions/{failed}/retry",
        "raw_path": f"/api/revisions/{failed}/retry".encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
    }
    try:
        await core_app(scope, receive, send)
    finally:
        await engine.dispose()
    assert seen == {"status": "202", "state": "queued"}
