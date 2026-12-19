"""Plain DBOS workflows for explore, child tasks, stop_task, and retry_task."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from dbos import DBOS, SetWorkflowID
from sqlalchemy import text

from studio.director.config import load_runtime_config
from studio.director.db import get_sync_engine
from studio.director.db_ops import failure_summary, mark_outbox_state
from studio.director.db_work import update_project_status, update_run_state, update_task_progress
from studio.director.explore_steps import (
    TASK_QUEUE_NAME,
    get_runtime_settings,
    step_persist_explore_outputs,
    step_plan_round,
    step_run_child_task,
    step_start_explore,
    step_synthesize_and_judge,
)
from studio.director.policy import EXPLORE_PARENT_CAPABILITIES, MAX_DEPTH, plain_style
from studio.director.schemas import PlanTask


@DBOS.workflow()
async def explore_child_task_workflow(
    run_id_str: str,
    project_id_str: str | None,
    task_id_str: str,
    spec_json: str,
    model_name: str,
    parent_caps_list: list[str],
    depth: int = 1,
    max_depth: int = MAX_DEPTH,
) -> str:
    cfg = get_runtime_settings()
    tid = uuid.UUID(task_id_str)
    try:
        return await step_run_child_task(
            run_id_str,
            project_id_str,
            task_id_str,
            spec_json,
            model_name,
            parent_caps_list,
            depth,
            max_depth,
        )
    except asyncio.CancelledError:
        await asyncio.to_thread(
            update_task_progress,
            cfg.database_url,
            task_id=tid,
            state="cancelled",
            detail="Stopped by owner",
        )
        raise
    except Exception as exc:
        if "cancel" in type(exc).__name__.lower():
            await asyncio.to_thread(
                update_task_progress,
                cfg.database_url,
                task_id=tid,
                state="cancelled",
                detail="Stopped by owner",
            )
            raise
        reason = plain_style(str(exc)) or "Task failed"
        await asyncio.to_thread(
            update_task_progress,
            cfg.database_url,
            task_id=tid,
            state="failed",
            error=failure_summary(reason),
            detail="Task failed",
        )
        return json.dumps(
            {
                "task_id": task_id_str,
                "status": "failed",
                "error": reason,
                "proposed_claims": [],
            }
        )


async def _run_task_round(
    run_id_str: str,
    project_id_str: str,
    tasks_info: list[dict[str, Any]],
    parent_caps_list: list[str],
    max_depth: int,
) -> list[dict[str, Any]]:
    cfg = get_runtime_settings()
    task_queue = await DBOS.retrieve_queue_async(TASK_QUEUE_NAME)
    if task_queue is None:
        raise RuntimeError("director_tasks queue was not registered before launch")

    handles: list[tuple[dict[str, Any], Any]] = []
    for t in tasks_info:
        with SetWorkflowID(t["workflow_id"]):
            handle = await task_queue.enqueue_async(
                explore_child_task_workflow,
                run_id_str,
                project_id_str,
                t["task_id"],
                json.dumps(t["spec"]),
                t["model"],
                parent_caps_list,
                1,
                max_depth,
            )
        handles.append((t, handle))

    outcomes: list[dict[str, Any]] = []
    for t, handle in handles:
        tid = uuid.UUID(t["task_id"])
        try:
            raw = await handle.get_result()
            parsed = json.loads(raw)
            parsed.setdefault("title", t["spec"]["title"])
            outcomes.append(parsed)
        except Exception as exc:

            def _read_task_state(task_id: uuid.UUID = tid) -> Any:
                eng = get_sync_engine(cfg.database_url)
                with eng.connect() as conn:
                    return conn.execute(
                        text("SELECT state FROM task WHERE id = :id"),
                        {"id": task_id},
                    ).scalar_one_or_none()

            db_state = await asyncio.to_thread(_read_task_state)
            if db_state == "cancelled" or "cancel" in type(exc).__name__.lower():
                await asyncio.to_thread(
                    update_task_progress,
                    cfg.database_url,
                    task_id=tid,
                    state="cancelled",
                    detail="Stopped by owner",
                )
                outcomes.append(
                    {
                        "task_id": t["task_id"],
                        "title": t["spec"]["title"],
                        "status": "cancelled",
                        "proposed_claims": [],
                    }
                )
            else:
                reason = plain_style(str(exc)) or "Task failed"
                await asyncio.to_thread(
                    update_task_progress,
                    cfg.database_url,
                    task_id=tid,
                    state="failed",
                    error=failure_summary(reason),
                    detail="Task failed",
                )
                outcomes.append(
                    {
                        "task_id": t["task_id"],
                        "title": t["spec"]["title"],
                        "status": "failed",
                        "error": reason,
                        "proposed_claims": [],
                    }
                )
    return outcomes


@DBOS.workflow()
async def explore_project_workflow(
    project_id_str: str,
    run_id_str: str,
    note: str,
    outbox_id_str: str | None = None,
    parent_caps_list: list[str] | None = None,
) -> str:
    cfg = get_runtime_settings()
    _, limits = await asyncio.to_thread(load_runtime_config, cfg)
    caps = (
        list(parent_caps_list)
        if parent_caps_list is not None
        else sorted(EXPLORE_PARENT_CAPABILITIES)
    )
    pid = uuid.UUID(project_id_str)
    rid = uuid.UUID(run_id_str)

    try:
        await step_start_explore(project_id_str, run_id_str)
        usages: list[dict[str, Any]] = []

        plan1_json = await step_plan_round(project_id_str, run_id_str, 1, note, caps, "[]")
        plan1 = json.loads(plan1_json)
        if plan1.get("usage"):
            usages.append(plan1["usage"])
        if plan1.get("refused"):
            await asyncio.to_thread(
                update_run_state,
                cfg.database_url,
                run_id=rid,
                state="failed",
                error=plan1["refused"],
            )
            await asyncio.to_thread(
                update_project_status,
                cfg.database_url,
                effect_key=f"explore:refused:{run_id_str}",
                project_id=pid,
                state="idle",
                status_line=failure_summary(plan1["refused"]),
            )
            await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "failed")
            return json.dumps({"status": "refused", "error": plan1["refused"]})

        outcomes = (
            await _run_task_round(
                run_id_str, project_id_str, plan1["tasks"], caps, limits.max_depth
            )
            if plan1.get("tasks")
            else []
        )

        # Round 2 (optional, at most 2 rounds total).
        plan2_json = await step_plan_round(
            project_id_str, run_id_str, 2, note, caps, json.dumps(outcomes)
        )
        plan2 = json.loads(plan2_json)
        if plan2.get("usage"):
            usages.append(plan2["usage"])
        if plan2.get("needs_more") and plan2.get("tasks"):
            outcomes2 = await _run_task_round(
                run_id_str, project_id_str, plan2["tasks"], caps, limits.max_depth
            )
            outcomes.extend(outcomes2)

        for o in outcomes:
            if o.get("usage"):
                usages.append(o["usage"])

        synth_json = await step_synthesize_and_judge(
            project_id_str, run_id_str, note, json.dumps(outcomes)
        )
        result = await step_persist_explore_outputs(
            project_id_str,
            run_id_str,
            outbox_id_str,
            synth_json,
            json.dumps(usages),
        )
        return json.dumps(result)
    except Exception as exc:
        reason = plain_style(str(exc)) or "Research failed"
        await asyncio.to_thread(
            update_run_state, cfg.database_url, run_id=rid, state="failed", error=reason
        )
        await asyncio.to_thread(
            update_project_status,
            cfg.database_url,
            effect_key=f"explore:failed:{run_id_str}",
            project_id=pid,
            state="idle",
            status_line=f"Research stopped: {failure_summary(reason)}",
        )
        await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "failed")
        raise


@DBOS.workflow()
async def stop_task_workflow(task_id_str: str, outbox_id_str: str | None = None) -> str:
    cfg = get_runtime_settings()
    tid = uuid.UUID(task_id_str)

    def _load_task() -> Any:
        eng = get_sync_engine(cfg.database_url)
        with eng.connect() as conn:
            return (
                conn.execute(
                    text("SELECT state, workflow_id FROM task WHERE id = :id"),
                    {"id": tid},
                )
                .mappings()
                .first()
            )

    row = await asyncio.to_thread(_load_task)
    if row and row["state"] != "queued":
        if row["workflow_id"]:
            try:
                await DBOS.cancel_workflow_async(str(row["workflow_id"]))
            except Exception:
                pass
        await asyncio.to_thread(
            update_task_progress,
            cfg.database_url,
            task_id=tid,
            state="cancelled",
            detail="Stopped by owner",
        )
    await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "done")
    return json.dumps({"task_id": task_id_str, "state": "cancelled"})


@DBOS.workflow()
async def retry_task_workflow(task_id_str: str, outbox_id_str: str | None = None) -> str:
    cfg = get_runtime_settings()
    models_cfg, limits = await asyncio.to_thread(load_runtime_config, cfg)
    tid = uuid.UUID(task_id_str)

    def _load_retry_row() -> Any:
        eng = get_sync_engine(cfg.database_url)
        with eng.connect() as conn:
            return (
                conn.execute(
                    text(
                        """
                        SELECT t.id, t.run_id, t.project_id, t.title, t.goal, t.capabilities,
                               t.workflow_id, r.note
                        FROM task t
                        JOIN run r ON r.id = t.run_id
                        WHERE t.id = :id
                        """
                    ),
                    {"id": tid},
                )
                .mappings()
                .first()
            )

    row = await asyncio.to_thread(_load_retry_row)
    if row is None:
        await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "failed")
        return json.dumps({"task_id": task_id_str, "state": "missing"})

    suffix = (outbox_id_str or uuid.uuid4().hex)[:8]
    new_wfid = f"{row['workflow_id'] or tid.hex[:8]}.retry.{suffix}"

    def _set_retry_wfid() -> None:
        eng = get_sync_engine(cfg.database_url)
        with eng.begin() as conn:
            conn.execute(
                text("UPDATE task SET workflow_id = :wfid WHERE id = :id"),
                {"wfid": new_wfid, "id": tid},
            )

    await asyncio.to_thread(_set_retry_wfid)
    spec = PlanTask(
        title=str(row["title"]),
        goal=str(row["goal"]),
        instructions=str(row["goal"]),
        capabilities=list(row["capabilities"] or []),
        needs_images=False,
        expected_artifact="task_note",
    )
    from studio.director.policy import resolve_task_model

    model_name = resolve_task_model(spec, models_cfg)
    task_queue = await DBOS.retrieve_queue_async(TASK_QUEUE_NAME)
    if task_queue is None:
        raise RuntimeError("director_tasks queue not registered")
    with SetWorkflowID(new_wfid):
        handle = await task_queue.enqueue_async(
            explore_child_task_workflow,
            str(row["run_id"]),
            str(row["project_id"]) if row["project_id"] else None,
            task_id_str,
            spec.model_dump_json(),
            model_name,
            sorted(EXPLORE_PARENT_CAPABILITIES),
            1,
            limits.max_depth,
        )
    res = await handle.get_result()
    await asyncio.to_thread(mark_outbox_state, cfg.database_url, outbox_id_str, "done")
    return res
