"""Live end-to-end tests with Kokoro TTS, real Capture API, real models, and 2x SIGKILL."""

from __future__ import annotations

import asyncio
import hashlib
import os
import signal
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
import uvicorn
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from tests.core.conftest import _ReadyServer

from studio.app import create_app
from studio.config import Settings
from studio.director.config import load_runtime_config
from studio.director.db import get_sync_engine
from studio.director.report import build_project_report
from studio.voice import audio as voice_audio
from studio.voice.client import InferenceClient
from studio.voice.tts import ScriptSegment, VoiceProfile, synthesize

pytestmark = pytest.mark.live

BACKEND_DIR = Path(__file__).resolve().parents[2]
OUT_DIR = BACKEND_DIR / "out" / "director"

RAMBLING_NOTE_SEGMENTS = [
    ScriptSegment(
        id="n1",
        written=(
            "Hey, I want to start a new explainer on n-gram and P L E weights in language models. "
            "Wait, uh, let me back up a bit. Specifically, what are per-layer embeddings and "
            "n-gram lookup tables, and do DeepSeek and Qwen do it differently?"
        ),
    ),
    ScriptSegment(
        id="n2",
        written=(
            "Like, I keep hearing about DeepSeek Engram or conditional memory using n-gram hashes, "
            "and I think Qwen also experimented with something similar or maybe tied embeddings "
            "or a different parameter split. Check the actual papers or model cards and see "
            "how the dimensions, memory placement, and layer routing compare."
        ),
    ),
    ScriptSegment(
        id="n3",
        written=(
            "Oh, and um, before I forget, totally separate second topic: start another project "
            "looking at how FP8 KV cache quantization changes memory bandwidth "
            "during long-context decode. "
            "Actually wait, yeah, keep those as two separate projects so I can compare both."
        ),
    ),
]


def _resolve_live_creds(settings: Settings) -> tuple[str, str]:
    models_cfg, _ = load_runtime_config(settings)
    if not models_cfg.base_url:
        pytest.fail("Live test requires STUDIO_INFERENCE_BASE_URL (or local models.json)")
    if not models_cfg.api_key:
        pytest.fail("Live test requires LLMC_API_KEY / STUDIO_INFERENCE_API_KEY")
    return models_cfg.base_url, models_cfg.api_key


