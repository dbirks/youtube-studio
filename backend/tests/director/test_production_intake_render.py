"""Render gate behaviour through the real worker process.

At most one video (setting) is in the scene and render stages at a time; the
others wait and say so, while their scripts and narration still run in
parallel. A missing renderer must say "Waiting for the renderer" and fail the
revision with a plain reason that a retry can recover from.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from tests.director.test_production_intake_support import (
    gate_log_entries,
    new_executor_id,
    spawn_real_worker,
    wait_detail_contains,
    wait_outbox_rows,
    wait_requeued,
    wait_state_async,
)
from tests.production_creative.helpers import (
    FAKE_RENDERER,
    add_candidate_revision,
    add_outbox,
    close_worker,
    make_run,
    revision_row,
    seed_base,
    start_fake_renderer,
    stop_proc,
    wait_outbox_state,
)

from studio.director.db import get_sync_engine


@pytest.fixture
async def api_base(database_url: str, tmp_path: Path) -> AsyncIterator[str]:
    from tests.director.test_production_intake_support import serve_api

    async with serve_api(database_url, tmp_path) as url:
        yield url


def _start_slow_renderer(spool: Path, delay_ms: int) -> subprocess.Popen:
    from tests.production_creative.helpers import track_proc

    return track_proc(
        subprocess.Popen(
            [
                sys.executable,
                str(FAKE_RENDERER),
                "--spool",
                str(spool),
                "--poll-ms",
                "20",
                "--delay-ms",
                str(delay_ms),
            ],
            cwd=Path(__file__).resolve().parents[2],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    )


async def test_render_gate_serializes_renders_and_scripts_run_in_parallel(
    database_url: str, dbos_schema: str, tmp_path: Path
) -> None:
    """Two queued videos: renders never overlap, the waiting revision says so,
    and both still reach ready."""
    ids = seed_base(database_url)
    _candidate2, revision2 = add_candidate_revision(
        database_url, ids["project_id"], position=1, title="Host-device conveyor"
    )
    run_a = make_run(database_url, ids["project_id"], kind="produce", note="A")
    run_b = make_run(database_url, ids["project_id"], kind="produce", note="B")
    outbox_a = add_outbox(
        database_url,
        job_type="start_produce",
        target_id=ids["revision_id"],
        run_id=run_a,
        payload={
            "project_id": ids["project_id"],
            "candidate_id": ids["candidate_id"],
            "revision_id": ids["revision_id"],
        },
    )
    outbox_b = add_outbox(
        database_url,
        job_type="start_produce",
        target_id=revision2,
        run_id=run_b,
        payload={
            "project_id": ids["project_id"],
            "candidate_id": _candidate2,
            "revision_id": revision2,
        },
    )
    spool = tmp_path / "spool"
    gate_log = tmp_path / "gate.jsonl"
    renderer = _start_slow_renderer(spool, 3000)
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-gate"),
        extra_env={"STUDIO_PRODUCTION_GATE_LOG": str(gate_log)},
        log_path=tmp_path / "worker.log",
    )
    try:
        row_a = await wait_state_async(
            database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=180
        )
        row_b = await wait_state_async(database_url, revision2, {"ready", "failed"}, timeout_s=180)
        assert row_a["state"] == "ready", row_a.get("error")
        assert row_b["state"] == "ready", row_b.get("error")
        await asyncio.to_thread(wait_outbox_state, database_url, outbox_a, "done")
        await asyncio.to_thread(wait_outbox_state, database_url, outbox_b, "done")

        entries = gate_log_entries(gate_log)
        revs = {e["revision_id"] for e in entries if e["event"] == "slot_acquired"}
        assert ids["revision_id"] in revs and revision2 in revs
        # Each render step acquires and releases one slot; build the real
        # intervals by replaying the log in order.
        intervals: list[tuple[str, float, float]] = []
        open_at: dict[str, float] = {}
        for e in entries:
            rev = e["revision_id"]
            if e["event"] == "slot_acquired":
                assert rev not in open_at, f"revision {rev} acquired twice without releasing"
                open_at[rev] = e["ts"]
            elif e["event"] == "slot_released":
                start = open_at.pop(rev, None)
                assert start is not None, f"release without acquire for {rev}"
                intervals.append((rev, start, e["ts"]))
        assert not open_at, "a render slot was never released"
        for i in range(len(intervals)):
            for j in range(i + 1, len(intervals)):
                rev_i, s_i, e_i = intervals[i]
                rev_j, s_j, e_j = intervals[j]
                if rev_i != rev_j:
                    assert not (s_i < e_j and s_j < e_i), (
                        f"renders of {rev_i} and {rev_j} overlapped"
                    )
        # The waiting revision said so while the other held the slot.
        waiting = [e for e in entries if e["event"] == "slot_waiting"]
        assert waiting, f"no revision ever waited for a render slot; log: {entries}"
        for w in waiting:
            holder = [
                (rev, s, e)
                for (rev, s, e) in intervals
                if rev != w["revision_id"] and s <= w["ts"] <= e
            ]
            assert holder, f"wait at {w['ts']} was not inside another revision's slot"
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(f"{exc!r}\nworker log tail:\n{worker_log_tail(worker)}") from exc
    finally:
        close_worker(worker)
        stop_proc(renderer)


async def test_missing_renderer_says_waiting_fails_plain_and_retry_works(
    database_url: str, dbos_schema: str, tmp_path: Path, api_base: str
) -> None:
    """No renderer: after the waiting threshold the revision says it is waiting
    for the renderer, then fails with a plain reason; with a renderer running,
    the retry endpoint finishes the video."""
    ids = seed_base(database_url)
    run_id = make_run(database_url, ids["project_id"], kind="produce", note="Produce it")
    outbox = add_outbox(
        database_url,
        job_type="start_produce",
        target_id=ids["revision_id"],
        run_id=run_id,
        payload={
            "project_id": ids["project_id"],
            "candidate_id": ids["candidate_id"],
            "revision_id": ids["revision_id"],
        },
    )
    spool = tmp_path / "spool"
    gate_log = tmp_path / "gate.jsonl"
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-norenderer"),
        extra_env={
            "STUDIO_PRODUCTION_GATE_LOG": str(gate_log),
            "STUDIO_RENDERER_WAITING_AFTER_S": "1",
            "STUDIO_CREATIVE_PREVIEW_DEADLINE_S": "15",
        },
        log_path=tmp_path / "worker.log",
    )
    try:
        detail = await wait_detail_contains(
            database_url, ids["revision_id"], "Waiting for the renderer", timeout_s=25
        )
        assert detail.startswith("Waiting for the renderer"), detail
        row = await wait_state_async(database_url, ids["revision_id"], {"failed"}, timeout_s=60)
        error = row.get("error") or ""
        assert error, "revision failed without a plain reason"
        assert "Traceback" not in error and len(error) <= 500, error
        await asyncio.to_thread(wait_outbox_state, database_url, outbox, "failed")
        waiting_entries = gate_log_entries(gate_log)
        assert any(e["event"] == "renderer_waiting" for e in waiting_entries)

        # With a renderer running, the retry endpoint finishes the video.
        renderer = start_fake_renderer(spool)
        try:
            async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
                resp = await client.post(f"/api/revisions/{ids['revision_id']}/retry")
                assert resp.status_code == 202, resp.text
            await wait_requeued(database_url, ids["revision_id"])
            ready = await wait_state_async(
                database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=150
            )
            assert ready["state"] == "ready", ready.get("error")
            assert ready["render_sha256"]
        finally:
            stop_proc(renderer)
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(f"{exc!r}\nworker log tail:\n{worker_log_tail(worker)}") from exc
    finally:
        close_worker(worker)


def _seed_explore_project(database_url: str) -> str:
    """A project with research material and a queued explore run."""
    from tests.production_creative.helpers import CLAIMS, utcnow

    eng = get_sync_engine(database_url)
    project_id = uuid.uuid4()
    now = utcnow()
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, "
                "created_at, updated_at) VALUES (:id, :slug, :title, :goal, 'researching', "
                "'Researching', :now, :now)"
            ),
            {
                "id": project_id,
                "slug": f"prodintake-research-{project_id.hex[:8]}",
                "title": "N-gram lookup explainer",
                "goal": "Explain how n-gram lookup tables feed selected layers.",
                "now": now,
            },
        )
        for _claim_id, body, status in CLAIMS:
            conn.execute(
                text(
                    "INSERT INTO claim (id, project_id, text, status, created_at) "
                    "VALUES (:id, :pid, :body, :status, :now)"
                ),
                {
                    "id": uuid.uuid4(),  # the shared CLAIMS ids belong to project A
                    "pid": project_id,
                    "body": body,
                    "status": status,
                    "now": now,
                },
            )
    return str(project_id)


async def test_research_runs_while_a_render_holds_the_slot(
    database_url: str, dbos_schema: str, tmp_path: Path
) -> None:
    """A research run completes while a video holds the render slot, and the
    end-of-research handoff queues the project's first videos behind the gate."""
    ids = seed_base(database_url)
    run_a = make_run(database_url, ids["project_id"], kind="produce", note="A")
    add_outbox(
        database_url,
        job_type="start_produce",
        target_id=ids["revision_id"],
        run_id=run_a,
        payload={
            "project_id": ids["project_id"],
            "candidate_id": ids["candidate_id"],
            "revision_id": ids["revision_id"],
        },
    )
    project_b = _seed_explore_project(database_url)
    run_b = make_run(database_url, project_b, kind="explore", note="Explain n-gram lookup")
    add_outbox(
        database_url,
        job_type="start_explore",
        target_id=project_b,
        run_id=run_b,
        payload={"project_id": project_b, "note": "Explain n-gram lookup"},
    )
    spool = tmp_path / "spool"
    renderer = _start_slow_renderer(spool, 12000)
    worker = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=new_executor_id("prodintake-research"),
        setup_hook="tests.director.test_production_intake_support:setup_research_and_creative",
        log_path=tmp_path / "worker.log",
    )
    try:
        # The explore run of project B completes while video A is still mid
        # pipeline: research never waits for a render.
        b_state = None
        a_state_when_b_done = None
        a_error_when_b_done = None
        deadline = time.time() + 90
        while time.time() < deadline:
            eng = get_sync_engine(database_url)
            with eng.connect() as conn:
                b_state = conn.execute(
                    text("SELECT state FROM run WHERE id = :rid"),
                    {"rid": uuid.UUID(run_b)},
                ).scalar_one()
            if b_state == "done":
                a_row = await asyncio.to_thread(revision_row, database_url, ids["revision_id"])
                a_state_when_b_done = a_row and a_row["state"]
                a_error_when_b_done = a_row and a_row.get("error")
                break
            await asyncio.sleep(0.2)
        assert b_state == "done", f"explore run ended as {b_state!r}"
        assert a_state_when_b_done not in (None, "ready", "failed"), (
            f"video A was {a_state_when_b_done!r} when research finished; "
            f"research must not wait for a render; error: {a_error_when_b_done!r}"
        )
        # The end-of-research handoff queues one video per picked treatment.
        rows = await wait_outbox_rows(database_url, "start_produce", 5, timeout_s=45)
        b_revision_ids = [
            str(r["target_id"]) for r in rows if str(r["target_id"]) != ids["revision_id"]
        ]
        assert len(b_revision_ids) == 4, b_revision_ids
        # At least one handoff-queued video renders through the gate to ready.
        # Every render of every video (scene previews included) takes the one
        # slot in turn, so with a 12 s renderer the budget must cover the
        # serialized queue ahead of that video.
        ready_any = False
        deadline = time.time() + 300
        while time.time() < deadline and not ready_any:
            for rid in b_revision_ids:
                row = await asyncio.to_thread(revision_row, database_url, rid)
                if row is None:
                    continue
                if row["state"] == "ready":
                    ready_any = True
                    break
                if row["state"] == "failed":
                    raise AssertionError(f"B video {rid} failed: {row.get('error')}")
            if not ready_any:
                await asyncio.sleep(0.5)
        assert ready_any, "no handoff-queued video completed through the render gate"
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(f"{exc!r}\nworker log tail:\n{worker_log_tail(worker)}") from exc
    finally:
        close_worker(worker)
        stop_proc(renderer)
