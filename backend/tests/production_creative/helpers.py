"""Database seeding, worker/renderer subprocess helpers and polling for offline tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text

from studio.director.db import get_sync_engine, utcnow

BACKEND = Path(__file__).resolve().parent.parent.parent
WORKER = Path(__file__).resolve().parent / "worker_script.py"
FAKE_RENDERER = Path(__file__).resolve().parent / "fake_renderer.py"

# --- subprocess registry ------------------------------------------------------
#
# Every worker/fake-renderer subprocess started through this module is tracked
# until its test stops it. The autouse fixtures in the offline conftests reap
# whatever is still alive at teardown, so a test that fails mid-way (or a
# fixture that raises before its own finally runs) can never leave a subprocess
# holding database connections and polling the spool.

_LIVE_PROCS: list[subprocess.Popen] = []
_LIVE_LOCK = threading.Lock()


def track_proc(proc: subprocess.Popen) -> subprocess.Popen:
    """Register a spawned subprocess; stop_proc/close_worker/release it again."""
    with _LIVE_LOCK:
        _LIVE_PROCS.append(proc)
    return proc


def release_proc(proc: subprocess.Popen) -> None:
    with _LIVE_LOCK:
        try:
            _LIVE_PROCS.remove(proc)
        except ValueError:
            pass


def live_procs() -> list[subprocess.Popen]:
    with _LIVE_LOCK:
        return list(_LIVE_PROCS)


def reap_leftover_procs() -> list[subprocess.Popen]:
    """Stop every tracked subprocess still running; returns the reaped ones.

    Called from test teardown (the autouse _reap_leftover_subprocesses
    fixtures). Log file handles are closed as well.
    """
    with _LIVE_LOCK:
        procs = list(_LIVE_PROCS)
        _LIVE_PROCS.clear()
    for proc in procs:
        stop_proc(proc)
        fh = getattr(proc, "_creative_log_fh", None)
        if fh is not None:
            try:
                fh.close()
            except OSError:  # pragma: no cover - best-effort teardown
                pass
    return procs


CLAIM_24 = "11111111-1111-1111-1111-111111111111"
CLAIM_264 = "22222222-2222-2222-2222-222222222222"
CLAIM_LAYERS = "33333333-3333-3333-3333-333333333333"
CLAIM_HOST = "44444444-4444-4444-4444-444444444444"
CLAIMS = [
    (
        CLAIM_24,
        "One DeepSeek Engram lookup reads 24 rows: 3 n-gram orders times 8 hash heads.",
        "sourced",
    ),
    (
        CLAIM_264,
        "Each retrieved row is 264 bytes: 256 FP8 values plus 8 scale bytes.",
        "sourced",
    ),
    (
        CLAIM_LAYERS,
        "DeepSeek places Engram tables at layers 1 and 14 and prefetches them from host memory.",
        "measured",
    ),
    (
        CLAIM_HOST,
        "The table footprint scales with row count and width, not transformer layer depth.",
        "assumed",
    ),
]
TREATMENTS = [
    {
        "title": "Stack with side tables",
        "mental_model": "The transformer ladder has a n-gram memory shelf at selected rungs.",
        "spatial_representation": "Vertical stack with side table shelves and row selection.",
        "what_moves_and_why": "A token hash reads rows and moves them into one selected layer.",
        "where_it_breaks": "Hides hash collisions and host transfer distance.",
        "viewer_can_predict": "Which layer gets a side input and how table size scales.",
    },
    {
        "title": "Host-device conveyor",
        "mental_model": "Host RAM feeds an accelerator through a prefetch conveyor.",
        "spatial_representation": "Split screen host warehouse and accelerator chain.",
        "what_moves_and_why": "Addresses queue early and packets stream ahead of compute.",
        "where_it_breaks": "Late addresses expose latency.",
        "viewer_can_predict": "When host prefetch hides transfer time.",
    },
    {
        "title": "Page-table routing",
        "mental_model": "N-gram keys resolve to layer-selected frames.",
        "spatial_representation": "Two page-table panels and a memory pool below.",
        "what_moves_and_why": "Key plus layer selector resolves a frame address.",
        "where_it_breaks": "Blank cells where dimensions are unknown.",
        "viewer_can_predict": "Which frame a layer touches and whether it is resident.",
    },
    {
        "title": "Capacity blocks",
        "mental_model": "Memory is mass, rows times width, not compute depth.",
        "spatial_representation": "Comparison columns of dot arrays and extruded widths.",
        "what_moves_and_why": "Capacity grows with rows or width; offload moves mass.",
        "where_it_breaks": "Rows may be summed across shards.",
        "viewer_can_predict": "Parameter growth per row or width.",
    },
]
MENTAL_OBJECT = {
    "summary": "N-gram conditional memory injects hashed rows from a large table "
    "into selected layers.",
    "mechanism": "Tokens hash into n-gram columns; rows from a host table gate into chosen layers.",
    "picture": "A layer stack with side memory shelves fed by hashed token packets.",
    "maps_to": ["n-gram order -> shard family", "layer id -> injection rung"],
    "breaks_at": [
        "hash collisions distort rows",
        "prefetch hides latency only with early addresses",
    ],
    "viewer_can_predict": [
        "table footprint grows with rows and width",
        "only selected layers read memory",
    ],
}


def seed_base(
    database_url: str,
    *,
    project_title: str = "N-gram lookup explainer",
    candidate_title: str = "Stack with side tables",
    position: int = 0,
) -> dict[str, Any]:
    """Seed project, one candidate, claims, mental object, treatments and revision."""
    eng = get_sync_engine(database_url)
    project_id = uuid.uuid4()
    candidate_id = uuid.uuid4()
    revision_id = uuid.uuid4()
    now = utcnow()
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, "
                "created_at, updated_at) VALUES (:id, :slug, :title, :goal, 'producing', "
                "'Producing candidate', :now, :now)"
            ),
            {
                "id": project_id,
                "slug": f"creative-{project_id.hex[:8]}",
                "title": project_title,
                "goal": "Explain how n-gram lookup tables feed selected layers.",
                "now": now,
            },
        )
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position, created_at, "
                "updated_at) VALUES (:id, :pid, :title, :idea, :pos, :now, :now)"
            ),
            {
                "id": candidate_id,
                "pid": project_id,
                "title": candidate_title,
                "idea": "Mental model: vertical stack with side tables.",
                "pos": position,
                "now": now,
            },
        )
        conn.execute(
            text(
                "INSERT INTO artifact (id, project_id, kind, title, mime_type, content, "
                "search_text, created_at) VALUES (:id, :pid, 'mental_object', 'Mental object', "
                "'application/json', CAST(:content AS jsonb), 'mental object', :now)"
            ),
            {
                "id": uuid.uuid4(),
                "pid": project_id,
                "content": json.dumps(MENTAL_OBJECT),
                "now": now,
            },
        )
        conn.execute(
            text(
                "INSERT INTO artifact (id, project_id, kind, title, mime_type, content, "
                "search_text, created_at) VALUES (:id, :pid, 'treatments', 'Four treatments', "
                "'application/json', CAST(:content AS jsonb), 'treatments', :now)"
            ),
            {
                "id": uuid.uuid4(),
                "pid": project_id,
                "content": json.dumps({"treatments": TREATMENTS}),
                "now": now,
            },
        )
        for claim_id, body, status in CLAIMS:
            conn.execute(
                text(
                    "INSERT INTO claim (id, project_id, text, status, created_at) "
                    "VALUES (:id, :pid, :body, :status, :now)"
                ),
                {
                    "id": uuid.UUID(claim_id),
                    "pid": project_id,
                    "body": body,
                    "status": status,
                    "now": now,
                },
            )
        conn.execute(
            text(
                """
                INSERT INTO revision (
                    id, candidate_id, project_id, number, parent_ids, branch, state,
                    progress, detail, mental_object, voice, created_at, updated_at
                )
                VALUES (
                    :id, :cid, :pid, 1, '[]'::jsonb, false, 'queued', 0.0, 'Queued',
                    CAST(:mo AS jsonb), '{"model": "kokoro-82m", "voice": "af_heart"}'::jsonb,
                    :now, :now
                )
                """
            ),
            {
                "id": revision_id,
                "cid": candidate_id,
                "pid": project_id,
                "mo": json.dumps(MENTAL_OBJECT),
                "now": now,
            },
        )
    return {
        "project_id": str(project_id),
        "candidate_id": str(candidate_id),
        "revision_id": str(revision_id),
    }


def seed_revision_for_candidate(
    database_url: str,
    *,
    project_id: str,
    candidate_id: str,
    number: int = 1,
) -> str:
    revision_id = str(uuid.uuid4())
    now = utcnow()
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO revision (
                    id, candidate_id, project_id, number, parent_ids, branch, state,
                    mental_object, voice, created_at, updated_at
                )
                VALUES (
                    :id, :cid, :pid, :num, '[]'::jsonb, false, 'queued',
                    CAST(:mo AS jsonb), '{"model": "kokoro-82m", "voice": "af_heart"}'::jsonb,
                    :now, :now
                )
                """
            ),
            {
                "id": uuid.UUID(revision_id),
                "cid": uuid.UUID(candidate_id),
                "pid": uuid.UUID(project_id),
                "num": number,
                "mo": json.dumps(MENTAL_OBJECT),
                "now": now,
            },
        )
    return revision_id