def _wav_to_webm_chunks(wav_path: Path, work_dir: Path, chunk_s: float = 10.0) -> list[bytes]:
    webm_path = work_dir / "note.webm"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-i",
            str(wav_path),
            "-c:a",
            "libopus",
            "-b:a",
            "48k",
            str(webm_path),
        ],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    raw = webm_path.read_bytes()
    # Split single WebM container into 4 chunks (capture runner joins contiguous segment 0 bytes).
    n_chunks = 4
    step = max(1, len(raw) // n_chunks)
    chunks = [raw[i : i + step] for i in range(0, len(raw), step)]
    if len(chunks) > n_chunks:
        chunks[n_chunks - 1] = b"".join(chunks[n_chunks - 1 :])
        chunks = chunks[:n_chunks]
    return chunks


def _spawn_live_worker(
    *,
    database_url: str,
    media_dir: Path,
    hook_dir: Path,
    dbos_schema: str,
    executor_id: str,
    base_url: str,
    api_key: str,
    pause_step: str,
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
            "STUDIO_INFERENCE_BASE_URL": base_url,
            "LLMC_API_KEY": api_key,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    env.pop("STUDIO_DIRECTOR_TEST_SETUP", None)
    fh = open(log_path, "wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "studio.director.worker"],
        cwd=BACKEND_DIR,
        env=env,
        stdout=fh,
        stderr=subprocess.STDOUT,
    )
    proc._test_log_fh = fh  # type: ignore[attr-defined]
    proc._test_log_path = log_path  # type: ignore[attr-defined]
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
        if fh is not None:
            fh.close()


def _wait_marker(
    hook_dir: Path, name: str, proc: subprocess.Popen, timeout_s: float = 120.0
) -> None:
    safe = name.replace("/", "_").replace(":", "_")
    target = hook_dir / f"{safe}.json"
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if target.is_file():
            return
        if proc.poll() is not None:
            log = Path(proc._test_log_path).read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"live worker exited unexpectedly ({proc.returncode}):\n{log}")
        time.sleep(0.1)
    log = Path(proc._test_log_path).read_text(encoding="utf-8", errors="replace")
    raise TimeoutError(f"marker {name} not seen within {timeout_s}s. Log:\n{log}")


async def test_live_kokoro_capture_director_and_two_sigkills(
    director_settings: Settings, dbos_schema: str, tmp_path: Path
):
    started_at = time.monotonic()
    base_url, api_key = _resolve_live_creds(director_settings)
    live_settings = Settings(
        database_url=director_settings.database_url,
        media_dir=director_settings.media_dir,
        allowed_origins="http://testserver,http://localhost",
        inference_base_url=base_url,
        inference_api_key=api_key,
    )

    # 1) Synthesize a 40-60 s rambling voice note with Kokoro.
    tts_dir = tmp_path / "tts"
    async with InferenceClient(base_url, api_key=api_key, timeout_s=180.0) as client:
        synth = await synthesize(
            client,
            RAMBLING_NOTE_SEGMENTS,
            VoiceProfile(model="kokoro-82m", voice="af_heart", pause_s=0.6, speed=0.92),
            out_dir=tts_dir,
        )
    pcm = voice_audio.decode_pcm(synth.joined_path, 24000)
    duration_s = len(pcm) / 24000.0
    assert 35.0 <= duration_s <= 75.0, f"expected ~40-60s voice note, got {duration_s:.1f}s"
    chunks = _wav_to_webm_chunks(synth.joined_path, tts_dir)
    chunk_dur_ms = int((duration_s * 1000) / len(chunks))

    # 2) Upload through the real capture API.
    app = create_app(live_settings)
    server = _ReadyServer(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
    )
    # Run API only in server; our standalone worker runs DBOS so we can SIGKILL it by PID.
    app.state.director_worker = None
    serving = asyncio.create_task(server.serve())
    capture_id: str
    try:
        async with asyncio.timeout(15):
            await server.ready.wait()
        port = server.servers[0].sockets[0].getsockname()[1]
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=60) as http:
            created = await http.post(
                "/api/captures",
                json={
                    "client_id": str(uuid.uuid4()),
                    "kind": "note",
                    "mime_type": "audio/webm;codecs=opus",
                    "started_at": datetime.now(UTC).isoformat(),
                },
            )
            assert created.status_code == 201, created.text
            capture_id = created.json()["id"]

            for seq, body in enumerate(chunks):
                sha = hashlib.sha256(body).hexdigest()
                put = await http.put(
                    f"/api/captures/{capture_id}/chunks/{seq}",
                    content=body,
                    headers={
                        "X-Chunk-Sha256": sha,
                        "X-Chunk-Segment": "0",
                        "X-Chunk-Start-Ms": str(seq * chunk_dur_ms),
                        "X-Chunk-Duration-Ms": str(chunk_dur_ms),
                        "X-Chunk-Speech-Ms": str(chunk_dur_ms),
                    },
                )
                assert put.status_code == 200, put.text

            fin = await http.post(
                f"/api/captures/{capture_id}/finalize",
                json={"last_seq": len(chunks) - 1, "accept_gaps": False},
            )
            assert fin.status_code == 200, fin.text
            assert fin.json()["state"] == "finalized"
            assert fin.json()["transcription"] == "pending"
    finally:
        server.should_exit = True
        server.force_exit = True
        await asyncio.wait_for(serving, timeout=10)
        await app.state.engine.dispose()

    # 3) Run real director worker with TWO SIGKILLs: once during tasks, once during brief.
    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir(parents=True)
    executor_id = "live-worker-1"

    proc1 = _spawn_live_worker(
        database_url=director_settings.database_url,
        media_dir=director_settings.media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id=executor_id,
        base_url=base_url,
        api_key=api_key,
        pause_step="child.mid_model",
        log_path=tmp_path / "live-w1.log",
    )
    try:
        _wait_marker(hook_dir, "paused:child.mid_model", proc1, timeout_s=300.0)
        os.kill(proc1.pid, signal.SIGKILL)
        proc1.wait(timeout=5)
    finally:
        _stop_proc(proc1)

    (hook_dir / "release_child.mid_model").write_text("go", encoding="utf-8")
    proc2 = _spawn_live_worker(
        database_url=director_settings.database_url,
        media_dir=director_settings.media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id=executor_id,
        base_url=base_url,
        api_key=api_key,
        pause_step="explore.before_brief",
        log_path=tmp_path / "live-w2.log",
    )
    try:
        _wait_marker(hook_dir, "paused:explore.before_brief", proc2, timeout_s=1800.0)
        os.kill(proc2.pid, signal.SIGKILL)
        proc2.wait(timeout=5)
    finally:
        _stop_proc(proc2)

    (hook_dir / "release_explore.before_brief").write_text("go", encoding="utf-8")
    proc3 = _spawn_live_worker(
        database_url=director_settings.database_url,
        media_dir=director_settings.media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id=executor_id,
        base_url=base_url,
        api_key=api_key,
        pause_step="",
        log_path=tmp_path / "live-w3.log",
    )
    eng = get_sync_engine(director_settings.database_url)
    try:
        deadline = time.time() + 1800.0
        last_log = 0.0
        while time.time() < deadline:
            with eng.connect() as conn:
                tjob = conn.execute(
                    text("SELECT state FROM transcription_job WHERE capture_id = :cid"),
                    {"cid": uuid.UUID(capture_id)},
                ).scalar_one()
                runs = conn.execute(
                    text("SELECT id, kind, state, error FROM run WHERE kind <> 'produce'")
                ).all()
                task_counts = conn.execute(
                    text("SELECT state, count(*) FROM task GROUP BY state")
                ).all()
            if time.monotonic() - last_log >= 20.0:
                print(
                    f"[live] tjob={tjob} runs={[(str(r[0])[:8], r[2]) for r in runs]} "
                    f"tasks={dict(task_counts)}",
                    flush=True,
                )
                last_log = time.monotonic()
            if tjob == "done" and len(runs) >= 2 and all(r[2] == "done" for r in runs):
                break
            if any(r[2] == "failed" for r in runs):
                log3 = (tmp_path / "live-w3.log").read_text(encoding="utf-8", errors="replace")
                pytest.fail(f"Live run failed: {runs}\nWorker log:\n{log3}")
            await asyncio.sleep(0.5)
        else:
            log3 = (tmp_path / "live-w3.log").read_text(encoding="utf-8", errors="replace")
            pytest.fail(f"Live run timed out. runs={runs}\nWorker log:\n{log3}")
    finally:
        _stop_proc(proc3)

    elapsed_min = (time.monotonic() - started_at) / 60.0
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    report_path = OUT_DIR / f"live-report-{ts}.md"

    with eng.connect() as conn:
        projects = (
            conn.execute(text("SELECT id, title FROM project ORDER BY created_at ASC"))
            .mappings()
            .all()
        )
        assert len(projects) >= 2, f"Expected >=2 projects from multi-topic note, got {projects}"

        sections = [
            f"# Live Director Run ({ts})\n",
            f"- Voice note duration: {duration_s:.1f}s",
            f"- Total wall time: {elapsed_min:.2f} min",
            f"- Capture ID: {capture_id}\n",
        ]
        for proj in projects:
            pid = proj["id"]
            sections.append(
                build_project_report(
                    director_settings.database_url,
                    project_id=pid,
                    capture_id=uuid.UUID(capture_id),
                    elapsed_minutes=elapsed_min,
                )
            )
            tr_art = conn.execute(
                text(
                    "SELECT content FROM artifact WHERE project_id = :pid AND kind = 'treatments'"
                ),
                {"pid": pid},
            ).scalar_one()
            assert len(tr_art["treatments"]) == 4

        transcripts = conn.execute(
            text("SELECT variant, text FROM transcript WHERE capture_id = :cid"),
            {"cid": uuid.UUID(capture_id)},
        ).all()
        assert {v for v, _ in transcripts} == {"raw", "cleaned", "interpretation"}

    report_path.write_text("\n---\n\n".join(sections), encoding="utf-8")
    print(f"\nLIVE_REPORT_PATH={report_path.resolve()}")


