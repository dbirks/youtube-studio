"""Transactional DB operations for projects, runs, tasks, sources, claims, and remarks."""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from studio.director.db import (
    append_event_sync,
    det_uuid,
    get_sync_engine,
    run_idempotent_effect,
    utcnow,
)
from studio.director.db_ops import slugify
from studio.director.policy import clamp_short_remark, plain_style


def create_project_and_run(
    database_url: str,
    *,
    effect_key: str,
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    title: str,
    goal: str,
    note: str,
    workflow_id: str,
) -> dict[str, Any]:
    """Create a new project + queued explore run idempotently."""

    def _do(conn: Connection) -> dict[str, Any]:
        now = utcnow()
        slug = slugify(title, project_id.hex)
        conn.execute(
            text(
                """
                INSERT INTO project (
                    id, slug, title, goal, state, status_line, needs_you, created_at, updated_at
                )
                VALUES (
                    :id, :slug, :title, :goal, 'researching', 'Starting research', false, :now, :now
                )
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": project_id,
                "slug": slug,
                "title": plain_style(title, max_len=250) or "Untitled topic",
                "goal": plain_style(goal) or plain_style(note),
                "now": now,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO run (
                    id, project_id, kind, state, note, workflow_id, created_at, updated_at
                )
                VALUES (:id, :project_id, 'explore', 'queued', :note, :wfid, :now, :now)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": run_id,
                "project_id": project_id,
                "note": note,
                "wfid": workflow_id,
                "now": now,
            },
        )
        append_event_sync(conn, "project.updated", project_id, project_id)
        return {"project_id": str(project_id), "run_id": str(run_id)}

    return run_idempotent_effect(database_url, effect_key, _do)


def create_followup_run(
    database_url: str,
    *,
    effect_key: str,
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    kind: str,
    note: str,
    workflow_id: str | None = None,
) -> dict[str, Any]:
    """Create a follow-up run (more / revise / explore) on an existing project."""

    def _do(conn: Connection) -> dict[str, Any]:
        now = utcnow()
        conn.execute(
            text(
                """
                INSERT INTO run (
                    id, project_id, kind, state, note, workflow_id, created_at, updated_at
                )
                VALUES (:id, :project_id, :kind, 'queued', :note, :wfid, :now, :now)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": run_id,
                "project_id": project_id,
                "kind": kind,
                "note": note,
                "wfid": workflow_id,
                "now": now,
            },
        )
        if kind in ("explore", "more"):
            conn.execute(
                text(
                    """
                    UPDATE project
                    SET state = 'researching',
                        status_line = 'Starting follow-up research',
                        updated_at = :now
                    WHERE id = :pid
                    """
                ),
                {"pid": project_id, "now": now},
            )
            append_event_sync(conn, "project.updated", project_id, project_id)
        return {"project_id": str(project_id), "run_id": str(run_id)}

    return run_idempotent_effect(database_url, effect_key, _do)


def update_run_state(
    database_url: str,
    *,
    run_id: uuid.UUID,
    state: str,
    workflow_id: str | None = None,
    error: str | None = None,
) -> None:
    eng = get_sync_engine(database_url)
    now = utcnow()
    with eng.begin() as conn:
        if state == "running":
            conn.execute(
                text(
                    """
                    UPDATE run
                    SET state = 'running',
                        workflow_id = COALESCE(:wfid, workflow_id),
                        started_at = COALESCE(started_at, :now),
                        updated_at = :now
                    WHERE id = :id
                    """
                ),
                {"id": run_id, "wfid": workflow_id, "now": now},
            )
        else:
            clean_err = plain_style(error) if error else None
            if state == "failed" and clean_err:
                existing_err = conn.execute(
                    text("SELECT error FROM run WHERE id = :id"),
                    {"id": run_id},
                ).scalar_one_or_none()
                if existing_err and clean_err not in existing_err and "elapsed=" in existing_err:
                    clean_err = f"{existing_err}; {clean_err}"
            conn.execute(
                text(
                    """
                    UPDATE run
                    SET state = :state,
                        error = :error,
                        finished_at = COALESCE(finished_at, :now),
                        updated_at = :now
                    WHERE id = :id
                    """
                ),
                {
                    "id": run_id,
                    "state": state,
                    "error": clean_err,
                    "now": now,
                },
            )


