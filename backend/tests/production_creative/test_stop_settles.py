"""Stopping a video ends its run and settles the project (stop-settles).

Seen live: two revisions stopped via the API were failed with the plain stop
detail, but their ``run`` rows (kind ``revise``, workflow_id
``revise-<revision id>``) stayed ``state='running'`` forever. The header badge
kept saying "1 running" and Home's WORKING NOW listed the project as
producing although all four videos were ready or failed.

The worker-side settle (``fail_revision``, which the stop workflow calls after
cancelling the durable workflow) now ends the revision's run in the same
transaction and settles the project's state; continuing a stopped video marks
the run active again.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import text

from studio.db import make_engine, make_session_factory
from studio.director.db import get_sync_engine, utcnow
from studio.director.db_work import update_run_state
from studio.production.creative.db import fail_revision, refresh_project_status_line

from .helpers import make_run, revision_row, seed_base

STOP_ERROR = "Stopped by owner"
STOP_DETAIL = "Stopped. What was finished is kept; you can continue it."


def _exec(database_url: str, sql: str, **params) -> None:
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(text(sql), params)


def _one(database_url: str, sql: str, **params):
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        return conn.execute(text(sql), params).mappings().one()


def _run_row(database_url: str, run_id: str):
    return _one(
        database_url,
        "SELECT state, workflow_id, started_at, finished_at FROM run WHERE id = :id",
        id=uuid.UUID(run_id),
    )


def _project_row(database_url: str, project_id: str):
    return _one(
        database_url,
        "SELECT state, status_line FROM project WHERE id = :id",
        id=uuid.UUID(project_id),
    )


def _seed_running_run(database_url: str, ids: dict[str, str], kind: str, wfid: str) -> str:
    """A run of the revision, active, with the workflow id the pipeline uses."""
    run_id = make_run(database_url, ids["project_id"], kind=kind)
    _exec(
        database_url,
        "UPDATE run SET state = 'running', workflow_id = :wfid, started_at = :started, "
        "updated_at = :now WHERE id = :id",
        id=uuid.UUID(run_id),
        wfid=wfid,
        started=utcnow() - timedelta(minutes=20),
        now=utcnow(),
    )
    return run_id


def _seed_stopped(database_url: str, ids: dict[str, str]) -> str:
    """The shape an owner stop leaves: the revision failed with the plain
    reason, its run ended (cancelled). Returns the run id."""
    rev_id = ids["revision_id"]
    _exec(
        database_url,
        "UPDATE revision SET state = 'failed', error = :err, detail = :d, updated_at = :now "
        "WHERE id = :id",
        id=uuid.UUID(rev_id),
        err=STOP_ERROR,
        d=STOP_DETAIL,
        now=utcnow(),
    )
    run_id = _seed_running_run(database_url, ids, "revise", f"revise-{rev_id}")
    _exec(
        database_url,
        "UPDATE run SET state = 'cancelled', finished_at = :finished, updated_at = :now "
        "WHERE id = :id",
        id=uuid.UUID(run_id),
        finished=utcnow() - timedelta(minutes=25),
        now=utcnow(),
    )
    return run_id


def _seed_second_ready_candidate(database_url: str, ids: dict[str, str]) -> str:
    """A second candidate whose video is ready, so the settled project has a
    ready video for review and the count line reads "1 video ready, 1 stopped"."""
    cand_id = str(uuid.uuid4())
    rev_id = str(uuid.uuid4())
    now = utcnow()
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position, created_at, "
                "updated_at) VALUES (:id, :pid, 'Second candidate', '', 1, :now, :now)"
            ),
            {
                "id": uuid.UUID(cand_id),
                "pid": uuid.UUID(ids["project_id"]),
                "now": now,
            },
        )
        conn.execute(
            text(
                "INSERT INTO revision (id, candidate_id, project_id, number, parent_ids, "
                "branch, state, progress, detail, ready_at, mental_object, voice, created_at, "
                "updated_at) VALUES (:id, :cid, :pid, 1, '[]'::jsonb, false, 'ready', 1.0, "
                "'Ready', :now, '{}'::jsonb, '{}'::jsonb, :now, :now)"
            ),
            {
                "id": uuid.UUID(rev_id),
                "cid": uuid.UUID(cand_id),
                "pid": uuid.UUID(ids["project_id"]),
                "now": now,
            },
        )
        conn.execute(
            text("UPDATE candidate SET latest_ready_revision_id = :rev WHERE id = :id"),
            {"rev": uuid.UUID(rev_id), "id": uuid.UUID(cand_id)},
        )
    return rev_id


async def _activity(database_url: str) -> list[dict]:
    from studio.core.services.shell import get_activity

    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    try:
        async with factory() as session:
            return await get_activity(session)
    finally:
        await engine.dispose()


async def test_stop_settles_the_run_and_the_project_and_the_badge_drops(database_url):
    ids = seed_base(database_url)
    rev_id = ids["revision_id"]
    _seed_second_ready_candidate(database_url, ids)
    _exec(
        database_url,
        "UPDATE revision SET state = 'rendering', detail = 'Rendering scene 2', "
        "updated_at = :now WHERE id = :id",
        id=uuid.UUID(rev_id),
        now=utcnow(),
    )
    run_id = _seed_running_run(database_url, ids, "revise", f"revise-{rev_id}")
    # The project is being worked on: it shows in "Working now" (the badge).
    before = await _activity(database_url)
    assert [item["kind"] for item in before] == ["phase"]
    assert before[0]["project_id"] == ids["project_id"]

    # The worker's stop settle: cancel the workflow (nothing runs here), then
    # fail the revision - the run must end in the same transaction.
    fail_revision(database_url, uuid.UUID(rev_id), error=STOP_ERROR, detail=STOP_DETAIL)

    row = revision_row(database_url, rev_id)
    assert row is not None
    assert row["state"] == "failed"
    assert row["error"] == STOP_ERROR
    assert row["detail"] == STOP_DETAIL

    run_row = _run_row(database_url, run_id)
    assert run_row["state"] == "cancelled"
    assert run_row["finished_at"] is not None
    assert run_row["workflow_id"] == f"revise-{rev_id}"

    project = _project_row(database_url, ids["project_id"])
    assert project["state"] == "ready"
    assert project["status_line"] == "1 video ready, 1 stopped"

    names = _one(
        database_url,
        "SELECT count(*) AS n FROM event WHERE project_id = :pid AND name = 'project.updated'",
        pid=uuid.UUID(ids["project_id"]),
    )
    assert names["n"] >= 1

    # The badge: nothing is being made, so the activity list is empty.
    after = await _activity(database_url)
    assert after == []


async def test_stop_settle_is_idempotent(database_url):
    ids = seed_base(database_url)
    rev_id = ids["revision_id"]
    _exec(
        database_url,
        "UPDATE revision SET state = 'checking', detail = 'Running final checks', "
        "updated_at = :now WHERE id = :id",
        id=uuid.UUID(rev_id),
        now=utcnow(),
    )
    run_id = _seed_running_run(database_url, ids, "produce", f"produce-{rev_id}")
    fail_revision(database_url, uuid.UUID(rev_id), error=STOP_ERROR, detail=STOP_DETAIL)
    first = _run_row(database_url, run_id)
    assert first["state"] == "cancelled"
    # A second settle (the stop job replayed, or a retry stop) changes nothing.
    fail_revision(database_url, uuid.UUID(rev_id), error=STOP_ERROR, detail=STOP_DETAIL)
    second = _run_row(database_url, run_id)
    assert dict(second) == dict(first)


async def test_non_stop_failure_ends_the_run_failed(database_url):
    ids = seed_base(database_url)
    rev_id = ids["revision_id"]
    _exec(
        database_url,
        "UPDATE revision SET state = 'rendering', detail = 'Rendering scene 2', "
        "updated_at = :now WHERE id = :id",
        id=uuid.UUID(rev_id),
        now=utcnow(),
    )
    run_id = _seed_running_run(database_url, ids, "produce", f"produce-{rev_id}")
    fail_revision(
        database_url, uuid.UUID(rev_id), error="Model failed", detail="Failed to finish the video"
    )
    run_row = _run_row(database_url, run_id)
    assert run_row["state"] == "failed"
    assert run_row["finished_at"] is not None


async def test_repeated_stop_settle_ends_a_run_left_on_an_already_failed_revision(database_url):
    """The row shape seen live: the revision is failed (stopped) but its run
    stayed running. A settle - the stop job replayed after a worker restart -
    still ends the run."""
    ids = seed_base(database_url)
    rev_id = ids["revision_id"]
    _exec(
        database_url,
        "UPDATE revision SET state = 'failed', error = :err, detail = :d, updated_at = :now "
        "WHERE id = :id",
        id=uuid.UUID(rev_id),
        err=STOP_ERROR,
        d=STOP_DETAIL,
        now=utcnow(),
    )
    run_id = _seed_running_run(database_url, ids, "revise", f"revise-{rev_id}")
    fail_revision(database_url, uuid.UUID(rev_id), error=STOP_ERROR, detail=STOP_DETAIL)
    run_row = _run_row(database_url, run_id)
    assert run_row["state"] == "cancelled"
    assert run_row["finished_at"] is not None


class _RecordingLauncher:
    """The retry job's launcher stub: records the revision it queues."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def retry_revision(self, session, revision_id):
        self.calls.append(str(revision_id))
        return uuid.uuid4()


