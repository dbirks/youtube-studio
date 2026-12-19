"""Production intake: the three production job types, their queue, the render
gate and the research-to-production handoff.

- ``start_produce``, ``start_revise`` and ``retry_revision`` outbox rows start
  their durable workflow exactly once. Produce and revise ids derive from the
  revision (the ``start_explore`` pattern); a retry id also carries the outbox
  row id, so every Retry press is its own workflow instead of DBOS returning
  the old result of an earlier retry (which would strand the revision in
  "Queued to try again"). The produce queue is registered on
  the same DBOS instance as the director queues, so a worker restart continues
  unfinished videos of both kinds through DBOS recovery.
- The scene and render stage is gated by a Postgres advisory lock
  (``STUDIO_RENDER_SLOTS``, default 1 video at a time): scripts and narration
  run in parallel, renders do not; a waiting revision says so in its detail,
  and the video that holds the slot shows its stage again as soon as it does.
  The lock lives on a dedicated connection, so a killed worker releases it.
- After 2 minutes (``STUDIO_RENDERER_WAITING_AFTER_S``, default 120) with a
  submitted job that shows no renderer activity at all, the revision detail
  says "Waiting for the renderer"; a job the renderer is working on (staging
  or workspace directory present) is a normal render, however long it takes.
- When research finishes (an ``explore``/``more`` run marked done with
  treatments), one transaction creates the first revision per picked treatment
  (up to 4) plus its ``start_produce`` outbox row, at most once per run. When
  one owner note started several research runs, the handoff waits until every
  sibling ended and then takes up to 4 treatments across the finished ones
  (round-robin in run creation order, near-duplicate titles dropped), so one
  note never queues more than four new videos.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

import psycopg
from dbos import DBOS
from sqlalchemy import text
from sqlalchemy.engine import Connection

from studio.director.config import DEFAULT_DBOS_SCHEMA, load_runtime_config, sync_dsn
from studio.director.db import (
    append_event_sync,
    det_uuid,
    get_sync_engine,
    run_idempotent_effect,
    utcnow,
)
from studio.director.explore_steps import candidate_slots, get_runtime_settings
from studio.director.policy import plain_style
from studio.production.creative import retry_revision, start_produce, start_revise
from studio.production.creative.config import creative_settings

logger = logging.getLogger("studio.director.production_intake")

PRODUCE_QUEUE_NAME = "director_produce"
PRODUCTION_JOB_TYPES = ("start_produce", "start_revise", "retry_revision")
PRODUCTION_WORKFLOW_PREFIXES = ("produce-", "revise-", "retry-")

#: Advisory-lock key space for the scene/render slot (one key per slot).
_RENDER_SLOT_LOCK_KEY = 0x5354554452454E44  # "STUDREND"
_SLOT_POLL_S = 1.0
_DETAIL_UPDATE_S = 10.0
_RENDER_WATCH_INTERVAL_S = 5.0


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _env_int(name: str, default: int, *, low: int, high: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    return max(low, min(value, high))


def render_slot_limit() -> int:
    """At most this many videos in the scene and render stage at a time."""
    return _env_int("STUDIO_RENDER_SLOTS", 1, low=1, high=8)


def renderer_waiting_after_s() -> float:
    """Seconds without a renderer answer before the revision says it waits."""
    return _env_float("STUDIO_RENDERER_WAITING_AFTER_S", 120.0)


def _database_url() -> str:
    return str(creative_settings().database_url)


# --- queue registration (same DBOS instance as the director) ---------------


def _produce_concurrency() -> int:
    _, limits = load_runtime_config(get_runtime_settings())
    return max(2, limits.max_concurrent_tasks)


def register_production_queues() -> None:
    """Register the produce queue (sync) and install the render gate."""
    DBOS.register_queue(
        PRODUCE_QUEUE_NAME,
        global_concurrency=_produce_concurrency(),
        polling_interval_sec=0.05,
    )
    install_render_gate(render_slot_limit())


async def register_production_queues_async() -> None:
    """Register the produce queue (async) and install the render gate."""
    await DBOS.register_queue_async(
        PRODUCE_QUEUE_NAME,
        global_concurrency=_produce_concurrency(),
        polling_interval_sec=0.05,
    )
    install_render_gate(render_slot_limit())


def retrieve_produce_queue() -> Any:
    queue = DBOS.retrieve_queue(PRODUCE_QUEUE_NAME)
    if queue is None:
        raise RuntimeError("director_produce queue was not registered")
    return queue


# --- job dispatch (called from the director intake claim transaction) ------


def production_workflow_id(
    job_type: str, target_id: uuid.UUID, run_id: uuid.UUID | None, payload: dict, outbox_id: str
) -> str:
    """Stable workflow id for one production job.

    ``start_revise`` creates a new revision whose id is deterministic from the
    base revision, run and note; the id must match the one the workflow itself
    computes, so restarts and retries deduplicate correctly.

    ``retry_revision`` carries the outbox row id as a suffix: every Retry
    press writes a new row, so a second retry is a new workflow instead of
    DBOS handing back the first retry's stored result (which left the revision
    "Queued to try again" forever). The row id is stable across worker
    restarts, like the retry-task/stop-task ids in intake.
    """
    revision_id = str(payload.get("revision_id") or target_id)
    if job_type == "start_produce":
        return f"produce-{revision_id}"
    if job_type == "start_revise":
        from studio.production.creative.workflows_revise import revise_revision_id

        note = payload.get("note")
        run_id_str = str(run_id) if run_id else None
        new_id = revise_revision_id(revision_id, run_id_str, str(note) if note else None)
        return f"revise-{new_id}"
    return f"retry-{revision_id}-{_retry_outbox_suffix(outbox_id)}"


def _retry_outbox_suffix(outbox_id: str) -> str:
    """The per-Retry-press part of a retry workflow id (the outbox row id)."""
    try:
        return uuid.UUID(outbox_id).hex[:12]
    except ValueError:  # pragma: no cover - job_outbox.id is always a UUID
        return "".join(ch for ch in outbox_id if ch.isalnum())[:12] or "0"


#: DBOS system schema of the running worker; :func:`set_dbos_schema` lets the
#: worker register it at launch so stop can find retry workflows by id prefix.
_DBOS_SCHEMA: str = DEFAULT_DBOS_SCHEMA

_SCHEMA_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def set_dbos_schema(schema: str) -> None:
    """Remember the DBOS system schema of the running worker (see above)."""
    global _DBOS_SCHEMA
    if schema.strip():
        _DBOS_SCHEMA = schema.strip()


def _retry_workflow_ids(database_url: str, revision_id: str) -> list[str]:
    """Every durable workflow id of one revision's retry workflows.

    Retry ids carry the per-press outbox suffix (``retry-{revision_id}-…``),
    so a stop cannot use a single exact id: it finds all retry rows of the
    revision in the DBOS system tables (including a legacy bare
    ``retry-{revision_id}`` from before the suffix existed). Falls back to
    the bare id when the system schema is unknown or unreachable.
    """
    base = f"retry-{revision_id}"
    schema = os.environ.get("STUDIO_DBOS_SCHEMA", "").strip() or _DBOS_SCHEMA
    if not _SCHEMA_NAME_RE.match(schema):
        return [base]
    try:
        eng = get_sync_engine(database_url)
        with eng.connect() as conn:
            rows = conn.execute(
                text(
                    f"SELECT workflow_uuid FROM {schema}.workflow_status "
                    "WHERE workflow_uuid = :base OR workflow_uuid LIKE :pattern"
                ),
                {"base": base, "pattern": base + "-%"},
            ).scalars()
            found = [str(row) for row in rows]
    except Exception:  # noqa: BLE001 - unknown schema: keep the legacy behaviour
        return [base]
    return found or [base]


def enqueue_production_job(
    queue: Any,
    job_type: str,
    target_id: uuid.UUID,
    run_id: uuid.UUID | None,
    payload: dict,
    outbox_id: str,
) -> None:
    """Enqueue the durable workflow for one well-formed production row.

    The intake claim SQL only hands rows through that carry the ids this needs
    (``revision_id``, and ``candidate_id`` for produce), so malformed rows
    never reach here and stay pending instead of blocking the queue.
    """
    revision_id = str(payload.get("revision_id") or target_id)
    run_id_str = str(run_id) if run_id else None
    project_id = str(payload.get("project_id") or target_id)
    if job_type == "start_produce":
        queue.enqueue(
            start_produce,
            project_id,
            str(payload["candidate_id"]),
            revision_id,
            run_id_str,
            outbox_id,
        )
    elif job_type == "start_revise":
        note = payload.get("note")
        queue.enqueue(
            start_revise,
            project_id,
            revision_id,
            run_id_str,
            str(note) if note else None,
            outbox_id,
        )
    else:
        queue.enqueue(retry_revision, revision_id, outbox_id)


# --- scene/render gate ------------------------------------------------------

_GATE_INSTALLED = False


def install_render_gate(limit: int) -> None:
    """Wrap the production render entry so at most *limit* renders run at once.

    The gate holds one Postgres advisory lock per slot on a dedicated
    connection: a killed worker's connection dies and the lock is released
    automatically, so a slot can never leak.
    """
    global _GATE_INSTALLED
    if _GATE_INSTALLED:
        return
    from studio.production.creative import common_steps

    real_render = getattr(common_steps, "render", None)
    if real_render is None:
        raise RuntimeError(
            "the production render entry is missing; the render gate cannot "
            "be installed (production/creative changed shape)"
        )
    common_steps.render = _make_gated_render(limit, real_render)
    _GATE_INSTALLED = True


def _revision_id_from_workflow() -> str | None:
    try:
        wfid = DBOS.workflow_id
    except Exception:  # noqa: BLE001 - outside a workflow there is no id
        return None
    if not wfid:
        return None
    for prefix in PRODUCTION_WORKFLOW_PREFIXES:
        if not str(wfid).startswith(prefix):
            continue
        rest = str(wfid)[len(prefix) :]
        if prefix == "retry-" and rest:
            # Retry ids carry the per-press outbox suffix: retry-{uuid}-{hex}.
            head, sep, _suffix = rest.rpartition("-")
            if sep:
                try:
                    uuid.UUID(head)
                except ValueError:
                    pass
                else:
                    rest = head
        return rest or None
    return None


def _set_revision_detail(revision_id: str | None, detail: str) -> None:
    """Detail-only update for a revision still in flight (never a ready/failed one)."""
    if not revision_id:
        return
    try:
        rid = uuid.UUID(revision_id)
    except ValueError:
        return
    eng = get_sync_engine(_database_url())
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE revision SET detail = :detail, updated_at = :now "
                "WHERE id = :rid AND state NOT IN ('ready', 'failed')"
            ),
            {"detail": plain_style(detail, max_len=500), "now": utcnow(), "rid": rid},
        )


def _gate_log(event: str, revision_id: str | None, **extra: Any) -> None:
    """Optional append-only audit line (STUDIO_PRODUCTION_GATE_LOG); a no-op
    in production."""
    path = os.environ.get("STUDIO_PRODUCTION_GATE_LOG", "").strip()
    if not path:
        return
    entry = {"event": event, "revision_id": revision_id, "ts": time.time(), **extra}
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def _try_lock_on_conn(conn: Any, key: int) -> bool:
    return bool(conn.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()[0])


#: The detail a revision gets while it waits for a render slot; the video that
#: holds the slot must never keep this text (it is no longer waiting).
_SLOT_WAITING_PREFIX = "Waiting for a render slot"


def _revision_state_and_detail(revision_id: str | None) -> tuple[str, str] | None:
    """(state, detail) of one revision, or None when it cannot be read."""
    if not revision_id:
        return None
    try:
        rid = uuid.UUID(revision_id)
        eng = get_sync_engine(_database_url())
        with eng.connect() as conn:
            row = conn.execute(
                text("SELECT state, detail FROM revision WHERE id = :rid"), {"rid": rid}
            ).first()
    except Exception:  # noqa: BLE001 - a status read never breaks the gate
        return None
    if row is None:
        return None
    return str(row[0]), str(row[1] or "")


def _restore_stage_detail(revision_id: str | None, before: tuple[str, str] | None) -> None:
    """Put the pre-wait stage detail back once the video holds the slot.

    The waiting text may still sit on the revision (written by this same wait
    loop): the video now holds the slot and renders, so it must say what it is
    doing again, not that it waits for a slot it already has.
    """
    if not revision_id or before is None:
        return
    state, detail = before
    if state in ("ready", "failed"):
        return
    current = _revision_state_and_detail(revision_id)
    if current is None or current[0] in ("ready", "failed"):
        return
    if current[1].startswith(_SLOT_WAITING_PREFIX) and current[1] != detail:
        _set_revision_detail(revision_id, detail)


async def _acquire_render_slot(revision_id: str | None, limit: int) -> tuple[Any, int]:
    """Hold one advisory lock until released; waiting revisions say so.

    Only a video still waiting writes "Waiting for a render slot"; the moment
    it holds the slot, its stage detail is put back (:func:`_restore_stage_detail`).

    Returns the dedicated connection holding the lock; the caller must pass it
    to :func:`_release_render_slot`. The connection dies with the process, so a
    killed worker can never leak a slot.
    """
    dsn = sync_dsn(_database_url())
    last_detail = 0.0
    # The stage detail the video carried before waiting started: the holder
    # shows what it is doing, never the waiting text.
    before_waiting = _revision_state_and_detail(revision_id)
    while True:
        for key in range(_RENDER_SLOT_LOCK_KEY, _RENDER_SLOT_LOCK_KEY + limit):
            conn = psycopg.connect(dsn, autocommit=True)
            try:
                held = await asyncio.to_thread(_try_lock_on_conn, conn, key)
            except psycopg.Error as exc:
                await asyncio.to_thread(conn.close)
                raise RuntimeError(f"the render gate cannot reach the database: {exc}") from exc
            if held:
                _restore_stage_detail(revision_id, before_waiting)
                _gate_log("slot_acquired", revision_id, key=key)
                return conn, key
            await asyncio.to_thread(conn.close)
        if time.monotonic() - last_detail >= _DETAIL_UPDATE_S:
            last_detail = time.monotonic()
            _set_revision_detail(
                revision_id,
                f"{_SLOT_WAITING_PREFIX}: at most {limit} video "
                "at a time in the scene and render stages",
            )
            _gate_log("slot_waiting", revision_id, limit=limit)
        await asyncio.sleep(_SLOT_POLL_S)


async def _release_render_slot(conn: Any, key: int, revision_id: str | None) -> None:
    def _unlock() -> None:
        try:
            conn.execute("SELECT pg_advisory_unlock(%s)", (key,))
        finally:
            conn.close()

    await asyncio.to_thread(_unlock)
    _gate_log("slot_released", revision_id, key=key)


def _spool_unanswered_jobs(spool: str | Path) -> list[str]:
    """Ids of jobs in the spool's in/ without an out/<id>/result.json yet."""
    spool = Path(spool)
    in_dir = spool / "in"
    if not in_dir.is_dir():
        return []
    pending: list[str] = []
    for entry in in_dir.iterdir():
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if not (spool / "out" / entry.name / "result.json").exists():
            pending.append(entry.name)
    return pending