def make_run(
    database_url: str, project_id: str, kind: str = "produce", note: str | None = None
) -> str:
    run_id = str(uuid.uuid4())
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, note, created_at, updated_at) "
                "VALUES (:id, :pid, :kind, 'queued', :note, :now, :now)"
            ),
            {
                "id": uuid.UUID(run_id),
                "pid": uuid.UUID(project_id),
                "kind": kind,
                "note": note,
                "now": utcnow(),
            },
        )
    return run_id


def add_outbox(
    database_url: str,
    *,
    job_type: str,
    target_id: str,
    run_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> str:
    outbox_id = str(uuid.uuid4())
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO job_outbox (id, job_type, target_id, run_id, payload, state) "
                "VALUES (:id, :jt, :tid, :rid, CAST(:payload AS jsonb), 'pending')"
            ),
            {
                "id": uuid.UUID(outbox_id),
                "jt": job_type,
                "tid": uuid.UUID(target_id),
                "rid": uuid.UUID(run_id) if run_id else None,
                "payload": json.dumps(payload or {}),
            },
        )
    return outbox_id


def add_remark(
    database_url: str,
    revision_id: str,
    *,
    at_ms: int,
    body: str,
    short: str = "Remark",
    panel: str | None = None,
) -> str:
    remark_id = str(uuid.uuid4())
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO remark (id, revision_id, at_ms, text, short, panel, created_at) "
                "VALUES (:id, :rid, :at, :text, :short, :panel, :now)"
            ),
            {
                "id": uuid.UUID(remark_id),
                "rid": uuid.UUID(revision_id),
                "at": at_ms,
                "text": body,
                "short": short[:128],
                "panel": panel,
                "now": utcnow(),
            },
        )
    return remark_id