def record_model_failure(
    database_url: str,
    *,
    run_id: uuid.UUID | None,
    project_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    step_name: str,
    model_name: str,
    elapsed_s: float,
    error_type: str,
    error: str,
    timed_out: bool = False,
) -> None:
    """Record a failed or timed-out model call as an artifact and on run.error."""
    if run_id is None:
        return
    clean_err = plain_style(error, max_len=400) or error_type
    kind_word = "timed out" if timed_out else "failed"
    summary_line = (
        f"{step_name} ({model_name}) {kind_word} after {elapsed_s:.2f}s: {error_type}: {clean_err}"
    )
    eng = get_sync_engine(database_url)
    now = utcnow()
    art_id = uuid.uuid4()
    payload = {
        "step": step_name,
        "model": model_name,
        "elapsed_s": round(elapsed_s, 3),
        "timed_out": timed_out,
        "error_type": error_type,
        "error": clean_err,
        "occurred_at": now.isoformat(),
    }
    with eng.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO artifact (
                    id, project_id, run_id, task_id, kind, title,
                    mime_type, content, search_text, created_at
                )
                VALUES (
                    :id, :project_id, :run_id, :task_id, 'model_failure', :title,
                    'application/json', CAST(:content AS jsonb), :search_text, :now
                )
                """
            ),
            {
                "id": art_id,
                "project_id": project_id,
                "run_id": run_id,
                "task_id": task_id,
                "title": f"Model {kind_word}: {step_name}"[:255],
                "content": json.dumps(payload),
                "search_text": summary_line,
                "now": now,
            },
        )
        existing = conn.execute(
            text("SELECT error FROM run WHERE id = :id"),
            {"id": run_id},
        ).scalar_one_or_none()
        combined = f"{existing}; {summary_line}" if existing else summary_line
        conn.execute(
            text("UPDATE run SET error = :err, updated_at = :now WHERE id = :id"),
            {"id": run_id, "err": combined[:4000], "now": now},
        )


def update_project_status(
    database_url: str,
    *,
    effect_key: str,
    project_id: uuid.UUID,
    state: str | None = None,
    status_line: str | None = None,
    needs_you: bool | None = None,
) -> dict[str, Any]:
    def _do(conn: Connection) -> dict[str, Any]:
        now = utcnow()
        # Only the given fields change, in one statement: reading the row first and writing
        # everything back would undo what another run or the owner changed in between.
        updated = conn.execute(
            text(
                """
                UPDATE project
                SET state = COALESCE(CAST(:state AS varchar), state),
                    status_line = COALESCE(CAST(:status_line AS text), status_line),
                    needs_you = COALESCE(CAST(:needs_you AS boolean), needs_you),
                    updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "id": project_id,
                "state": state,
                "status_line": plain_style(status_line, max_len=500)
                if status_line is not None
                else None,
                "needs_you": needs_you,
                "now": now,
            },
        )
        if updated.rowcount == 0:
            return {"missing": True}
        append_event_sync(conn, "project.updated", project_id, project_id)
        return {"project_id": str(project_id)}

    return run_idempotent_effect(database_url, effect_key, _do)