def _renderer_worked_on(spool: str | Path, job_id: str) -> bool:
    """True while the renderer has the job.

    The renderer works on a job inside a hidden staging directory
    (``out/.tmp-<job>-...``) and a ``.work/<job>-...`` workspace for the whole
    sandbox run (docs/contracts/renderer.md), so either existing means the job
    was picked up and is being rendered - however long that takes.
    """
    spool = Path(spool)
    out_dir = spool / "out"
    try:
        if out_dir.is_dir():
            for entry in out_dir.iterdir():
                if entry.name.startswith(f".tmp-{job_id}-"):
                    return True
        work_dir = spool / ".work"
        if work_dir.is_dir():
            for entry in work_dir.iterdir():
                if entry.name.startswith(f"{job_id}-"):
                    return True
    except OSError:
        return False
    return False


def _job_mode(spool: str | Path, job_id: str) -> str:
    """The job's mode ("preview"/"final") from its job.json, or ""."""
    try:
        raw = (Path(spool) / "in" / job_id / "job.json").read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return ""
    return str(data.get("mode") or "") if isinstance(data, dict) else ""


async def _watch_renderer(spool: str | Path, revision_id: str | None) -> None:
    """Say what the renderer is doing while this video holds the render slot.

    "Waiting for the renderer" only when a submitted job shows no renderer
    activity at all (no staging or workspace directory): a normal final render
    can take minutes, and during it the revision says "Rendering the final
    video" (or keeps its stage's own detail for previews).
    """
    waiting_after = renderer_waiting_after_s()
    started = time.monotonic()
    reported = False
    while not reported:
        await asyncio.sleep(_RENDER_WATCH_INTERVAL_S)
        if time.monotonic() - started < waiting_after:
            continue
        try:
            pending = await asyncio.to_thread(_spool_unanswered_jobs, spool)
        except OSError:
            pending = []
        if not pending:
            reported = True
            continue
        active = [job for job in pending if _renderer_worked_on(spool, job)]
        if active:
            # The renderer picked the job up: it is rendering, not answering
            # silence. A final render says so; a preview keeps the stage text.
            if any(_job_mode(spool, job) == "final" for job in active):
                _set_revision_detail(revision_id, "Rendering the final video")
            reported = True
            continue
        reported = True
        _gate_log("renderer_waiting", revision_id, waited_s=round(waiting_after, 1))
        _set_revision_detail(
            revision_id,
            "Waiting for the renderer: the render job was submitted but no renderer has answered",
        )