async def test_continue_after_stop_marks_the_run_running_again(database_url):
    """The continue path: the ended run is queued again and a settled project
    returns to producing (the worker then marks the run running when the retry
    workflow starts from its saved checkpoint - the same update the retry
    step makes here)."""
    from studio.core.services import revisions

    ids = seed_base(database_url)
    rev_id = ids["revision_id"]
    run_id = _seed_stopped(database_url, ids)
    # The stop's project settle: with every video finished the project leaves
    # 'producing' (here: nothing ready, so idle with the count line).
    refresh_project_status_line(database_url, uuid.UUID(ids["project_id"]))
    settled = _project_row(database_url, ids["project_id"])
    assert settled["state"] == "idle"
    assert settled["status_line"] == "No videos ready, 1 stopped"

    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    launcher = _RecordingLauncher()
    try:
        async with factory() as session:
            await revisions.retry_revision(session, launcher, uuid.UUID(rev_id))
            await session.commit()
    finally:
        await engine.dispose()
    assert launcher.calls == [rev_id]

    row = revision_row(database_url, rev_id)
    assert row is not None and row["state"] == "queued"
    run_row = _run_row(database_url, run_id)
    assert run_row["state"] == "queued"
    assert run_row["started_at"] is None
    assert run_row["finished_at"] is None
    project = _project_row(database_url, ids["project_id"])
    assert project["state"] == "producing"
    assert project["status_line"] == "No videos ready, 1 in progress"

    # The retry workflow marks the run running from its checkpoint (the call
    # step_start_revise makes with the mode's run id).
    update_run_state(
        database_url, run_id=uuid.UUID(run_id), state="running", workflow_id="retry-test"
    )
    run_row = _run_row(database_url, run_id)
    assert run_row["state"] == "running"
    assert run_row["started_at"] is not None
    assert run_row["finished_at"] is None