def insert_task_row(
    database_url: str,
    *,
    effect_key: str,
    task_id: uuid.UUID,
    run_id: uuid.UUID,
    project_id: uuid.UUID | None,
    parent_id: uuid.UUID | None,
    title: str,
    goal: str,
    capabilities: list[str],
    workflow_id: str,
) -> dict[str, Any]:
    def _do(conn: Connection) -> dict[str, Any]:
        now = utcnow()
        conn.execute(
            text(
                """
                INSERT INTO task (
                    id, run_id, project_id, parent_id, title, goal,
                    capabilities, state, progress, detail, workflow_id, created_at, updated_at
                )
                VALUES (
                    :id, :run_id, :project_id, :parent_id, :title, :goal,
                    CAST(:caps AS jsonb), 'queued', 0.0, 'Queued', :wfid, :now, :now
                )
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": task_id,
                "run_id": run_id,
                "project_id": project_id,
                "parent_id": parent_id,
                "title": plain_style(title, max_len=250),
                "goal": plain_style(goal),
                "caps": json.dumps(capabilities),
                "wfid": workflow_id,
                "now": now,
            },
        )
        append_event_sync(conn, "task.updated", project_id, task_id)
        return {"task_id": str(task_id)}

    return run_idempotent_effect(database_url, effect_key, _do)


def update_task_progress(
    database_url: str,
    *,
    task_id: uuid.UUID,
    state: str | None = None,
    progress: float | None = None,
    detail: str | None = None,
    error: str | None = None,
    emit_event: bool = True,
) -> str:
    """Update task row unless already cancelled (never overwrite cancelled state)."""
    eng = get_sync_engine(database_url)
    now = utcnow()
    with eng.begin() as conn:
        row = (
            conn.execute(
                text("SELECT project_id, state FROM task WHERE id = :id FOR UPDATE"),
                {"id": task_id},
            )
            .mappings()
            .first()
        )
        if row is None:
            return "missing"
        current_state = str(row["state"])
        if current_state == "cancelled" and state not in (None, "cancelled", "queued"):
            return "cancelled"
        new_state = state if state is not None else current_state
        started_sql = "COALESCE(started_at, :now)" if new_state == "running" else "started_at"
        finished_sql = (
            "COALESCE(finished_at, :now)"
            if new_state in ("done", "failed", "cancelled")
            else "finished_at"
        )
        conn.execute(
            text(
                f"""
                UPDATE task
                SET state = :state,
                    progress = COALESCE(:progress, progress),
                    detail = COALESCE(:detail, detail),
                    error = :error,
                    started_at = {started_sql},
                    finished_at = {finished_sql},
                    updated_at = :now
                WHERE id = :id
                """
            ),
            {
                "id": task_id,
                "state": new_state,
                "progress": progress,
                "detail": plain_style(detail) if detail is not None else None,
                "error": plain_style(error) if error is not None else None,
                "now": now,
            },
        )
        if emit_event:
            append_event_sync(conn, "task.updated", row["project_id"], task_id)
        return new_state


def save_source(
    database_url: str,
    *,
    project_id: uuid.UUID,
    title: str,
    url: str,
    content_text: str,
    sha256: str | None,
) -> uuid.UUID:
    """Store a fetched web source idempotently per (project_id, url)."""
    sid = det_uuid(f"source:{project_id}:{url}")
    eng = get_sync_engine(database_url)
    now = utcnow()
    with eng.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO source (
                    id, project_id, title, url, content_text, sha256, retrieved_at, created_at
                )
                VALUES (:id, :project_id, :title, :url, :content_text, :sha256, :now, :now)
                ON CONFLICT (id) DO UPDATE SET
                    title = EXCLUDED.title,
                    content_text = EXCLUDED.content_text,
                    sha256 = EXCLUDED.sha256,
                    retrieved_at = EXCLUDED.retrieved_at
                """
            ),
            {
                "id": sid,
                "project_id": project_id,
                "title": (title or url)[:500],
                "url": url,
                "content_text": content_text,
                "sha256": sha256,
                "now": now,
            },
        )
    return sid


def save_remark(
    database_url: str,
    *,
    effect_key: str,
    remark_id: uuid.UUID,
    revision_id: uuid.UUID,
    capture_id: uuid.UUID | None,
    at_ms: int,
    body_text: str,
    short: str,
    panel: str | None,
) -> dict[str, Any]:
    def _do(conn: Connection) -> dict[str, Any]:
        exists = conn.execute(
            text("SELECT 1 FROM revision WHERE id = :rid"),
            {"rid": revision_id},
        ).scalar_one_or_none()
        if exists is None:
            return {"missing_revision": True}
        conn.execute(
            text(
                """
                INSERT INTO remark (
                    id, revision_id, capture_id, at_ms, text, short, panel, created_at
                )
                VALUES (:id, :rid, :cid, :at_ms, :text, :short, :panel, :now)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": remark_id,
                "rid": revision_id,
                "cid": capture_id,
                "at_ms": max(0, int(at_ms)),
                "text": plain_style(body_text),
                "short": clamp_short_remark(short),
                "panel": panel[:64] if panel else None,
                "now": utcnow(),
            },
        )
        return {"remark_id": str(remark_id)}

    return run_idempotent_effect(database_url, effect_key, _do)