def _make_gated_render(limit: int, real_render: Any) -> Any:
    # The gate is per video, not per render call: the scene build renders
    # several lines of one video in parallel, and they share the single slot
    # their video holds. The first render of a video takes the slot and runs
    # the renderer-waiting watcher; concurrent renders of the same video ride
    # along, and the slot is released when the last one finishes.
    active: dict[str, int] = {}
    held: dict[str, tuple[Any, int, asyncio.Task[None] | None]] = {}

    async def gated_render(job: Any, mode: str, *args: Any, **kwargs: Any) -> Any:
        revision_id = _revision_id_from_workflow()
        spool = kwargs.get("spool")
        gate_key = revision_id or ""
        active[gate_key] = active.get(gate_key, 0) + 1
        try:
            if active[gate_key] == 1:
                conn, slot_key = await _acquire_render_slot(revision_id, limit)
                watcher: asyncio.Task[None] | None = None
                if spool is not None and renderer_waiting_after_s() > 0:
                    watcher = asyncio.create_task(_watch_renderer(spool, revision_id))
                held[gate_key] = (conn, slot_key, watcher)
            return await real_render(job, mode, *args, **kwargs)
        finally:
            active[gate_key] -= 1
            if active[gate_key] <= 0:
                active.pop(gate_key, None)
                state = held.pop(gate_key, None)
                if state is not None:
                    conn, slot_key, watcher = state
                    if watcher is not None:
                        watcher.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await watcher
                    await _release_render_slot(conn, slot_key, revision_id)

    return gated_render