LOOKUP_NOTE_TEXT = (
    "I keep hearing that the new DeepSeek and the new Qwen models have these giant lookup "
    "tables, n-gram weights, or P L E. What is actually in the table? Why would you want to "
    "look something up when you already have all those layers? Do DeepSeek and Qwen do it "
    "the same way or not? I'd like a short video that makes it click for me. "
    "Don't just read me a spec sheet."
)

SPEC_DECODE_NOTE_TEXT = (
    "How does speculative decoding get the same answer as the big model, only faster? "
    "And when is it slower?"
)


async def _run_live_note_brief(
    director_settings: Settings,
    dbos_schema: str,
    tmp_path: Path,
    *,
    note_text: str,
    report_prefix: str,
) -> Path:
    started_at = time.monotonic()
    base_url, api_key = _resolve_live_creds(director_settings)
    live_settings = Settings(
        database_url=director_settings.database_url,
        media_dir=director_settings.media_dir,
        allowed_origins="http://testserver,http://localhost",
        inference_base_url=base_url,
        inference_api_key=api_key,
    )
    app = create_app(live_settings)
    app.state.director_worker = None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as http:
        resp = await http.post("/api/messages", json={"text": note_text})
        assert resp.status_code == 201, resp.text
    await app.state.engine.dispose()

    hook_dir = tmp_path / "hooks"
    hook_dir.mkdir(parents=True)
    proc = _spawn_live_worker(
        database_url=director_settings.database_url,
        media_dir=director_settings.media_dir,
        hook_dir=hook_dir,
        dbos_schema=dbos_schema,
        executor_id=f"live-{report_prefix}-{uuid.uuid4().hex[:6]}",
        base_url=base_url,
        api_key=api_key,
        pause_step="",
        log_path=tmp_path / f"{report_prefix}-worker.log",
    )
    eng = get_sync_engine(director_settings.database_url)
    try:
        deadline = time.time() + 2400.0
        last_log = 0.0
        while time.time() < deadline:
            with eng.connect() as conn:
                runs = conn.execute(
                    text("SELECT id, kind, state, error FROM run WHERE kind <> 'produce'")
                ).all()
                task_counts = conn.execute(
                    text("SELECT state, count(*) FROM task GROUP BY state")
                ).all()
            if time.monotonic() - last_log >= 20.0:
                print(
                    f"[{report_prefix}] runs={[(str(r[0])[:8], r[1], r[2]) for r in runs]} "
                    f"tasks={dict(task_counts)}",
                    flush=True,
                )
                last_log = time.monotonic()
            explore_runs = [r for r in runs if r[1] == "explore"]
            if explore_runs and all(r[2] == "done" for r in runs):
                break
            if any(r[2] == "failed" for r in runs):
                log_txt = (tmp_path / f"{report_prefix}-worker.log").read_text(
                    encoding="utf-8", errors="replace"
                )
                pytest.fail(f"Live run failed: {runs}\nWorker log:\n{log_txt}")
            if proc.poll() is not None:
                log_txt = (tmp_path / f"{report_prefix}-worker.log").read_text(
                    encoding="utf-8", errors="replace"
                )
                pytest.fail(f"Live worker exited ({proc.returncode}):\n{log_txt}")
            await asyncio.sleep(1.0)
        else:
            log_txt = (tmp_path / f"{report_prefix}-worker.log").read_text(
                encoding="utf-8", errors="replace"
            )
            pytest.fail(f"Live run timed out. runs={runs}\nWorker log:\n{log_txt}")
    finally:
        _stop_proc(proc)

    elapsed_min = (time.monotonic() - started_at) / 60.0
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    report_path = OUT_DIR / f"{report_prefix}-report-{ts}.md"

    with eng.connect() as conn:
        projects = (
            conn.execute(text("SELECT id, title FROM project ORDER BY created_at ASC"))
            .mappings()
            .all()
        )
        assert len(projects) >= 1
        sections = [
            f"# Live Director Note Run ({ts})\n",
            f"- Total wall time: {elapsed_min:.2f} min\n",
        ]
        for proj in projects:
            pid = proj["id"]
            sections.append(
                build_project_report(
                    director_settings.database_url,
                    project_id=pid,
                    elapsed_minutes=elapsed_min,
                )
            )
            tr_art = conn.execute(
                text(
                    "SELECT content FROM artifact WHERE project_id = :pid AND kind = 'treatments'"
                ),
                {"pid": pid},
            ).scalar_one()
            assert len(tr_art["treatments"]) == 4
            scm_art = conn.execute(
                text(
                    "SELECT content FROM artifact "
                    "WHERE project_id = :pid AND kind = 'statement_claim_map'"
                ),
                {"pid": pid},
            ).scalar_one()
            assert scm_art["statements"]
            dir_msg = conn.execute(
                text(
                    "SELECT text FROM message "
                    "WHERE project_id = :pid AND role = 'director' "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"pid": pid},
            ).scalar_one()
            print(f"\nSUMMARY_REPLY ({proj['title']}): {dir_msg}")
            assert len(dir_msg.split()) <= 120

    report_path.write_text("\n---\n\n".join(sections), encoding="utf-8")
    print(f"\nLIVE_REPORT_PATH={report_path.resolve()}")
    return report_path


async def test_live_lookup_table_note_brief(
    director_settings: Settings, dbos_schema: str, tmp_path: Path
):
    await _run_live_note_brief(
        director_settings,
        dbos_schema,
        tmp_path,
        note_text=LOOKUP_NOTE_TEXT,
        report_prefix="live-note",
    )


async def test_live_speculative_decoding_note_brief(
    director_settings: Settings, dbos_schema: str, tmp_path: Path
):
    await _run_live_note_brief(
        director_settings,
        dbos_schema,
        tmp_path,
        note_text=SPEC_DECODE_NOTE_TEXT,
        report_prefix="live-specdecode",
    )
