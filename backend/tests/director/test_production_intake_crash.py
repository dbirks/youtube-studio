"""SIGKILL crash tests through the real `studio worker` process.

Killing the worker at a row-taken/workflow-started, narration, scene or
render-submitted point must leave exactly one revision, one artifact set and
one completion behind after a restart; the same for a revise run.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from tests.director.test_production_intake_support import (
    expected_script_line_count,
    kill_worker,
    new_executor_id,
    spawn_real_worker,
    wait_pause,
    wait_state_async,
)
from tests.production_creative.helpers import (
    add_outbox,
    add_remark,
    close_worker,
    make_run,
    revision_row,
    seed_base,
    seed_ready_source_revision,
    start_fake_renderer,
    stop_proc,
    wait_outbox_state,
)

from studio.director.db import get_sync_engine
from studio.production.creative.workflows_revise import revise_revision_id


@pytest.mark.parametrize(
    "step", ["produce.start", "produce.narrate", "produce.scene_plan", "produce.preview"]
)
async def test_sigkill_produce_restarts_completes_exactly_once(
    database_url: str, dbos_schema: str, tmp_path: Path, step: str
) -> None:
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
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()
    renderer = start_fake_renderer(spool)
    executor_id = new_executor_id("prodintake-crash")
    worker1 = spawn_real_worker(
        database_url=database_url,
        media_dir=tmp_path / "media",
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=executor_id,
        hook_dir=hook_dir,
        pause_step=step,
        log_path=tmp_path / "w1.log",
    )
    worker2 = None
    try:
        wait_pause(hook_dir, step, worker1, database_url=database_url, dbos_schema=dbos_schema)
        kill_worker(worker1)
        (hook_dir / f"release_{step.replace('/', '_').replace(':', '_')}").write_text("go")
        worker2 = spawn_real_worker(
            database_url=database_url,
            media_dir=tmp_path / "media",
            work_dir=tmp_path / "work",
            spool=spool,
            dbos_schema=dbos_schema,
            executor_id=executor_id,
            log_path=tmp_path / "w2.log",
        )
        row = await wait_state_async(
            database_url, ids["revision_id"], {"ready", "failed"}, timeout_s=120
        )
        if row["state"] == "ready":
            await asyncio.to_thread(wait_outbox_state, database_url, outbox, "done")
        else:
            await asyncio.to_thread(wait_outbox_state, database_url, outbox, "failed")
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(
            f"{exc!r}\nworker log tail:\n{worker_log_tail(worker2 or worker1)}"
        ) from exc
    finally:
        close_worker(worker1)
        if worker2 is not None:
            close_worker(worker2)
        stop_proc(renderer)

    assert row["state"] == "ready", row.get("error")
    assert len(row["script"]) == expected_script_line_count()
    assert row["render_sha256"]
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM revision WHERE candidate_id = :cid"),
                {"cid": uuid.UUID(ids["candidate_id"])},
            ).scalar_one()
            == 1
        )
        for kind in ("video_mp4", "creative_manifest", "script_draft"):
            assert (
                conn.execute(
                    text("SELECT count(*) FROM artifact WHERE revision_id = :rid AND kind = :kind"),
                    {"rid": uuid.UUID(ids["revision_id"]), "kind": kind},
                ).scalar_one()
                == 1
            ), kind
        states = conn.execute(text("SELECT state FROM job_outbox")).scalars().all()
        assert all(state == "done" for state in states), states
        seqs = conn.execute(text("SELECT seq FROM event ORDER BY seq ASC")).scalars().all()
        assert seqs == list(range(1, len(seqs) + 1))
        # finish_run marks the outbox done just before the run, so poll for the
        # run to settle instead of racing the second write.
        run_states: list[str] = []
        run_deadline = time.time() + 15
        while time.time() < run_deadline:
            run_states = conn.execute(text("SELECT state FROM run")).scalars().all()
            if run_states == ["done"]:
                break
            await asyncio.sleep(0.1)
        assert run_states == ["done"], run_states


async def test_sigkill_revise_restarts_completes_exactly_once(
    database_url: str, dbos_schema: str, tmp_path: Path
) -> None:
    ids = seed_base(database_url)
    media_dir = tmp_path / "media"
    seed_ready_source_revision(database_url, media_dir, ids)
    old_before = revision_row(database_url, ids["revision_id"])
    add_remark(
        database_url,
        ids["revision_id"],
        at_ms=20000,
        body="Make the 24 rows label bigger and keep it beside the row.",
        short="Bigger rows label",
    )
    run_id = make_run(database_url, ids["project_id"], kind="revise")
    outbox = add_outbox(
        database_url,
        job_type="start_revise",
        target_id=ids["revision_id"],
        run_id=run_id,
        payload={"project_id": ids["project_id"], "revision_id": ids["revision_id"]},
    )
    new_id = revise_revision_id(ids["revision_id"], run_id, None)
    spool = tmp_path / "spool"
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir()
    renderer = start_fake_renderer(spool)
    executor_id = new_executor_id("prodintake-revise")
    revise_env = {"STUDIO_CREATIVE_SCENARIO": "revise_happy"}
    worker1 = spawn_real_worker(
        database_url=database_url,
        media_dir=media_dir,
        work_dir=tmp_path / "work",
        spool=spool,
        dbos_schema=dbos_schema,
        executor_id=executor_id,
        hook_dir=hook_dir,
        pause_step="revise.preview",
        extra_env=revise_env,
        log_path=tmp_path / "w1.log",
    )
    worker2 = None
    try:
        wait_pause(
            hook_dir, "revise.preview", worker1, database_url=database_url, dbos_schema=dbos_schema
        )
        kill_worker(worker1)
        (hook_dir / "release_revise_preview").write_text("go")
        worker2 = spawn_real_worker(
            database_url=database_url,
            media_dir=media_dir,
            work_dir=tmp_path / "work",
            spool=spool,
            dbos_schema=dbos_schema,
            executor_id=executor_id,
            extra_env=revise_env,
            log_path=tmp_path / "w2.log",
        )
        row = await wait_state_async(database_url, new_id, {"ready", "failed"}, timeout_s=120)
        if row["state"] == "ready":
            await asyncio.to_thread(wait_outbox_state, database_url, outbox, "done")
        else:
            await asyncio.to_thread(wait_outbox_state, database_url, outbox, "failed")
    except Exception as exc:
        from tests.director.test_production_intake_support import worker_log_tail

        raise AssertionError(
            f"{exc!r}\nworker log tail:\n{worker_log_tail(worker2 or worker1)}"
        ) from exc
    finally:
        close_worker(worker1)
        if worker2 is not None:
            close_worker(worker2)
        stop_proc(renderer)

    assert row["state"] == "ready", row.get("error")
    assert row["change_summary"]
    assert row["parent_ids"]
    old_after = revision_row(database_url, ids["revision_id"])
    assert old_after["render_sha256"] == old_before["render_sha256"]
    assert old_after["script"] == old_before["script"]
    assert old_after["state"] == "ready"
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        assert (
            conn.execute(
                text("SELECT count(*) FROM revision WHERE id = :id"), {"id": uuid.UUID(new_id)}
            ).scalar_one()
            == 1
        )
        assert (
            conn.execute(
                text(
                    "SELECT count(*) FROM artifact WHERE revision_id = :rid "
                    "AND kind = 'creative_manifest'"
                ),
                {"rid": uuid.UUID(new_id)},
            ).scalar_one()
            == 1
        )
        states = conn.execute(text("SELECT state FROM job_outbox")).scalars().all()
        assert all(state == "done" for state in states), states
        seqs = conn.execute(text("SELECT seq FROM event ORDER BY seq ASC")).scalars().all()
        assert seqs == list(range(1, len(seqs) + 1))