# --- research handoff -------------------------------------------------------

MAX_TREATMENTS = 4  # contract: research writes up to 4 treatments

#: Project status lines around the research handoff.
READY_LINE = "Research brief and four treatments ready"
WAITING_LINE = "Waiting for the other research on this note"
PRODUCING_LINE = "Producing the videos from the research treatments"


def _default_voice(conn: Connection) -> dict[str, str]:
    row = conn.execute(text("SELECT data FROM setting WHERE section = 'voices'")).first()
    data = dict(row[0]) if row and isinstance(row[0], dict) else {}
    settings = get_runtime_settings()
    model = str(data.get("default_model") or "") or settings.tts_model
    voice = str(data.get("default_voice") or "") or settings.tts_voice
    return {"model": model, "voice": voice}


def _load_mental_object(conn: Connection, project_id: uuid.UUID) -> dict[str, Any]:
    row = conn.execute(
        text(
            "SELECT content FROM artifact WHERE kind = 'mental_object' "
            "AND project_id = :pid ORDER BY created_at DESC LIMIT 1"
        ),
        {"pid": project_id},
    ).first()
    return dict(row[0]) if row and isinstance(row[0], dict) else {}


def _treatments_for_run(
    conn: Connection,
    run_id: uuid.UUID,
    project_id: uuid.UUID,
    *,
    allow_project_fallback: bool = True,
) -> list[dict[str, Any]]:
    row = conn.execute(
        text(
            "SELECT content FROM artifact WHERE kind = 'treatments' AND run_id = :rid "
            "ORDER BY created_at DESC LIMIT 1"
        ),
        {"rid": run_id},
    ).first()
    if row is None and allow_project_fallback:
        row = conn.execute(
            text(
                "SELECT content FROM artifact WHERE kind = 'treatments' "
                "AND project_id = :pid ORDER BY created_at DESC LIMIT 1"
            ),
            {"pid": project_id},
        ).first()
    if row is None or not isinstance(row[0], dict):
        return []
    treatments = row[0].get("treatments") or []
    return [t for t in treatments[:MAX_TREATMENTS] if isinstance(t, dict)]