def revision_row(database_url: str, revision_id: str) -> dict[str, Any] | None:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        row = (
            conn.execute(
                text("SELECT * FROM revision WHERE id = :id"), {"id": uuid.UUID(revision_id)}
            )
            .mappings()
            .first()
        )
    return dict(row) if row else None


def revision_progress_key(row: dict[str, Any] | None) -> tuple | None:
    """Fingerprint of whether a revision row moved since the previous poll.

    The durable workflows note progress (state/detail/progress/updated_at) at
    every step, so a changed key means the workflow is alive and making
    progress even when the whole host is loaded. Returns None for a missing
    row.
    """
    if row is None:
        return None
    return (
        row.get("state"),
        row.get("detail"),
        row.get("progress"),
        row.get("updated_at"),
    )


def wait_state(
    database_url: str,
    revision_id: str,
    states: set[str] = frozenset({"ready", "failed"}),
    *,
    timeout_s: float = 45.0,
    hard_timeout_s: float | None = None,
) -> dict[str, Any]:
    """Poll until the revision reaches one of *states*.

    *timeout_s* is a quiet budget, not a total: whenever the row shows
    progress (its state/detail/progress/updated_at fingerprint changed since
    the previous poll) the deadline extends by timeout_s, so a workflow that
    keeps moving gets as long as it needs even when several suites share the
    host. The wait never runs past *hard_timeout_s* (default 4x the quiet
    budget), so a workflow that died silently still fails instead of hanging.
    """
    import time

    hard_deadline = time.time() + (timeout_s * 4 if hard_timeout_s is None else hard_timeout_s)
    quiet_deadline = time.time() + timeout_s
    last_key: tuple | None | object = object()  # first observed row counts as progress
    last_row: dict[str, Any] | None = None
    while True:
        last_row = revision_row(database_url, revision_id)
        key = revision_progress_key(last_row)
        now = time.time()
        if last_row is not None and last_row["state"] in states:
            return last_row
        if key != last_key:
            last_key = key
            quiet_deadline = now + timeout_s
        if now >= quiet_deadline or now >= hard_deadline:
            break
        time.sleep(0.05)
    raise TimeoutError(
        f"revision {revision_id} did not reach {states}; last={last_row and last_row['state']}"
        f" detail={(last_row or {}).get('detail')!r}"
        f" updated_at={(last_row or {}).get('updated_at')}"
    )


