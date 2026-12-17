"""POST /api/revisions/{id}/stop: the owner stops a video that is being made.

The API process does not run workflows, so the route writes a ``stop_revision``
outbox job for the worker (the same way stopping a task does). Allowed while
queued or in progress; ready and failed answer 409 with a plain reason;
pressing twice writes no second job while one is pending.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from studio.core.models import Candidate, JobOutbox, Project, Revision


async def _make_revision(db_session, state: str) -> Revision:
    project = Project(
        slug=f"stop-{uuid.uuid4().hex[:8]}",
        title="Stop test",
        goal="Explain stopping.",
        state="producing",
        status_line="Producing",
    )
    db_session.add(project)
    await db_session.flush()
    candidate = Candidate(project_id=project.id, title="Candidate", idea="An idea.", position=0)
    db_session.add(candidate)
    await db_session.flush()
    revision = Revision(
        candidate_id=candidate.id,
        project_id=project.id,
        number=1,
        parent_ids=[],
        branch=False,
        state=state,
        progress=0.4,
        detail="rendering scene 2",
        title="Candidate",
    )
    db_session.add(revision)
    await db_session.commit()
    return revision


async def _pending_stop_jobs(db_session, revision_id: uuid.UUID) -> int:
    rows = (
        (
            await db_session.execute(
                select(JobOutbox.id).where(
                    JobOutbox.job_type == "stop_revision",
                    JobOutbox.target_id == revision_id,
                    JobOutbox.state == "pending",
                )
            )
        )
        .scalars()
        .all()
    )
    return len(rows)


@pytest.mark.parametrize(
    "state",
    ["queued", "scripting", "voicing", "animating", "rendering", "checking"],
)
async def test_stop_in_progress_answers_202_and_writes_one_job(core_client, db_session, state):
    revision = await _make_revision(db_session, state)
    resp = await core_client.post(f"/api/revisions/{revision.id}/stop")
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["id"] == str(revision.id)
    # The state only changes when the worker has settled the cancel; the 202
    # carries the record as it is, still in progress.
    assert body["state"] == state
    assert await _pending_stop_jobs(db_session, revision.id) == 1

    # Pressing twice does nothing extra while the first job is pending.
    again = await core_client.post(f"/api/revisions/{revision.id}/stop")
    assert again.status_code == 202, again.text
    assert await _pending_stop_jobs(db_session, revision.id) == 1


async def test_stop_ready_and_failed_answer_409_with_a_plain_reason(core_client, db_session):
    ready = await _make_revision(db_session, "ready")
    resp = await core_client.post(f"/api/revisions/{ready.id}/stop")
    assert resp.status_code == 409, resp.text
    error = resp.json()["error"]
    assert error["code"] == "invalid_state"
    assert "finished" in error["message"]
    assert await _pending_stop_jobs(db_session, ready.id) == 0

    failed = await _make_revision(db_session, "failed")
    resp = await core_client.post(f"/api/revisions/{failed.id}/stop")
    assert resp.status_code == 409, resp.text
    assert "not being made" in resp.json()["error"]["message"]
    assert await _pending_stop_jobs(db_session, failed.id) == 0


async def test_stop_unknown_revision_answers_404(core_client, db_session):
    resp = await core_client.post(f"/api/revisions/{uuid.uuid4()}/stop")
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


async def test_stop_from_a_foreign_origin_is_rejected(core_client, db_session):
    revision = await _make_revision(db_session, "rendering")
    resp = await core_client.post(
        f"/api/revisions/{revision.id}/stop",
        headers={"Origin": "http://evil.example"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "bad_origin"
    assert await _pending_stop_jobs(db_session, revision.id) == 0


async def test_stop_keeps_the_contract_schema(core_client, db_session):
    """The 202 body is the full Revision record (contract: 202 Revision)."""
    revision = await _make_revision(db_session, "rendering")
    resp = await core_client.post(f"/api/revisions/{revision.id}/stop")
    assert resp.status_code == 202
    body = resp.json()
    for field in (
        "id",
        "candidate_id",
        "number",
        "state",
        "progress",
        "detail",
        "error",
        "title",
        "mental_object",
        "video_url",
        "script",
        "scenes",
        "cues",
        "claims",
        "remarks",
        "voice",
        "checks",
        "render_sha256",
    ):
        assert field in body, field