def _candidate_idea(treatment: dict[str, Any]) -> str:
    return (
        f"Mental model: {treatment.get('mental_model', '')}\n"
        f"Spatial representation: {treatment.get('spatial_representation', '')}\n"
        f"What moves and why: {treatment.get('what_moves_and_why', '')}\n"
        f"Where it breaks: {treatment.get('where_it_breaks', '')}\n"
        f"Viewer can predict: {treatment.get('viewer_can_predict', '')}"
    )


def _norm_note(note: str | None) -> str:
    return " ".join((note or "").split()).casefold()


def _note_group(
    conn: Connection, run_row: dict[str, Any], project_id: uuid.UUID
) -> list[dict[str, Any]]:
    """The research runs of one owner note, in run creation order.

    Two runs belong to the same note when they carry the same note text
    (triage copies the item's goal/quote onto every run it starts) or when
    the same triage message started them: the triage effect keys
    (``triage:addition:<message>:<idx>`` and friends) carry the message id
    and their stored results carry the run ids (``triage_steps.py``).
    """
    rows = (
        conn.execute(
            text(
                "SELECT id, state, note, created_at FROM run "
                "WHERE project_id = :pid AND kind IN ('explore', 'more') "
                "ORDER BY created_at, id"
            ),
            {"pid": project_id},
        )
        .mappings()
        .all()
    )
    members = {str(r["id"]): dict(r) for r in rows}
    if str(run_row["id"]) not in members:
        members[str(run_row["id"])] = dict(run_row)
    wanted = {str(run_row["id"])}
    note_key = _norm_note(run_row.get("note"))
    if note_key:
        for rid, member in members.items():
            if _norm_note(member.get("note")) == note_key:
                wanted.add(rid)
    effect_rows = (
        conn.execute(
            text(
                "SELECT key, result FROM director_effect "
                "WHERE key ~ '^triage:(new_project|fallback_project|addition):'"
            )
        )
        .mappings()
        .all()
    )
    message_ids: set[str] = set()
    for effect_row in effect_rows:
        result = effect_row["result"]
        if not isinstance(result, dict):
            continue
        if str(result.get("run_id") or "") == str(run_row["id"]):
            parts = str(effect_row["key"]).split(":")
            if len(parts) == 4:
                message_ids.add(parts[2])
    if message_ids:
        for effect_row in effect_rows:
            parts = str(effect_row["key"]).split(":")
            if len(parts) != 4 or parts[2] not in message_ids:
                continue
            result = effect_row["result"]
            if isinstance(result, dict) and str(result.get("run_id") or "") in members:
                wanted.add(str(result["run_id"]))
    return [
        members[rid]
        for rid in sorted(wanted, key=lambda r: (members[r]["created_at"], str(members[r]["id"])))
    ]


def _group_has_active(group: list[dict[str, Any]]) -> bool:
    return any(member["state"] in ("queued", "running") for member in group)