def start_fake_renderer(
    spool: Path, *, always_broken: bool = False, log: Path | None = None
) -> subprocess.Popen:
    cmd = [
        sys.executable,
        str(FAKE_RENDERER),
        "--spool",
        str(spool),
        "--poll-ms",
        "20",
    ]
    if always_broken:
        cmd.append("--always-broken")
    if log is not None:
        cmd += ["--log", str(log)]
    return track_proc(
        subprocess.Popen(
            cmd, cwd=BACKEND, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
    )


def stop_proc(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    release_proc(proc)


def spawn_worker(
    *,
    database_url: str,
    media_dir: Path,
    work_dir: Path,
    spool: Path,
    hook_dir: Path | None = None,
    dbos_schema: str,
    executor_id: str | None = None,
    scenario: str = "happy",
    pause_step: str = "",
    log_path: Path | None = None,
    call_log: Path | None = None,
    model_log: Path | None = None,
    concurrency: int = 4,
) -> subprocess.Popen:
    env = os.environ.copy()
    env.update(
        {
            "STUDIO_DATABASE_URL": database_url,
            "STUDIO_MEDIA_DIR": str(media_dir),
            "STUDIO_DBOS_SCHEMA": dbos_schema,
            "STUDIO_EXECUTOR_ID": executor_id or f"creative-worker-{uuid.uuid4().hex[:8]}",
            "STUDIO_RENDERER_SPOOL": str(spool),
            "STUDIO_CREATIVE_WORK_DIR": str(work_dir),
            "STUDIO_CREATIVE_SCENARIO": scenario,
            "STUDIO_CREATIVE_TEST_SETUP": (
                "tests.production_creative.scripted_setup:setup_subprocess_worker"
            ),
            "STUDIO_CREATIVE_CONCURRENCY": str(concurrency),
            "STUDIO_CREATIVE_RENDER_POLL_S": "0.03",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    if hook_dir is not None:
        env["STUDIO_CREATIVE_HOOK_DIR"] = str(hook_dir)
    if pause_step:
        env["STUDIO_CREATIVE_PAUSE_STEP"] = pause_step
    if call_log is not None:
        env["STUDIO_CREATIVE_CALL_LOG"] = str(call_log)
    if model_log is not None:
        env["STUDIO_CREATIVE_MODEL_LOG"] = str(model_log)
    log_path = log_path or Path(os.devnull)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(log_path, "wb")
    proc = track_proc(
        subprocess.Popen(
            [sys.executable, str(WORKER)],
            cwd=BACKEND,
            env=env,
            stdout=fh,
            stderr=subprocess.STDOUT,
        )
    )
    proc._creative_log_fh = fh  # type: ignore[attr-defined]
    proc._creative_log_path = log_path  # type: ignore[attr-defined]
    return proc


def close_worker(proc: subprocess.Popen) -> None:
    stop_proc(proc)
    fh = getattr(proc, "_creative_log_fh", None)
    if fh is not None:
        fh.close()


def worker_log_tail(proc: subprocess.Popen, limit: int = 2000) -> str:
    path = getattr(proc, "_creative_log_path", None)
    if path is None or not Path(path).is_file():
        return ""
    return Path(path).read_text(encoding="utf-8", errors="replace")[-limit:]


def wait_outbox_state(
    database_url: str,
    outbox_id: str,
    state: str,
    timeout_s: float = 10.0,
    *,
    hard_timeout_s: float | None = None,
) -> None:
    """Poll until the outbox row reaches *state*.

    Same progress rule as wait_state: job_outbox has no updated_at, so the
    quiet budget extends while the row keeps changing state
    (pending -> dispatched -> done/failed) and hard-caps at 4x timeout_s.
    """
    import time

    hard_deadline = time.time() + (timeout_s * 4 if hard_timeout_s is None else hard_timeout_s)
    quiet_deadline = time.time() + timeout_s
    last_state: object = object()  # first observed state counts as progress
    current: str | None = None
    while True:
        eng = get_sync_engine(database_url)
        with eng.connect() as conn:
            current = conn.execute(
                text("SELECT state FROM job_outbox WHERE id = :id"), {"id": uuid.UUID(outbox_id)}
            ).scalar_one()
        now = time.time()
        if current == state:
            return
        if current != last_state:
            last_state = current
            quiet_deadline = now + timeout_s
        if now >= quiet_deadline or now >= hard_deadline:
            break
        time.sleep(0.03)
    raise TimeoutError(f"outbox {outbox_id} did not reach {state}; last={current}")


def add_candidate_revision(
    database_url: str,
    project_id: str,
    *,
    position: int,
    title: str,
    number: int = 1,
    parent_ids: list[str] | None = None,
    state: str = "queued",
) -> tuple[str, str]:
    candidate_id = str(uuid.uuid4())
    revision_id = uuid.uuid4()
    now = utcnow()
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position, created_at, "
                "updated_at) VALUES (:id, :pid, :title, :idea, :pos, :now, :now)"
            ),
            {
                "id": uuid.UUID(candidate_id),
                "pid": uuid.UUID(project_id),
                "title": title,
                "idea": "Candidate idea",
                "pos": position,
                "now": now,
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO revision (
                    id, candidate_id, project_id, number, parent_ids, branch, state,
                    mental_object, voice, created_at, updated_at
                )
                VALUES (
                    :id, :cid, :pid, :num, CAST(:parents AS jsonb), false, :state,
                    CAST(:mo AS jsonb), '{"model": "kokoro-82m", "voice": "af_heart"}'::jsonb,
                    :now, :now
                )
                """
            ),
            {
                "id": revision_id,
                "cid": uuid.UUID(candidate_id),
                "pid": uuid.UUID(project_id),
                "num": number,
                "parents": json.dumps(parent_ids or []),
                "state": state,
                "mo": json.dumps(MENTAL_OBJECT),
                "now": now,
            },
        )
    return candidate_id, str(revision_id)


def seed_ready_source_revision(
    database_url: str, media_dir: Path, ids: dict, *, scenario: str = "happy"
) -> None:
    """Create a ready base revision with a creative manifest and audio blobs so
    revise tests need only the revise workflow (not a full produce run). The
    scenario shapes the seeded base script (a repeated clause for the
    revision-script-checks scenarios)."""

    from tests.production.fake_inference import tone_pcm, wav_bytes
    from tests.production_creative.scripted_setup import scripted_screen

    from studio.core.media import store_bytes
    from studio.production.creative.db import save_manifest_artifact, save_scene_source_artifact

    media_dir.mkdir(parents=True, exist_ok=True)
    ledger_prompt = "\n".join(
        f"- id: {claim_id} [{status}] {body}" for claim_id, body, status in CLAIMS
    )
    screen = scripted_screen(ledger_prompt, scenario=scenario)
    screen["title"] = "Base source"
    segments = []
    wav_blob = store_bytes(media_dir, wav_bytes(tone_pcm(4.2)))
    for line in screen["lines"]:
        segments.append(
            {
                "id": line["id"],
                "written": line["text"],
                "spoken": line["text"],
                "check_status": "pass",
                "check_ok": True,
                "heard": line["text"],
                "rel_path": wav_blob.rel_path,
                "pause_after_ms": 250,
                "artifact_id": str(uuid.uuid4()),
            }
        )
    line_bounds = {}
    for index, line in enumerate(screen["lines"]):
        start = 300 + index * (4200 + 250)
        line_bounds[line["id"]] = {"start_ms": start, "end_ms": start + 4200}
    manifest = {
        "version": 1,
        "screen_script": screen,
        "scene_ts": "export default defineScene(() => {}); // BASE_SCENE\n",
        "duration_ms": 50000,
        "markers": {
            "read": 300 + 300,
            "bytes": 300 + 4 * 4450 + 300,
        },
        "line_bounds": line_bounds,
        "segments": segments,
        "findings": [],
    }
    revision_id = uuid.UUID(ids["revision_id"])
    project_id = uuid.UUID(ids["project_id"])
    candidate_id = uuid.UUID(ids["candidate_id"])
    base_scenes = [
        {
            "id": "a",
            "title": "The lookup",
            "showing": "a stack with a side table and 24 rows",
            "simplifies": "hash collisions",
            "start_ms": 0,
            "end_ms": 17800,
        },
        {
            "id": "b",
            "title": "Reading rows",
            "showing": "24 columns fan into rows of 264 bytes",
            "simplifies": "prefetch timing",
            "start_ms": 17800,
            "end_ms": 50000,
        },
    ]
    script_rows = [
        {
            "id": line["id"],
            "written": line["text"],
            "spoken": line["text"],
            "start_ms": line_bounds[line["id"]]["start_ms"],
            "end_ms": line_bounds[line["id"]]["end_ms"],
            "scene_id": line["scene_id"],
            "claim_ids": line["claim_ids"],
        }
        for line in screen["lines"]
    ]
    video_blob = store_bytes(media_dir, b"base-video-bytes")
    video_artifact_id = uuid.uuid4()
    now = utcnow()
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO artifact (id, project_id, revision_id, kind, title, mime_type, "
                "path, size_bytes, sha256, created_at) VALUES (:id, :pid, :rid, 'video_mp4', "
                "'video.mp4', 'video/mp4', :path, :size, :sha, :now)"
            ),
            {
                "id": video_artifact_id,
                "pid": project_id,
                "rid": revision_id,
                "path": video_blob.rel_path,
                "size": video_blob.size_bytes,
                "sha": video_blob.sha256,
                "now": now,
            },
        )
        conn.execute(
            text(
                """
                UPDATE revision SET state = 'ready', progress = 1.0, detail = 'Ready',
                    duration_ms = 50000, render_sha256 = :sha, video_artifact_id = :vid,
                    title = 'Base source', scenes = CAST(:scenes AS jsonb),
                    script = CAST(:script AS jsonb), cues = '[]'::jsonb,
                    claim_ids = CAST(:claims AS jsonb),
                    voice = '{"model": "kokoro-82m", "voice": "af_heart"}'::jsonb,
                    updated_at = :now
                WHERE id = :rid
                """
            ),
            {
                "sha": video_blob.sha256,
                "vid": video_artifact_id,
                "scenes": json.dumps(base_scenes),
                "script": json.dumps(script_rows),
                "claims": json.dumps([claim[0] for claim in CLAIMS]),
                "rid": revision_id,
                "now": now,
            },
        )
        conn.execute(
            text("UPDATE candidate SET latest_ready_revision_id = :rid WHERE id = :cid"),
            {"rid": revision_id, "cid": candidate_id},
        )
    save_scene_source_artifact(
        database_url,
        revision_id=revision_id,
        project_id=project_id,
        scene_ts=manifest["scene_ts"],
    )
    save_manifest_artifact(
        database_url, revision_id=revision_id, project_id=project_id, manifest=manifest
    )
