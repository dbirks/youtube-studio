"""Exactly-once tests for the review pipeline: SIGKILL at every step, two workers.

Same pattern as test_crash_and_concurrency.py: a subprocess worker pauses at a
hook marker, gets SIGKILLed, and a restarted worker must finish the job with no
duplicate remarks, jobs, runs or replies.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from studio.capture.storage import ChunkStorage
from studio.director.db import get_sync_engine, utcnow

BACKEND_DIR = Path(__file__).resolve().parents[2]

REVIEW_TEXT = (
    "Um, let me see here. Make the arrow in the first scene bigger. No, forget that. "
    "Keep the shelf timing, this part works. Make the labels on the shelf bigger too. "
    "In the second take, trim the long intro. Overall the voice is calm and clear. "
    "Why does the shelf appear before the explanation?"
)

REVIEW_PLAN = {
    "items": [
        {"kind": "chatter", "quote": "Um, let me see here."},
        {"kind": "change_request", "quote": "Make the arrow in the first scene bigger."},
        {"kind": "praise", "quote": "Keep the shelf timing, this part works."},
        {"kind": "change_request", "quote": "Make the labels on the shelf bigger too."},
        {"kind": "change_request", "quote": "trim the long intro"},
        {"kind": "praise", "quote": "Overall the voice is calm and clear.", "scope": "overall"},
        {
            "kind": "question",
            "quote": "Why does the shelf appear before the explanation?",
        },
    ],
    "reply_text": "Labels bigger on the shelf candidate, intro trimmed on the second take.",
}


def setup_subprocess_review_worker() -> None:
    """STUDIO_DIRECTOR_TEST_SETUP hook: deterministic review worker for subprocesses."""
    from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel
    from tests.director.scripted_models import make_scripted_model_factory

    from studio.director.config import set_model_override
    from studio.director.triage_steps import set_asr_override
    from studio.voice.asr import AsrSegment, AsrWord, TranscriptResult

    raw_text = os.environ.get("STUDIO_TEST_ASR_TEXT", REVIEW_TEXT)
    base = make_scripted_model_factory(os.environ.get("STUDIO_TEST_SCENARIO", "happy"))

    def factory(model_name: str, role_hint: str) -> FunctionModel:
        if role_hint != "review_plan":
            return base(model_name, role_hint)

        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            tool_name = info.output_tools[0].name if info.output_tools else "final_result"
            return ModelResponse(parts=[ToolCallPart(tool_name, REVIEW_PLAN)])

        return FunctionModel(respond)

    set_model_override(factory)

    async def _fake_asr(path: Path, model: str) -> TranscriptResult:
        return TranscriptResult(
            text=raw_text,
            words=[
                AsrWord(text="Um,", start_s=0.2, end_s=0.4),
                AsrWord(text="Make", start_s=1.5, end_s=1.7),
                AsrWord(text="No,", start_s=4.0, end_s=4.2),
                AsrWord(text="Keep", start_s=5.5, end_s=5.7),
                AsrWord(text="Make", start_s=8.0, end_s=8.2),
                AsrWord(text="In", start_s=11.0, end_s=11.2),
                AsrWord(text="Overall", start_s=14.0, end_s=14.2),
                AsrWord(text="Why", start_s=17.0, end_s=17.2),
            ],
            segments=[AsrSegment(text=raw_text, start_s=0.0, end_s=20.0)],
            model=model,
            duration_s=20.0,
        )

    set_asr_override(_fake_asr)


def _spawn_worker(
    *,
    database_url: str,
    media_dir: Path,
    hook_dir: Path,
    dbos_schema: str,
    executor_id: str,
    pause_step: str = "",
    log_path: Path,
) -> subprocess.Popen:
    env = os.environ.copy()
    env.update(
        {
            "STUDIO_DATABASE_URL": database_url,
            "STUDIO_MEDIA_DIR": str(media_dir),
            "STUDIO_DBOS_SCHEMA": dbos_schema,
            "STUDIO_EXECUTOR_ID": executor_id,
            "STUDIO_DIRECTOR_HOOK_DIR": str(hook_dir),
            "STUDIO_DIRECTOR_PAUSE_STEP": pause_step,
            "STUDIO_DIRECTOR_TEST_SETUP": (
                "tests.director.test_review_crash:setup_subprocess_review_worker"
            ),
            "STUDIO_TEST_SCENARIO": "happy",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    fh = open(log_path, "wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "studio.director.worker"],
        cwd=BACKEND_DIR,
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
    )
    proc._test_log_fh = fh  # type: ignore[attr-defined]
    proc._test_log_path = log_path
    return proc


def _stop_proc(proc: subprocess.Popen) -> None:
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    finally:
        fh = getattr(proc, "_test_log_fh", None)
        if fh:
            fh.close()


def _wait_marker(
    hook_dir: Path, name: str, proc: subprocess.Popen, timeout_s: float = 30.0
) -> None:
    safe = name.replace("/", "_").replace(":", "_")
    target = hook_dir / f"{safe}.json"
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if target.is_file():
            return
        if proc.poll() is not None:
            log = Path(proc._test_log_path).read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"worker exited unexpectedly ({proc.returncode}):\n{log}")
        time.sleep(0.05)
    log = Path(proc._test_log_path).read_text(encoding="utf-8", errors="replace")
    raise TimeoutError(f"marker {name} not seen within {timeout_s}s. Log:\n{log}")


def _wait_db(eng, fn, timeout_s: float = 40.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        val = fn(eng)
        if val:
            return val
        time.sleep(0.1)
    raise TimeoutError("timed out waiting for DB condition")


def _seed_review_capture(database_url: str, media_dir: Path) -> tuple[uuid.UUID, dict]:
    """Project, two candidates with ready revisions, and a finalized review capture."""
    eng = get_sync_engine(database_url)
    cap_id = uuid.uuid4()
    audio_path = ChunkStorage(media_dir).joined_audio_path(cap_id)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"OggS-fake")
    pid, cand_a, rev_a, cand_b, rev_b = (uuid.uuid4() for _ in range(5))
    now = utcnow()
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, needs_you, "
                "created_at, updated_at) VALUES (:id, :slug, 'Shelf growth', 'G', 'producing', "
                "'', false, :now, :now)"
            ),
            {"id": pid, "slug": f"shelf-{pid.hex[:8]}", "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position) "
                "VALUES (:id, :pid, 'Shelf one', 'I', 0)"
            ),
            {"id": cand_a, "pid": pid},
        )
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position) "
                "VALUES (:id, :pid, 'Second take', 'I', 1)"
            ),
            {"id": cand_b, "pid": pid},
        )
        for rid, cid, scenes in (
            (rev_a, cand_a, [{"id": "a1", "title": "First scene", "start_ms": 0, "end_ms": 9000}]),
            (rev_b, cand_b, [{"id": "b1", "title": "Intro", "start_ms": 0, "end_ms": 9000}]),
        ):
            conn.execute(
                text(
                    "INSERT INTO revision (id, candidate_id, project_id, number, state, scenes) "
                    "VALUES (:id, :cid, :pid, 1, 'ready', CAST(:scenes AS jsonb))"
                ),
                {"id": rid, "cid": cid, "pid": pid, "scenes": json.dumps(scenes)},
            )
        conn.execute(
            text(
                "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
                "last_activity_at, finalized_at, saved_through_ms) "
                "VALUES (:id, :clid, 'review', 'finalized', 'audio/webm', :now, :now, :now, 20000)"
            ),
            {"id": cap_id, "clid": uuid.uuid4(), "now": now},
        )
        for seq, (at_ms, etype, payload) in enumerate(
            [
                (500, "candidate", {"candidate_id": str(cand_a)}),
                (500, "revision", {"revision_id": str(rev_a), "candidate_id": str(cand_a)}),
                (500, "play", {"at_ms": 0}),
                (10000, "candidate", {"candidate_id": str(cand_b)}),
                (10000, "revision", {"revision_id": str(rev_b), "candidate_id": str(cand_b)}),
                (10500, "seek", {"time_ms": 12500}),
                (11000, "panel", {"section": "model"}),
            ]
        ):
            conn.execute(
                text(
                    "INSERT INTO capture_event (id, capture_id, client_seq, at_ms, type, payload) "
                    "VALUES (:id, :cid, :seq, :at_ms, :type, CAST(:payload AS jsonb))"
                ),
                {
                    "id": uuid.uuid4(),
                    "cid": cap_id,
                    "seq": seq,
                    "at_ms": at_ms,
                    "type": etype,
                    "payload": json.dumps(payload),
                },
            )
        conn.execute(
            text(
                "INSERT INTO transcription_job (id, capture_id, state) "
                "VALUES (:id, :cid, 'pending')"
            ),
            {"id": uuid.uuid4(), "cid": cap_id},
        )
    ids = {
        "project_id": str(pid),
        "candidate_a": str(cand_a),
        "revision_a": str(rev_a),
        "candidate_b": str(cand_b),
        "revision_b": str(rev_b),
    }
    return cap_id, ids


def _counts(eng, cap_id: uuid.UUID) -> dict:
    with eng.connect() as conn:
        return {
            "remarks": conn.execute(
                text("SELECT count(*) FROM remark WHERE capture_id = :cid"), {"cid": cap_id}
            ).scalar_one(),
            "jobs": conn.execute(
                text("SELECT count(*) FROM job_outbox WHERE job_type = 'start_revise'")
            ).scalar_one(),
            "runs": conn.execute(
                text("SELECT count(*) FROM run WHERE kind = 'revise'")
            ).scalar_one(),
            "director_msgs": conn.execute(
                text("SELECT count(*) FROM message WHERE role = 'director'")
            ).scalar_one(),
            "owner_msgs": conn.execute(
                text("SELECT count(*) FROM message WHERE role = 'owner'")
            ).scalar_one(),
            "tjob": conn.execute(
                text("SELECT state FROM transcription_job WHERE capture_id = :cid"),
                {"cid": cap_id},
            ).scalar_one(),
        }


CRASH_STEPS = (
    "transcribe.before_asr",
    "transcribe.before_clean",
    "review.before_timing",
    "review.before_plan",
    "review.before_apply",
)


@pytest.mark.parametrize("crash_step", CRASH_STEPS)
def test_sigkill_in_each_review_step_and_restart_no_duplicates(
    database_url: str, tmp_path: Path, dbos_schema: str, crash_step: str
):
    media_dir = tmp_path / "media"
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir(parents=True)
    cap_id, ids = _seed_review_capture(database_url, media_dir)

    proc1 = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="review-crash-exec",
        pause_step=crash_step,
        log_path=tmp_path / "w1.log",
    )
    try:
        _wait_marker(hook_dir, f"paused:{crash_step}", proc1, timeout_s=30.0)
        os.kill(proc1.pid, signal.SIGKILL)
        proc1.wait(timeout=5)
    finally:
        _stop_proc(proc1)

    (hook_dir / f"release_{crash_step.replace(':', '_')}").write_text("go", encoding="utf-8")
    proc2 = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id="review-crash-exec",
        pause_step="",
        log_path=tmp_path / "w2.log",
    )
    eng = get_sync_engine(database_url)
    try:
        _wait_db(eng, lambda e: _counts(e, cap_id)["tjob"] == "done", timeout_s=45.0)
        time.sleep(1.0)  # let any duplicate work surface
        counts = _counts(eng, cap_id)
        assert counts["remarks"] == 5, counts
        assert counts["jobs"] == 2, counts
        assert counts["runs"] == 2, counts
        assert counts["director_msgs"] == 1, counts
        assert counts["owner_msgs"] == 1, counts
        with eng.connect() as conn:
            dup = conn.execute(
                text(
                    "SELECT entity_id, count(*) FROM event WHERE name = 'message.created' "
                    "GROUP BY entity_id HAVING count(*) > 1"
                )
            ).all()
            assert not dup, dup
            seqs = conn.execute(text("SELECT seq FROM event ORDER BY seq")).scalars().all()
            assert seqs == list(range(1, len(seqs) + 1))
    finally:
        _stop_proc(proc2)


def test_two_workers_racing_one_review_capture_exactly_once(
    database_url: str, tmp_path: Path, dbos_schema: str
):
    media_dir = tmp_path / "media"
    hook_dir1 = tmp_path / "hooks1"
    hook_dir2 = tmp_path / "hooks2"
    hook_dir1.mkdir()
    hook_dir2.mkdir()
    cap_id, _ids = _seed_review_capture(database_url, media_dir)

    w1 = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir1,
        dbos_schema=dbos_schema,
        executor_id="review-race-w1",
        log_path=tmp_path / "race1.log",
    )
    w2 = _spawn_worker(
        database_url=database_url,
        media_dir=media_dir,
        hook_dir=hook_dir2,
        dbos_schema=dbos_schema,
        executor_id="review-race-w2",
        log_path=tmp_path / "race2.log",
    )
    eng = get_sync_engine(database_url)
    try:
        _wait_db(eng, lambda e: _counts(e, cap_id)["tjob"] == "done", timeout_s=45.0)
        time.sleep(1.0)
        counts = _counts(eng, cap_id)
        assert counts["remarks"] == 5, counts
        assert counts["jobs"] == 2, counts
        assert counts["runs"] == 2, counts
        assert counts["director_msgs"] == 1, counts
        assert counts["owner_msgs"] == 1, counts
    finally:
        _stop_proc(w1)
        _stop_proc(w2)