def _stored_candidate_slots(
    conn: Connection, *, project_id: uuid.UUID, run_id: uuid.UUID, count: int
) -> list[tuple[uuid.UUID, int]]:
    """The candidate slots of a research run, in treatment order.

    The persist step stores the ids it wrote (``candidates:<run>`` effect
    result); they are used when they agree with the deterministic scheme.
    A result that disagrees is from the collision bug (later runs stored the
    legacy project+position ids) or incomplete, so the deterministic scheme
    is recomputed instead - which gives the first research run its legacy
    ids and every later run run-scoped ids.
    """
    computed = candidate_slots(conn, project_id=project_id, run_id=run_id, count=count)
    row = conn.execute(
        text("SELECT result FROM director_effect WHERE key = :k"),
        {"k": f"candidates:{run_id}"},
    ).first()
    result = dict(row[0]) if row and isinstance(row[0], dict) else {}
    ids = [str(i) for i in (result.get("candidate_ids") or [])]
    positions: list[Any] = list(result.get("positions") or [])
    if count == 0 or len(ids) != count:
        return computed
    try:
        stored = [uuid.UUID(i) for i in ids]
    except ValueError:
        return computed
    if stored != [cid for cid, _ in computed]:
        return computed
    slots: list[tuple[uuid.UUID, int]] = []
    for pos, (cid, default_position) in enumerate(computed):
        position = positions[pos] if pos < len(positions) else None
        if position is None:
            position = conn.execute(
                text("SELECT position FROM candidate WHERE id = :cid"),
                {"cid": cid},
            ).scalar_one_or_none()
        slots.append((cid, int(position) if position is not None else default_position))
    return slots


def _title_key(treatment: dict[str, Any]) -> str:
    """Near-duplicate test for treatment titles: same words, any case or spacing."""
    title = " ".join(str(treatment.get("title") or "").split()).casefold()
    return re.sub(r"[^\w\s]", "", title).strip()


def _pick_group_treatments(
    conn: Connection, group: list[dict[str, Any]], project_id: uuid.UUID
) -> list[dict[str, Any]]:
    """Up to MAX_TREATMENTS treatments across the finished siblings of one note.

    Round-robin in run creation order, dropping near-duplicate titles, so
    several runs started by one note never queue more than four new videos.
    Deterministic, no model call: the same group always picks the same
    treatments. A single-run group keeps the legacy fallback to the project's
    newest treatments artifact; siblings never borrow each other's.
    """
    single = len(group) == 1
    # str(run id) -> [run id, treatments, next index]; insertion order is the
    # group order (run creation order), which the round-robin follows.
    runs_data: dict[str, list[Any]] = {}
    for run_row in group:
        if run_row["state"] != "done":
            continue
        rid = uuid.UUID(str(run_row["id"]))
        treatments = _treatments_for_run(conn, rid, project_id, allow_project_fallback=single)
        if treatments:
            runs_data[str(rid)] = [rid, treatments, 0]
    slots_by_run = {
        key: _stored_candidate_slots(
            conn, project_id=project_id, run_id=entry[0], count=len(entry[1])
        )
        for key, entry in runs_data.items()
    }
    picks: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    while len(picks) < MAX_TREATMENTS:
        progressed = False
        for key, entry in runs_data.items():
            rid, treatments, idx = entry
            if idx >= len(treatments) or len(picks) >= MAX_TREATMENTS:
                continue
            progressed = True
            entry[2] = idx + 1
            treatment = treatments[idx]
            key_title = _title_key(treatment)
            if not key_title or key_title in seen_titles:
                continue
            seen_titles.add(key_title)
            candidate_id, position = slots_by_run[key][idx]
            picks.append(
                {
                    "run_id": rid,
                    "candidate_id": candidate_id,
                    "position": position,
                    "treatment": treatment,
                }
            )
        if not progressed:
            break
    return picks


