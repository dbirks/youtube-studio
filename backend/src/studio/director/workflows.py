"""Top-level DBOS workflows and queue registration for the director."""

from __future__ import annotations

import asyncio
import json
import uuid

from dbos import DBOS, SetWorkflowID
from sqlalchemy import text

from studio.director.config import load_runtime_config
from studio.director.db import get_sync_engine
from studio.director.db_ops import (
    exception_summary,
    mark_outbox_state,
    mark_owner_message_transcription_failed,
    mark_transcription_job_state,
)
from studio.director.db_work import update_run_state
from studio.director.explore_steps import RUN_QUEUE_NAME, TASK_QUEUE_NAME, get_runtime_settings
from studio.director.guidance_learning import step_learn_guidance
from studio.director.triage_steps import (
    step_apply_triage,
    step_clean_and_interpret,
    step_handle_card_answered,
    step_run_triage,
    step_transcribe_audio,
)
from studio.director.workflows_explore import (
    explore_child_task_workflow,  # noqa: F401 - register before DBOS.launch
    explore_project_workflow,
    retry_task_workflow,  # noqa: F401 - register before DBOS.launch
    stop_task_workflow,  # noqa: F401 - register before DBOS.launch
)


def register_director_queues() -> None:
    """Register DBOS queues with concurrency limits from settings (sync)."""
    cfg = get_runtime_settings()
    _, limits = load_runtime_config(cfg)
    DBOS.register_queue(
        RUN_QUEUE_NAME,
        global_concurrency=max(2, limits.max_concurrent_tasks),
        polling_interval_sec=0.05,
    )
    DBOS.register_queue(
        TASK_QUEUE_NAME,
        global_concurrency=limits.max_concurrent_tasks,
        polling_interval_sec=0.05,
    )


async def register_director_queues_async() -> None:
    """Register DBOS queues with concurrency limits from settings (async)."""
    cfg = get_runtime_settings()
    _, limits = load_runtime_config(cfg)
    await DBOS.register_queue_async(
        RUN_QUEUE_NAME,
        global_concurrency=max(2, limits.max_concurrent_tasks),
        polling_interval_sec=0.05,
    )
    await DBOS.register_queue_async(
        TASK_QUEUE_NAME,
        global_concurrency=limits.max_concurrent_tasks,
        polling_interval_sec=0.05,
    )


async def _enqueue_followups(apply_result_json: str) -> None:
    res = json.loads(apply_result_json)
    run_q = await DBOS.retrieve_queue_async(RUN_QUEUE_NAME)
    if run_q is None:
        raise RuntimeError("director_runs queue was not registered")
    for job in res.get("explore_jobs", []):
        with SetWorkflowID(job["wfid"]):
            await run_q.enqueue_async(
                explore_project_workflow,
                job["project_id"],
                job["run_id"],
                job["note"],
            )
    for card_id in res.get("answered_cards", []):
        with SetWorkflowID(f"card-answered-{card_id}-voice"):
            await run_q.enqueue_async(card_answered_workflow, card_id, None)


@DBOS.workflow()
async def transcribe_and_triage_workflow(
    capture_id_str: str,
    message_id_str: str,
    outbox_id_str: str | None = None,
) -> str:
    cfg = get_runtime_settings()
    try:
        asr_json = await step_transcribe_audio(capture_id_str, message_id_str)
        asr = json.loads(asr_json)
        if not asr.get("ok"):
            await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "failed")
            return asr_json

        clean_json = await step_clean_and_interpret(capture_id_str, message_id_str, asr["raw_text"])
        clean = json.loads(clean_json)

        triage_json = await step_run_triage(
            message_id_str,
            capture_id_str,
            asr["raw_text"],
            clean["cleaned_text"],
            clean["interpretation"],
            json.dumps(asr.get("segments", [])),
            json.dumps(asr.get("words", [])),
            int(asr.get("duration_ms", 0)),
        )
        apply_json = await step_apply_triage(message_id_str, capture_id_str, triage_json, None)
        await _enqueue_followups(apply_json)
        if json.loads(apply_json).get("remarks_saved"):
            await step_learn_guidance(message_id_str)
        await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "done")
        return apply_json
    except Exception as exc:
        # Keep the first line of the failure on the job and the owner message;
        # POST /api/captures/{id}/retry re-runs the capture workflow.
        await asyncio.to_thread(
            mark_transcription_job_state,
            cfg.database_url,
            capture_id_str,
            "failed",
            exception_summary(exc),
        )
        await asyncio.to_thread(
            mark_owner_message_transcription_failed,
            cfg.database_url,
            uuid.UUID(message_id_str),
        )
        await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "failed")
        raise


@DBOS.workflow()
async def triage_message_workflow(
    message_id_str: str,
    run_id_str: str,
    outbox_id_str: str | None = None,
) -> str:
    cfg = get_runtime_settings()
    rid = uuid.UUID(run_id_str)
    mid = uuid.UUID(message_id_str)
    wfid = DBOS.workflow_id
    try:
        await asyncio.to_thread(
            update_run_state,
            cfg.database_url,
            run_id=rid,
            state="running",
            workflow_id=wfid,
        )

        def _load_msg() -> str:
            eng = get_sync_engine(cfg.database_url)
            with eng.connect() as conn:
                return (
                    conn.execute(
                        text("SELECT text FROM message WHERE id = :id"), {"id": mid}
                    ).scalar_one_or_none()
                    or ""
                )

        msg_text = await asyncio.to_thread(_load_msg)
        triage_json = await step_run_triage(
            message_id_str,
            None,
            msg_text,
            msg_text,
            msg_text,
            "[]",
            "[]",
            0,
            run_id_str,
        )
        apply_json = await step_apply_triage(message_id_str, None, triage_json, run_id_str)
        await _enqueue_followups(apply_json)
        if json.loads(apply_json).get("remarks_saved"):
            await step_learn_guidance(message_id_str)
        await asyncio.to_thread(update_run_state, cfg.database_url, run_id=rid, state="done")
        await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "done")
        return apply_json
    except Exception as exc:
        await asyncio.to_thread(
            update_run_state, cfg.database_url, run_id=rid, state="failed", error=str(exc)
        )
        await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "failed")
        raise


@DBOS.workflow()
async def card_answered_workflow(card_id_str: str, outbox_id_str: str | None = None) -> str:
    res_json = await step_handle_card_answered(card_id_str, outbox_id_str)
    res = json.loads(res_json)
    followup = res.get("followup")
    if followup:
        run_q = await DBOS.retrieve_queue_async(RUN_QUEUE_NAME)
        if run_q is not None:
            with SetWorkflowID(followup["wfid"]):
                await run_q.enqueue_async(
                    explore_project_workflow,
                    followup["project_id"],
                    followup["run_id"],
                    followup["note"],
                )
    return res_json
