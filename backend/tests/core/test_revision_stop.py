"""POST /api/revisions/{id}/stop: the owner stops a video that is being made.

The API process does not run workflows, so the route writes a ``stop_revision``
outbox job for the worker (the same way stopping a task does). Allowed while
queued or in progress; ready and failed answer 409 with a plain reason;
pressing twice writes no second job while one is pending.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from studio.core.models import Candidate, JobOutbox, Project, Revision, Run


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


async def _seed_stopped_video(db_session, *, run_state: str = "cancelled"):
    """A project whose videos settled after an owner stop: one video ready,
    one stopped revision and its ended run - the shape the stop leaves (the
    run of a stopped video ends with the revision: production.creative.db).
    The project sits in 'ready' with the finished-count line."""
    project = Project(
        slug=f"stop-cont-{uuid.uuid4().hex[:8]}",
        title="Stop then continue",
        goal="Explain continuing a stopped video.",
        state="ready",
        status_line="1 video ready, 1 failed",
    )
    db_session.add(project)
    await db_session.flush()
    ready_candidate = Candidate(
        project_id=project.id, title="Ready candidate", idea="An idea.", position=0
    )
    stopped_candidate = Candidate(
        project_id=project.id, title="Stopped candidate", idea="Another idea.", position=1
    )
    db_session.add_all([ready_candidate, stopped_candidate])
    await db_session.flush()
    db_session.add(
        Revision(
            candidate_id=ready_candidate.id,
            project_id=project.id,
            number=1,
            parent_ids=[],
            branch=False,
            state="ready",
            progress=1.0,
            detail="Ready",
            title="Ready candidate",
            ready_at=datetime.now(UTC),
        )
    )
    stopped = Revision(
        candidate_id=stopped_candidate.id,
        project_id=project.id,
        number=1,
        parent_ids=[],
        branch=False,
        state="failed",
        progress=0.5,
        detail="Stopped. What was finished is kept; you can continue it.",
        error="Stopped by owner",
        title="Stopped candidate",
    )
    db_session.add(stopped)
    await db_session.flush()
    now = datetime.now(UTC)
    run = Run(
        project_id=project.id,
        kind="revise",
        state=run_state,
        workflow_id=f"revise-{stopped.id}",
        started_at=now - timedelta(minutes=30),
        finished_at=now - timedelta(minutes=25),
    )
    db_session.add(run)
    await db_session.commit()
    return project, stopped, run


async def test_retry_after_stop_marks_the_run_queued_again_and_the_project_producing(
    core_client, db_session
):
    """Continue on a stopped video: the ended run is active again (the worker
    marks it running when the retry workflow starts from its saved checkpoint)
    and a settled project returns to 'producing', so the header badge and
    Home's WORKING NOW show the video again."""
    project, stopped, run = await _seed_stopped_video(db_session)
    resp = await core_client.post(f"/api/revisions/{stopped.id}/retry")
    assert resp.status_code == 202, resp.text
    assert resp.json()["state"] == "queued"

    # The app committed through its own session; read the rows fresh with SQL
    # (the seeded ORM objects sit in this session's identity map).
    run_row = (
        await db_session.execute(
            text("SELECT state, started_at, finished_at FROM run WHERE id = :id"),
            {"id": str(run.id)},
        )
    ).one()
    assert run_row.state == "queued"
    assert run_row.finished_at is None
    assert run_row.started_at is None

    proj_row = (
        await db_session.execute(
            text("SELECT state, status_line FROM project WHERE id = :id"),
            {"id": str(project.id)},
        )
    ).one()
    assert proj_row.state == "producing"
    # The queued retry is visible as work in progress, while the older ready
    # revision still counts as a ready video.
    assert proj_row.status_line == "1 video ready, 1 in progress"

    jobs = (
        (
            await db_session.execute(
                select(JobOutbox.id).where(
                    JobOutbox.job_type == "retry_revision",
                    JobOutbox.target_id == stopped.id,
                    JobOutbox.state == "pending",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(jobs) == 1

    names = (
        (
            await db_session.execute(
                text("SELECT name FROM event WHERE project_id = :pid ORDER BY seq"),
                {"pid": str(project.id)},
            )
        )
        .scalars()
        .all()
    )
    assert "project.updated" in names


async def test_retry_does_not_reopen_a_finished_run(core_client, db_session):
    """A run the workflow already finished ('done') is never reopened by a
    retry of a stuck queued revision."""
    project, stopped, run = await _seed_stopped_video(db_session, run_state="done")
    # Move the revision to the stuck-queued shape Retry also accepts.
    await db_session.execute(
        text(
            "UPDATE revision SET state = 'queued', progress = 0.0, updated_at = :old WHERE id = :id"
        ),
        {"old": datetime.now(UTC) - timedelta(minutes=30), "id": str(stopped.id)},
    )
    await db_session.commit()
    resp = await core_client.post(f"/api/revisions/{stopped.id}/retry")
    assert resp.status_code == 202, resp.text
    run_row = (
        await db_session.execute(
            text("SELECT state, finished_at FROM run WHERE id = :id"),
            {"id": str(run.id)},
        )
    ).one()
    assert run_row.state == "done"
    assert run_row.finished_at is not None