def _handoff_run(conn: Connection, run_id: uuid.UUID, project_id: uuid.UUID) -> dict[str, Any]:
    """One transaction: the note's new videos and their start_produce outbox rows.

    Candidates belong to the research run that wrote them, so a second note
    adds new candidates instead of renaming the first round's; a candidate
    that already has a revision is never produced again. When one note
    started several research runs, the picks are taken across all finished
    siblings (round-robin, at most MAX_TREATMENTS new videos).
    """
    run_row = (
        conn.execute(
            text("SELECT id, state, note, created_at FROM run WHERE id = :id"), {"id": run_id}
        )
        .mappings()
        .first()
    )
    if run_row is None:
        return {"created": 0, "run_id": str(run_id), "project_id": str(project_id)}
    group = _note_group(conn, dict(run_row), project_id)
    picks = _pick_group_treatments(conn, group, project_id)
    mental_object = _load_mental_object(conn, project_id)
    voice = _default_voice(conn)
    now = utcnow()
    created = 0
    for pick in picks:
        treatment = pick["treatment"]
        candidate_id = pick["candidate_id"]
        position = pick["position"]
        title = plain_style(str(treatment.get("title") or f"Candidate {position + 1}"), max_len=250)
        conn.execute(
            text(
                """
                INSERT INTO candidate (
                    id, project_id, title, idea, position, created_at, updated_at
                )
                VALUES (:id, :pid, :title, :idea, :pos, :now, :now)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": candidate_id,
                "pid": project_id,
                "title": title,
                "idea": plain_style(_candidate_idea(treatment), max_len=4000),
                "pos": position,
                "now": now,
            },
        )
        has_revision = conn.execute(
            text("SELECT 1 FROM revision WHERE candidate_id = :cid LIMIT 1"),
            {"cid": candidate_id},
        ).first()
        if has_revision is not None:
            continue
        revision_id = det_uuid(f"produce-rev:{candidate_id}:1")
        inserted = conn.execute(
            text(
                """
                INSERT INTO revision (
                    id, candidate_id, project_id, number, parent_ids, branch, state,
                    progress, detail, title, mental_object, voice, guidance_version_id,
                    created_at, updated_at
                )
                VALUES (
                    :id, :cid, :pid, 1, '[]'::jsonb, false, 'queued',
                    0.0, 'Queued for production', :title, CAST(:mo AS jsonb),
                    CAST(:voice AS jsonb),
                    (SELECT id FROM guidance_version ORDER BY version DESC LIMIT 1),
                    :now, :now
                )
                ON CONFLICT (id) DO NOTHING
                RETURNING id
                """
            ),
            {
                "id": revision_id,
                "cid": candidate_id,
                "pid": project_id,
                "title": title,
                "mo": json.dumps(mental_object),
                "voice": json.dumps(voice),
                "now": now,
            },
        ).scalar_one_or_none()
        if inserted is None:
            continue
        created += 1
        append_event_sync(conn, "revision.updated", project_id, revision_id)
        produce_run_id = det_uuid(f"produce-run:{revision_id}")
        conn.execute(
            text(
                """
                INSERT INTO run (
                    id, project_id, kind, state, note, workflow_id, created_at, updated_at
                )
                VALUES (:id, :pid, 'produce', 'queued', :note, NULL, :now, :now)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": produce_run_id,
                "pid": project_id,
                "note": plain_style(f"Produce '{title}'", max_len=2000),
                "now": now,
            },
        )
        payload = {
            "project_id": str(project_id),
            "candidate_id": str(candidate_id),
            "revision_id": str(revision_id),
        }
        conn.execute(
            text(
                """
                INSERT INTO job_outbox (id, job_type, target_id, run_id, payload, state)
                VALUES (:id, 'start_produce', :tid, :rid, CAST(:payload AS jsonb), 'pending')
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": det_uuid(f"produce-job:{revision_id}"),
                "tid": revision_id,
                "rid": produce_run_id,
                "payload": json.dumps(payload),
            },
        )
    if created:
        conn.execute(
            text(
                "UPDATE project SET state = 'producing', "
                "status_line = :line, updated_at = :now WHERE id = :pid"
            ),
            {
                "line": PRODUCING_LINE,
                "now": now,
                "pid": project_id,
            },
        )
    else:
        row = conn.execute(
            text("SELECT status_line FROM project WHERE id = :pid"), {"pid": project_id}
        ).first()
        if row is not None and str(row[0] or "") == WAITING_LINE:
            # Nothing new to make (this note's videos are already queued):
            # the project reads as ready again, not as waiting.
            conn.execute(
                text(
                    "UPDATE project SET state = 'idle', "
                    "status_line = :line, updated_at = :now WHERE id = :pid"
                ),
                {
                    "line": READY_LINE,
                    "now": now,
                    "pid": project_id,
                },
            )
    return {"created": created, "run_id": str(run_id), "project_id": str(project_id)}


def _mark_waiting_if_ready(conn: Connection, project_id: uuid.UUID) -> None:
    """One plain line while the note's other research runs are still going.

    Only the research-ready line is replaced, so newer work (another note,
    a failure, production) is never overwritten by a waiting marker.
    """
    proj = conn.execute(
        text("SELECT state, status_line FROM project WHERE id = :pid"), {"pid": project_id}
    ).first()
    if proj is None:
        return
    state, line = str(proj[0] or ""), str(proj[1] or "")
    if line == WAITING_LINE or line != READY_LINE or state not in ("idle", "researching"):
        return
    conn.execute(
        text("UPDATE project SET status_line = :line, updated_at = :now WHERE id = :pid"),
        {"line": WAITING_LINE, "now": utcnow(), "pid": project_id},
    )
    append_event_sync(conn, "project.updated", project_id, project_id)


def sweep_research_handoffs(database_url: str) -> int:
    """Queue the first videos of every finished research run that has none yet.

    A run is handed off at most once (a ``director_effect`` row plus
    deterministic ids), in one transaction per run: candidate, first revision,
    produce run and start_produce outbox row together. When the run's note
    started several research runs, the handoff waits until all of them ended
    and then takes up to MAX_TREATMENTS treatments across the finished ones;
    while a sibling still runs, the project says it is waiting for the other
    research on this note.
    """
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT r.id, r.project_id, r.note FROM run r "
                    "WHERE r.kind IN ('explore', 'more') AND r.state = 'done' "
                    "AND NOT EXISTS (SELECT 1 FROM director_effect de "
                    "WHERE de.key = 'produce_handoff:' || r.id::text) "
                    "ORDER BY r.created_at"
                )
            )
            .mappings()
            .all()
        )
    handed_off = 0
    for row in rows:
        run_id = row["id"]
        project_id = row["project_id"]
        try:
            with eng.begin() as conn:
                group = _note_group(conn, dict(row), project_id)
                if _group_has_active(group):
                    _mark_waiting_if_ready(conn, project_id)
                    continue
            result = run_idempotent_effect(
                database_url,
                f"produce_handoff:{run_id}",
                lambda conn, _run_id=run_id, _project_id=project_id: _handoff_run(
                    conn, _run_id, _project_id
                ),
            )
        except Exception as exc:  # noqa: BLE001 - one bad run never stops the rest
            logger.warning("research handoff for run %s failed: %s", run_id, exc)
            continue
        if result.get("created"):
            handed_off += 1
            logger.info("research handoff: run %s queued %s revision(s)", run_id, result["created"])
    return handed_off


async def run_research_handoff_loop(
    settings: Any, stop_event: asyncio.Event, *, interval_s: float = 1.0
) -> None:
    """Background sweep that turns finished research into queued videos."""
    while not stop_event.is_set():
        try:
            await asyncio.to_thread(sweep_research_handoffs, str(settings.database_url))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the worker keeps running
            logger.warning("research handoff sweep failed: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_s)
        except TimeoutError:
            pass


# --- stop -------------------------------------------------------------------


def _cancel_pending_production_jobs(database_url: str, revision_id: str) -> int:
    """Pull the pending produce/retry rows of one revision so they never start.

    A stop that arrives while the video is still queued must keep a job that
    has not started from ever starting; rows already dispatched are handled by
    cancelling their durable workflow instead.
    """
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        result = conn.execute(
            text(
                "UPDATE job_outbox SET state = 'failed' "
                "WHERE state = 'pending' AND target_id = :rid "
                "AND job_type IN ('start_produce', 'start_revise', 'retry_revision')"
            ),
            {"rid": uuid.UUID(revision_id)},
        )
        return int(result.rowcount or 0)


@DBOS.workflow()
async def stop_revision_workflow(revision_id_str: str, outbox_id_str: str | None = None) -> str:
    """Worker-side stop: cancel the durable production workflow of one revision.

    Durable like the other jobs, so a worker restart between the owner's
    request and the cancel still settles the stop; pending start/retry rows of
    the revision are pulled first so a queued video never starts.
    """
    from studio.director.db_ops import mark_outbox_state

    database_url = str(get_runtime_settings().database_url)
    stopped_pending = await asyncio.to_thread(
        _cancel_pending_production_jobs, database_url, revision_id_str
    )
    result = await stop_production_revision(database_url, revision_id_str)
    result["pending_jobs_cancelled"] = stopped_pending
    await asyncio.to_thread(mark_outbox_state, database_url, outbox_id_str, "done")
    return json.dumps(result)


async def stop_production_revision(database_url: str, revision_id: str) -> dict[str, Any]:
    """Stop the running workflow of one revision within seconds.

    Cancels the durable workflow (every creative step is preemptible, so a
    running model or render call stops within about a second), keeps all saved
    checkpoints and partial artifacts, and marks the revision failed with a
    plain reason so the retry endpoint continues from the saved work.
    """
    from studio.production.creative.db import fail_revision

    cancelled: list[str] = []
    for prefix in PRODUCTION_WORKFLOW_PREFIXES:
        if prefix == "retry-":
            # Retry workflows carry the per-press outbox suffix, so a stop
            # must find every retry workflow of the revision, not one exact id.
            candidates = _retry_workflow_ids(database_url, revision_id)
        else:
            candidates = [f"{prefix}{revision_id}"]
        for wfid in candidates:
            try:
                await DBOS.cancel_workflow_async(wfid, cancel_children=True)
                cancelled.append(wfid)
            except Exception:  # noqa: BLE001 - not running, finished, or unknown
                pass
    settled = False
    if cancelled:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                handle = await DBOS.retrieve_workflow_async(cancelled[0])
                status = str((await handle.get_status()).status)
            except Exception:  # noqa: BLE001 - gone counts as settled
                settled = True
                break
            if status not in ("PENDING", "STARTED", "ENQUEUED", "DELAYED"):
                settled = True
                break
            await asyncio.sleep(0.25)
    await asyncio.to_thread(
        fail_revision,
        database_url,
        uuid.UUID(revision_id),
        error="Stopped by owner",
        detail="Stopped. What was finished is kept; you can continue it.",
    )
    return {"revision_id": revision_id, "cancelled": cancelled, "settled": settled}
