"""Status-truth tests: the status lines and details must say what is true.

Each test pins one of the texts David was misled by when he used the app: the
render-slot wait text sticking on the video that holds the slot, "Waiting for
the renderer" during a normal long render, "Running final checks" stuck on a
ready revision, the project status line after every video finished, the plain
renderer-unreachable reason, the stuck_queued retry signal, the claims
fallback and the remark_targets payload the review screen places remarks with.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from tests.production_creative.helpers import CLAIMS, seed_base

from studio.core.services.projects import get_home, get_project, get_shell
from studio.director import production_intake as pi
from studio.director.config import sync_dsn
from studio.director.db import get_sync_engine, utcnow
from studio.errors import ApiError
from studio.production.creative.common_steps import renderer_unreachable_summary
from studio.production.creative.db import refresh_project_status_line, transition_revision


def _exec(database_url: str, statement: str, **params: Any) -> None:
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(text(statement), params)


def _revision_row(database_url: str, revision_id: uuid.UUID) -> dict[str, Any] | None:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        row = (
            conn.execute(
                text("SELECT state, detail, error FROM revision WHERE id = :rid"),
                {"rid": revision_id},
            )
            .mappings()
            .first()
        )
    return dict(row) if row is not None else None


async def _wait_detail(
    database_url: str, revision_id: uuid.UUID, needle: str, timeout_s: float = 15.0
) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        row = _revision_row(database_url, revision_id)
        detail = (row or {}).get("detail") or ""
        if needle in detail:
            return detail
        await asyncio.sleep(0.05)
    raise AssertionError(f"the revision detail never contained {needle!r}")


@pytest.fixture
async def async_db(database_url: str):
    engine = create_async_engine(database_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


# --- 1. the render-slot wait text belongs to the video waiting for it -------


async def test_render_slot_holder_shows_its_stage_again(database_url, monkeypatch):
    """The video that waits for the slot says so; the moment it holds the
    slot, its stage detail is back - the holder never keeps the wait text."""
    monkeypatch.setattr(pi, "_database_url", lambda: database_url)
    ids = seed_base(database_url)
    revision_id = uuid.UUID(ids["revision_id"])
    _exec(
        database_url,
        "UPDATE revision SET state = 'animating', detail = 'Building the scene' WHERE id = :rid",
        rid=revision_id,
    )
    holder = psycopg.connect(sync_dsn(database_url), autocommit=True)
    assert holder.execute(
        "SELECT pg_try_advisory_lock(%s)", (pi._RENDER_SLOT_LOCK_KEY,)
    ).fetchone()[0]
    task = asyncio.create_task(pi._acquire_render_slot(ids["revision_id"], 1))
    try:
        waiting = await _wait_detail(database_url, revision_id, pi._SLOT_WAITING_PREFIX)
        assert waiting.startswith(pi._SLOT_WAITING_PREFIX)
        # The other video releases the slot: this one takes it and says its
        # stage again, not that it waits.
        holder.execute("SELECT pg_advisory_unlock(%s)", (pi._RENDER_SLOT_LOCK_KEY,))
        conn, key = await asyncio.wait_for(task, 15)
        row = _revision_row(database_url, revision_id)
        assert row is not None
        assert row["detail"] == "Building the scene"
        await pi._release_render_slot(conn, key, ids["revision_id"])
    finally:
        if not task.done():
            task.cancel()
        holder.close()


# --- 2. "Waiting for the renderer" only when no renderer activity ----------


def _make_spool(root: Path, jobs: dict[str, str]) -> Path:
    """A spool with the given job ids (id -> mode) submitted in in/."""
    spool = root / "spool"
    for job_id, mode in jobs.items():
        job_dir = spool / "in" / job_id
        job_dir.mkdir(parents=True)
        (job_dir / "job.json").write_text(json.dumps({"mode": mode}), encoding="utf-8")
    (spool / "out").mkdir(exist_ok=True)
    (spool / "cancel").mkdir(exist_ok=True)
    return spool


def test_spool_helpers_see_renderer_activity(tmp_path: Path) -> None:
    spool = _make_spool(tmp_path, {"job-1": "final", "job-2": "preview"})
    assert sorted(pi._spool_unanswered_jobs(spool)) == ["job-1", "job-2"]
    # The renderer works inside a staging directory and a workspace while it
    # renders (docs/contracts/renderer.md): either one means "picked up".
    (spool / "out" / ".tmp-job-1-deadbeef").mkdir()
    assert pi._renderer_worked_on(spool, "job-1")
    (spool / ".work").mkdir()
    (spool / ".work" / "job-2-cafe0000").mkdir()
    assert pi._renderer_worked_on(spool, "job-2")
    assert not pi._renderer_worked_on(spool, "job-3")
    assert pi._job_mode(spool, "job-1") == "final"
    assert pi._job_mode(spool, "job-3") == ""
    # An answered job leaves the pending list.
    done = spool / "out" / "job-1"
    done.mkdir()
    (done / "result.json").write_text("{}", encoding="utf-8")
    assert pi._spool_unanswered_jobs(spool) == ["job-2"]


async def _run_watcher_on(spool: Path, monkeypatch) -> list[str]:
    monkeypatch.setattr(pi, "renderer_waiting_after_s", lambda: 0.0)
    monkeypatch.setattr(pi, "_RENDER_WATCH_INTERVAL_S", 0.02)
    writes: list[str] = []
    monkeypatch.setattr(pi, "_set_revision_detail", lambda rid, detail: writes.append(detail))
    await asyncio.wait_for(pi._watch_renderer(spool, str(uuid.uuid4())), 10)
    return writes


async def _run_watcher(tmp_path: Path, monkeypatch, jobs: dict[str, str]) -> list[str]:
    return await _run_watcher_on(_make_spool(tmp_path, jobs), monkeypatch)


async def test_watcher_says_waiting_only_without_renderer_activity(
    tmp_path: Path, monkeypatch
) -> None:
    """A submitted job no renderer touches: say it waits."""
    writes = await _run_watcher(tmp_path / "a", monkeypatch, {"job-a": "final"})
    assert len(writes) == 1
    assert writes[0].startswith("Waiting for the renderer")


async def test_watcher_says_rendering_while_the_renderer_works(tmp_path: Path, monkeypatch) -> None:
    """A normal final render that takes minutes: the renderer has the job
    (staging directory), so the video says it is rendering, never waiting."""
    spool = _make_spool(tmp_path / "b", {"job-b": "final"})
    (spool / "out" / ".tmp-job-b-feed0000").mkdir(parents=True)
    writes = await _run_watcher_on(spool, monkeypatch)
    assert writes == ["Rendering the final video"]


async def test_watcher_stays_silent_for_previews_and_answered_jobs(
    tmp_path: Path, monkeypatch
) -> None:
    """An active preview keeps the stage's own detail; an answered job has
    nothing to say."""
    spool = _make_spool(tmp_path / "c", {"job-c": "preview", "job-d": "final"})
    (spool / "out" / ".tmp-job-c-00000000").mkdir(parents=True)
    done = spool / "out" / "job-d"
    done.mkdir(parents=True)
    (done / "result.json").write_text("{}", encoding="utf-8")
    writes = await _run_watcher_on(spool, monkeypatch)
    assert writes == []


# --- 3. a ready revision does not keep its last stage text ------------------


async def test_ready_revision_says_ready_not_running_final_checks(
    database_url, tmp_path, monkeypatch, async_db
) -> None:
    from studio.core.services import revisions as rev_service

    monkeypatch.setattr(rev_service, "verify_ready_invariants", lambda *args, **kwargs: None)
    ids = seed_base(database_url)
    revision_id = uuid.UUID(ids["revision_id"])
    _exec(
        database_url,
        "UPDATE revision SET state = 'checking', detail = 'Running final checks', "
        "progress = 0.85 WHERE id = :rid",
        rid=revision_id,
    )
    async with async_db() as session:
        summary = await rev_service.transition_revision(
            session, revision_id, "ready", media_dir=tmp_path
        )
        await session.commit()
    assert summary["detail"] == "Ready"
    row = _revision_row(database_url, revision_id)
    assert row is not None
    assert row["detail"] == "Ready"


# --- 4. the project line says how many videos finished ----------------------


def _insert_project(database_url: str, *, status_line: str) -> uuid.UUID:
    project_id = uuid.uuid4()
    _exec(
        database_url,
        "INSERT INTO project (id, slug, title, goal, state, status_line, created_at, "
        "updated_at) VALUES (:id, :slug, 'T', 'G', 'producing', :line, :now, :now)",
        id=project_id,
        slug=f"truth-{project_id.hex[:8]}",
        line=status_line,
        now=utcnow(),
    )
    return project_id


def _insert_candidate(database_url: str, project_id: uuid.UUID, position: int) -> uuid.UUID:
    candidate_id = uuid.uuid4()
    _exec(
        database_url,
        "INSERT INTO candidate (id, project_id, title, idea, position, created_at, "
        "updated_at) VALUES (:id, :pid, 'C', 'I', :pos, :now, :now)",
        id=candidate_id,
        pid=project_id,
        pos=position,
        now=utcnow(),
    )
    return candidate_id


def _insert_revision(
    database_url: str,
    project_id: uuid.UUID,
    candidate_id: uuid.UUID,
    number: int,
    state: str,
    error: str | None = None,
) -> uuid.UUID:
    revision_id = uuid.uuid4()
    _exec(
        database_url,
        "INSERT INTO revision (id, candidate_id, project_id, number, parent_ids, branch, "
        "state, error, progress, detail, mental_object, voice, created_at, updated_at) "
        "VALUES (:id, :cid, :pid, :num, '[]'::jsonb, false, :state, :error, 0.0, '', "
        "'{}'::jsonb, '{}'::jsonb, :now, :now)",
        id=revision_id,
        cid=candidate_id,
        pid=project_id,
        num=number,
        state=state,
        error=error,
        now=utcnow(),
    )
    if state == "ready":
        _exec(
            database_url,
            "UPDATE candidate SET latest_ready_revision_id = :rid WHERE id = :cid",
            rid=revision_id,
            cid=candidate_id,
        )
    return revision_id


def _project_line(database_url: str, project_id: uuid.UUID) -> str:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        return str(
            conn.execute(
                text("SELECT status_line FROM project WHERE id = :pid"), {"pid": project_id}
            ).scalar_one()
        )


def test_status_line_says_how_many_videos_finished(database_url) -> None:
    producing = "Producing the videos from the research treatments"
    project_id = _insert_project(database_url, status_line=producing)
    candidate_a = _insert_candidate(database_url, project_id, 0)
    candidate_b = _insert_candidate(database_url, project_id, 1)
    candidate_c = _insert_candidate(database_url, project_id, 2)
    # One candidate's newer revision replaces its older failed one.
    _insert_revision(database_url, project_id, candidate_a, 1, "failed")
    _insert_revision(database_url, project_id, candidate_a, 2, "ready")
    _insert_revision(database_url, project_id, candidate_b, 1, "failed")
    refresh_project_status_line(database_url, project_id)
    assert _project_line(database_url, project_id) == "1 video ready, 1 failed"
    # The third video is still being made: the count includes that work too.
    running = _insert_revision(database_url, project_id, candidate_c, 1, "checking")
    refresh_project_status_line(database_url, project_id)
    assert _project_line(database_url, project_id) == "1 video ready, 1 failed, 1 in progress"
    # When it finishes too, the count includes it.
    _exec(database_url, "UPDATE revision SET state = 'ready' WHERE id = :rid", rid=running)
    refresh_project_status_line(database_url, project_id)
    assert _project_line(database_url, project_id) == "2 videos ready, 1 failed"


def test_status_line_wording_when_every_video_is_finished(database_url) -> None:
    all_ready = _insert_project(database_url, status_line="Producing")
    for position in range(3):
        candidate = _insert_candidate(database_url, all_ready, position)
        _insert_revision(database_url, all_ready, candidate, 1, "ready")
    refresh_project_status_line(database_url, all_ready)
    assert _project_line(database_url, all_ready) == "3 videos ready"
    only_failed = _insert_project(database_url, status_line="Producing")
    for position in range(2):
        candidate = _insert_candidate(database_url, only_failed, position)
        _insert_revision(database_url, only_failed, candidate, 1, "failed")
    refresh_project_status_line(database_url, only_failed)
    assert _project_line(database_url, only_failed) == "No videos ready, 2 failed"


def test_status_line_keeps_video_ready_when_newest_revision_was_stopped(database_url) -> None:
    project_id = _insert_project(database_url, status_line="7 videos ready, 1 failed")
    candidate = _insert_candidate(database_url, project_id, 0)
    _insert_revision(database_url, project_id, candidate, 1, "ready")
    _insert_revision(database_url, project_id, candidate, 2, "failed", error="Model failed")
    _insert_revision(database_url, project_id, candidate, 3, "failed", error="Stopped by owner")
    refresh_project_status_line(database_url, project_id)
    assert _project_line(database_url, project_id) == "1 video ready"


async def test_project_reads_recompute_a_stale_stored_video_line(database_url, async_db) -> None:
    project_id = _insert_project(database_url, status_line="7 videos ready, 1 failed")
    candidate = _insert_candidate(database_url, project_id, 0)
    _insert_revision(database_url, project_id, candidate, 1, "ready")
    _insert_revision(database_url, project_id, candidate, 3, "failed", error="Stopped by owner")
    refresh_project_status_line(database_url, project_id)
    # Simulate a row written before the fix, then verify every owner-facing read
    # derives the line from the revisions rather than trusting that stale value.
    _exec(
        database_url,
        "UPDATE project SET status_line = '7 videos ready, 1 failed' WHERE id = :pid",
        pid=project_id,
    )
    async with async_db() as session:
        detail = await get_project(session, project_id)
        shell = await get_shell(session)
        home = await get_home(session)
    assert detail["project"]["status_line"] == "1 video ready"
    shell_project = next(p for p in shell["active_projects"] if p["id"] == str(project_id))
    assert shell_project["status_line"] == "1 video ready"
    assert home["ready"]["project"]["status_line"] == "1 video ready"


def test_status_line_counts_stopped_only_video_as_stopped(database_url) -> None:
    project_id = _insert_project(database_url, status_line="Producing")
    candidate = _insert_candidate(database_url, project_id, 0)
    _insert_revision(database_url, project_id, candidate, 1, "failed", error="Stopped by owner")
    refresh_project_status_line(database_url, project_id)
    assert _project_line(database_url, project_id) == "No videos ready, 1 stopped"


def test_status_line_counts_failed_only_video_as_failed(database_url) -> None:
    project_id = _insert_project(database_url, status_line="Producing")
    candidate = _insert_candidate(database_url, project_id, 0)
    _insert_revision(database_url, project_id, candidate, 1, "failed", error="Model failed")
    refresh_project_status_line(database_url, project_id)
    assert _project_line(database_url, project_id) == "No videos ready, 1 failed"


def test_status_line_counts_in_progress_video(database_url) -> None:
    project_id = _insert_project(database_url, status_line="Producing")
    candidate = _insert_candidate(database_url, project_id, 0)
    _insert_revision(database_url, project_id, candidate, 1, "queued")
    refresh_project_status_line(database_url, project_id)
    assert _project_line(database_url, project_id) == "No videos ready, 1 in progress"


def test_status_line_refreshes_on_every_revision_state_change(database_url) -> None:
    project_id = _insert_project(database_url, status_line="Producing")
    candidate = _insert_candidate(database_url, project_id, 0)
    revision_id = _insert_revision(database_url, project_id, candidate, 1, "queued")
    transition_revision(database_url, revision_id, "scripting")
    assert _project_line(database_url, project_id) == "No videos ready, 1 in progress"
    transition_revision(database_url, revision_id, "failed", error="Model failed")
    assert _project_line(database_url, project_id) == "No videos ready, 1 failed"


# --- 5. the renderer-unreachable reason replaces "No scene line compiled" ---


def test_renderer_unreachable_summary_names_only_unreachable_failures() -> None:
    deadline = (
        "job job-abc123 did not finish within 15.0s; it may still be running "
        "and can be adopted by calling render() again"
    )
    assert renderer_unreachable_summary([deadline]) == (
        f"The renderer could not be reached: {deadline}"
    )
    assert renderer_unreachable_summary([None, "", deadline]) == (
        f"The renderer could not be reached: {deadline}"
    )
    assert renderer_unreachable_summary(["Permission denied: '/spool/in'"]) == (
        "The renderer could not be reached: Permission denied: '/spool/in'"
    )
    # A real scene problem among the failures keeps the detailed reason.
    compile_error = "scene.ts(2,1): error TS2304: Cannot find name 'k'"
    assert renderer_unreachable_summary([deadline, compile_error]) is None
    assert renderer_unreachable_summary([compile_error]) is None
    assert renderer_unreachable_summary([]) is None
    assert renderer_unreachable_summary([None, ""]) is None


# --- 6. a queued revision with no progress gets a Retry ---------------------


def test_revision_is_stuck_queued_only_when_progress_stopped() -> None:
    from studio.core.models import Revision
    from studio.core.services.serializers import revision_is_stuck_queued

    moment = datetime.now(UTC)
    old = Revision(id=uuid.uuid4(), state="queued", updated_at=moment - timedelta(minutes=11))
    fresh = Revision(id=uuid.uuid4(), state="queued", updated_at=moment)
    failed = Revision(id=uuid.uuid4(), state="failed", updated_at=moment - timedelta(hours=2))
    assert revision_is_stuck_queued(old)
    assert not revision_is_stuck_queued(fresh)
    assert not revision_is_stuck_queued(failed)
    # The ten-minute line is the boundary, not a vibe.
    nine_minutes = old.updated_at + timedelta(minutes=9)
    eleven_minutes = old.updated_at + timedelta(minutes=11)
    assert not revision_is_stuck_queued(old, now=nine_minutes)
    assert revision_is_stuck_queued(old, now=eleven_minutes)


async def test_retry_of_a_stuck_queued_revision_requeues_it(database_url, async_db) -> None:
    from studio.core.jobs import OutboxJobLauncher
    from studio.core.services import revisions as rev_service

    ids = seed_base(database_url)
    revision_id = uuid.UUID(ids["revision_id"])
    outbox_id = uuid.uuid4()
    _exec(
        database_url,
        "UPDATE revision SET state = 'queued', detail = 'Queued for production', "
        "updated_at = :old WHERE id = :rid",
        old=utcnow() - timedelta(minutes=11),
        rid=revision_id,
    )
    _exec(
        database_url,
        "INSERT INTO job_outbox (id, job_type, target_id, payload, state) "
        "VALUES (:id, 'start_produce', :tid, '{}'::jsonb, 'pending')",
        id=outbox_id,
        tid=revision_id,
    )
    async with async_db() as session:
        summary = await rev_service.retry_revision(session, OutboxJobLauncher(), revision_id)
        await session.commit()
    assert summary["state"] == "queued"
    assert summary["stuck_queued"] is True
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = conn.execute(
            text("SELECT job_type, state FROM job_outbox WHERE target_id = :tid"),
            {"tid": revision_id},
        ).all()
    # The pending start row is pulled and a fresh retry job is queued.
    assert ("start_produce", "failed") in rows
    assert ("retry_revision", "pending") in rows


async def test_retry_rejects_a_queued_revision_that_is_not_stuck(database_url, async_db) -> None:
    from studio.core.jobs import OutboxJobLauncher
    from studio.core.services import revisions as rev_service

    ids = seed_base(database_url)
    revision_id = uuid.UUID(ids["revision_id"])
    async with async_db() as session:
        with pytest.raises(ApiError) as excinfo:
            await rev_service.retry_revision(session, OutboxJobLauncher(), revision_id)
    assert excinfo.value.status_code == 409


# --- 7. the claims panel shows claims even when citations do not resolve ----


async def test_revision_shows_the_project_claims_when_it_cites_none(database_url, async_db) -> None:
    from studio.core.services import revisions as rev_service

    ids = seed_base(database_url)
    revision_id = uuid.UUID(ids["revision_id"])
    # The revision cites a claim id that no longer resolves (a later research
    # run rewrote the ledger): the panel shows the project's claims, not an
    # empty "Claims · 0" while the project has them.
    _exec(
        database_url,
        "UPDATE revision SET claim_ids = CAST(:ids AS jsonb) WHERE id = :rid",
        ids=json.dumps([str(uuid.uuid4())]),
        rid=revision_id,
    )
    async with async_db() as session:
        detail = await rev_service.get_revision(session, revision_id)
    assert {claim["text"] for claim in detail["claims"]} == {body for _, body, _ in CLAIMS}
    # A revision that cites one real claim keeps only that claim.
    cited = CLAIMS[0][0]
    _exec(
        database_url,
        "UPDATE revision SET claim_ids = CAST(:ids AS jsonb) WHERE id = :rid",
        ids=json.dumps([cited]),
        rid=revision_id,
    )
    async with async_db() as session:
        detail = await rev_service.get_revision(session, revision_id)
    assert [claim["id"] for claim in detail["claims"]] == [cited]


# --- 9. the revision carries what each remark named -------------------------


async def test_revision_carries_its_remark_targets(database_url, async_db) -> None:
    from studio.core.services import revisions as rev_service

    ids = seed_base(database_url)
    revision_id = uuid.UUID(ids["revision_id"])
    remark_id = str(uuid.uuid4())
    payload = {
        "requests": [
            {
                "id": remark_id,
                "at_ms": 0,
                "scene_id": "s1",
                "scene_title": "The stack",
                "quote": "light up the layer where each model reads the table",
                "short": "light up",
                "panel": "now",
                "kind": "picture",
                "why": "the remark asks for a change in the picture",
                "line_ids": ["l2"],
                "target": "quote",
            }
        ],
        "picture_requests": [],
        "warnings": [],
    }
    _exec(
        database_url,
        "INSERT INTO artifact (id, project_id, revision_id, kind, title, mime_type, "
        "content, search_text, created_at) VALUES (:id, :pid, :rid, 'remark_targets', "
        "'What your remarks name', 'application/json', CAST(:content AS jsonb), "
        "'remark', :now)",
        id=uuid.uuid4(),
        pid=uuid.UUID(ids["project_id"]),
        rid=revision_id,
        content=json.dumps(payload),
        now=utcnow(),
    )
    async with async_db() as session:
        detail = await rev_service.get_revision(session, revision_id)
    assert detail["remark_targets"] == [
        {
            "id": remark_id,
            "at_ms": 0,
            "quote": "light up the layer where each model reads the table",
            "short": "light up",
            "panel": "now",
            "kind": "picture",
            "line_ids": ["l2"],
            "target": "quote",
        }
    ]
