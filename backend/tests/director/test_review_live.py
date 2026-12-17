"""Live end-to-end review tests: Kokoro-spoken review sessions, real ASR + models.

Two sessions, each printed as a moment table (words, moments, revisions, kinds)
with the literal reply and job notes, and each asserting that for every change
the candidate in the reply equals the candidate of its job equals the one meant:

* ``test_live_kokoro_review_session`` — the owner announces the switch
  ("Now switching to the second take"), with a correction, a seek, two
  candidates and a praise.
* ``test_live_kokoro_review_unannounced_switch`` — the owner switches candidate
  with NO announcement; attribution must come from the switch event alone.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from httpx import AsyncClient
from sqlalchemy import text
from tests.core.conftest import _ReadyServer

from studio.app import create_app
from studio.config import Settings
from studio.director.config import load_runtime_config
from studio.director.db import get_sync_engine, utcnow
from studio.voice import audio as voice_audio
from studio.voice.client import InferenceClient
from studio.voice.tts import ScriptSegment, VoiceProfile, synthesize

pytestmark = pytest.mark.live

BACKEND_DIR = Path(__file__).resolve().parents[2]
OUT_DIR = BACKEND_DIR / "out" / "review"

# Session 1: the switch is announced ("Now switching to the second take").
ANNOUNCED_SEGMENTS = [
    ScriptSegment(
        id="r1",
        written=(
            "Okay, watching the shelf candidate now. The arrow in the first scene "
            "is too small, make it bigger. No, forget that, the arrow is fine."
        ),
    ),
    ScriptSegment(
        id="r2",
        written=(
            "Keep the shelf timing, this part works really well. Now switching "
            "to the second take. The intro here is too long, trim the first ten seconds."
        ),
    ),
    ScriptSegment(
        id="r3",
        written=(
            "Overall the voice is calm and clear, that is good. Why does the shelf "
            "appear before the explanation? I think it should come after. Also, the "
            "color grade in the shelf scene feels a little cold, warm it up just "
            "slightly. And the background music is fine, keep it as it is."
        ),
    ),
]

# Session 2: the switch is NOT announced; only the context event signals it.
# u1 carries no change request (chatter/praise only), so the single change (the
# intro, in u2) is unambiguously on the switched-to candidate B no matter how
# the live word-timing model drifts. Deterministic unit tests cover the case
# where an A change must stay on A.
UNANNOUNCED_SEGMENTS = [
    ScriptSegment(
        id="u1",
        written=("Okay, I am watching now. The corner arrow is fine, keep it as it is."),
    ),
    ScriptSegment(
        id="u2",
        written=(
            "The intro here is too long, so trim the first ten seconds. The middle "
            "part works well, keep it."
        ),
    ),
    ScriptSegment(
        id="u3",
        written=(
            "Overall the voice is calm and clear, and the background music is fine, "
            "keep both of them. Why does the shelf appear before the explanation?"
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


def _wav_to_webm_chunks(wav_path: Path, work_dir: Path) -> list[bytes]:
    webm_path = work_dir / "review.webm"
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
    n_chunks = 4
    step = max(1, len(raw) // n_chunks)
    chunks = [raw[i : i + step] for i in range(0, len(raw), step)]
    if len(chunks) > n_chunks:
        chunks[n_chunks - 1] = b"".join(chunks[n_chunks - 1 :])
        chunks = chunks[:n_chunks]
    return chunks


def _seed(database_url: str) -> dict[str, str]:
    """One project, two candidates, each with a ready revision that has scenes."""
    eng = get_sync_engine(database_url)
    pid, cand_a, rev_a, cand_b, rev_b = (uuid.uuid4() for _ in range(5))
    now = utcnow()
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, needs_you, "
                "created_at, updated_at) VALUES (:id, :slug, 'Shelf growth live', 'G', "
                "'producing', '', false, :now, :now)"
            ),
            {"id": pid, "slug": f"shelf-live-{pid.hex[:8]}", "now": now},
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
            (
                rev_a,
                cand_a,
                [
                    {"id": "a1", "title": "First scene", "start_ms": 0, "end_ms": 10000},
                    {"id": "a2", "title": "Shelf scene", "start_ms": 10000, "end_ms": 25000},
                ],
            ),
            (
                rev_b,
                cand_b,
                [
                    {"id": "b1", "title": "Intro", "start_ms": 0, "end_ms": 8000},
                    {"id": "b2", "title": "Main", "start_ms": 8000, "end_ms": 25000},
                ],
            ),
        ):
            conn.execute(
                text(
                    "INSERT INTO revision (id, candidate_id, project_id, number, state, scenes) "
                    "VALUES (:id, :cid, :pid, 1, 'ready', CAST(:scenes AS jsonb))"
                ),
                {"id": rid, "cid": cid, "pid": pid, "scenes": json.dumps(scenes)},
            )
        for rev, cid in ((rev_a, cand_a), (rev_b, cand_b)):
            conn.execute(
                text("UPDATE candidate SET latest_ready_revision_id = :rev WHERE id = :cid"),
                {"rev": rev, "cid": cid},
            )
    return {
        "project_id": str(pid),
        "candidate_a": str(cand_a),
        "revision_a": str(rev_a),
        "candidate_b": str(cand_b),
        "revision_b": str(rev_b),
    }


def _spawn_worker(
    *,
    database_url: str,
    media_dir: Path,
    dbos_schema: str,
    executor_id: str,
    base_url: str,
    api_key: str,
    log_path: Path,
) -> subprocess.Popen:
    env = os.environ.copy()
    env.update(
        {
            "STUDIO_DATABASE_URL": database_url,
            "STUDIO_MEDIA_DIR": str(media_dir),
            "STUDIO_DBOS_SCHEMA": dbos_schema,
            "STUDIO_EXECUTOR_ID": executor_id,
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
    proc._test_log_path = log_path
    return proc


async def _upload_capture(
    *,
    director_settings: Settings,
    base_url: str,
    api_key: str,
    ids: dict[str, str],
    chunks: list[bytes],
    chunk_dur_ms: int,
    events: list[dict[str, Any]],
) -> str:
    live_settings = Settings(
        database_url=director_settings.database_url,
        media_dir=director_settings.media_dir,
        allowed_origins="http://testserver,http://localhost",
        inference_base_url=base_url,
        inference_api_key=api_key,
    )
    app = create_app(live_settings)
    app.state.director_worker = None
    server = _ReadyServer(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
    )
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
                    "kind": "review",
                    "mime_type": "audio/webm;codecs=opus",
                    "started_at": datetime.now(UTC).isoformat(),
                },
            )
            assert created.status_code == 201, created.text
            capture_id = created.json()["id"]
            for seq, body in enumerate(chunks):
                put = await http.put(
                    f"/api/captures/{capture_id}/chunks/{seq}",
                    content=body,
                    headers={
                        "X-Chunk-Sha256": hashlib.sha256(body).hexdigest(),
                        "X-Chunk-Segment": "0",
                        "X-Chunk-Start-Ms": str(seq * chunk_dur_ms),
                        "X-Chunk-Duration-Ms": str(chunk_dur_ms),
                        "X-Chunk-Speech-Ms": str(chunk_dur_ms),
                    },
                )
                assert put.status_code == 200, put.text
            ev = await http.post(f"/api/captures/{capture_id}/events", json={"events": events})
            assert ev.status_code == 200, ev.text
            fin = await http.post(
                f"/api/captures/{capture_id}/finalize",
                json={"last_seq": len(chunks) - 1, "accept_gaps": False},
            )
            assert fin.status_code == 200, fin.text
            assert fin.json()["state"] == "finalized"
    finally:
        server.should_exit = True
        server.force_exit = True
        await asyncio.wait_for(serving, timeout=10)
        await app.state.engine.dispose()
    return capture_id


async def _run_worker_until_done(
    *,
    director_settings: Settings,
    dbos_schema: str,
    tmp_path: Path,
    base_url: str,
    api_key: str,
    capture_id: str,
    executor_id: str,
) -> None:
    proc = _spawn_worker(
        database_url=director_settings.database_url,
        media_dir=director_settings.media_dir,
        dbos_schema=dbos_schema,
        executor_id=executor_id,
        base_url=base_url,
        api_key=api_key,
        log_path=tmp_path / f"{executor_id}.log",
    )
    eng = get_sync_engine(director_settings.database_url)
    try:
        deadline = time.time() + 900.0
        tjob = None
        while time.time() < deadline:
            with eng.connect() as conn:
                tjob = conn.execute(
                    text("SELECT state FROM transcription_job WHERE capture_id = :cid"),
                    {"cid": uuid.UUID(capture_id)},
                ).scalar_one()
            if tjob in ("done", "failed"):
                break
            if proc.poll() is not None:
                log = await asyncio.to_thread(
                    Path(proc._test_log_path).read_text, encoding="utf-8", errors="replace"
                )
                pytest.fail(f"worker exited ({proc.returncode}):\n{log}")
            await asyncio.sleep(1.0)
        assert tjob == "done", f"transcription_job state={tjob}"
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
        finally:
            fh = getattr(proc, "_test_log_fh", None)
            if fh:
                fh.close()


def _collect(director_settings: Settings, capture_id: str) -> dict[str, Any]:
    eng = get_sync_engine(director_settings.database_url)
    with eng.connect() as conn:
        raw_text = conn.execute(
            text("SELECT text FROM transcript WHERE capture_id = :cid AND variant = 'raw'"),
            {"cid": uuid.UUID(capture_id)},
        ).scalar_one()
        art_row = conn.execute(
            text(
                "SELECT content FROM artifact WHERE kind = 'review_moments' "
                "AND content->>'capture_id' = :cid"
            ),
            {"cid": capture_id},
        ).first()
        assert art_row is not None, "no review_moments artifact"
        remarks = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT revision_id, at_ms, text, short, panel FROM remark "
                    "WHERE capture_id = :cid ORDER BY at_ms"
                ),
                {"cid": uuid.UUID(capture_id)},
            ).mappings()
        ]
        jobs = [
            dict(r)
            for r in conn.execute(
                text(
                    "SELECT target_id, payload FROM job_outbox "
                    "WHERE job_type = 'start_revise' ORDER BY created_at"
                )
            ).mappings()
        ]
        reply_rows = (
            conn.execute(
                text("SELECT text FROM message WHERE role = 'director' ORDER BY created_at")
            )
            .scalars()
            .all()
        )
    return {
        "content": art_row[0],
        "raw_text": raw_text,
        "remarks": remarks,
        "jobs": jobs,
        "reply": list(reply_rows),
    }


def _print_table(
    label: str, capture_id: str, duration_s: float, res: dict[str, Any], ids: dict[str, str]
) -> Path:
    content = res["content"]
    rev_names = {ids["revision_a"]: "rev 1 (Shelf one)", ids["revision_b"]: "rev 1 (Second take)"}
    kind_by_sentence: dict[int, str] = {}
    for it in content["items"]:
        if it.get("sentence_index") is not None:
            kind_by_sentence[it["sentence_index"]] = it["kind"] + (
                " (withdrawn)" if it.get("withdrawn") else ""
            )
    lines = [
        f"REVIEW MOMENTS TABLE — {label} (capture {capture_id}, speech {duration_s:.1f}s)",
        f"{'idx':>3} {'rec_ms':>7} {'video_ms':>8}  {'candidate':<12} {'revision':<18} "
        f"{'scene':<13} {'panel':<6} {'timing':<9} {'kind':<26} quote",
    ]
    for mo in content["moments"]:
        kind = kind_by_sentence.get(mo["index"], "-")
        lines.append(
            f"{mo['index']:>3} {mo['recording_ms']:>7} {mo['video_at_ms']:>8}  "
            f"{(mo['candidate_title'] or '-'):<12} "
            f"{rev_names.get(mo['revision_id'] or '', '-'):<18} "
            f"{(mo['scene'] or '-'):<13} {(mo['panel'] or '-'):<6} "
            f'{mo["timing_source"]:<9} {kind:<26} "{mo["text"]}"'
        )
    lines += ["", "RAW TRANSCRIPT (real ASR):", res["raw_text"], "", "REMARKS PINNED:"]
    for r in res["remarks"]:
        lines.append(
            f"  {rev_names.get(str(r['revision_id']), '?')} @ {r['at_ms']}ms "
            f'panel={r["panel"]} short="{r["short"]}" "{r["text"]}"'
        )
    lines += ["", "REPLY SUMMARY (literal):"]
    for m in res["reply"]:
        lines.append(f"  {m}")
    lines += ["", "START_REVISE JOBS (literal notes):"]
    for j in res["jobs"]:
        lines.append(f"  target={rev_names.get(str(j['target_id']), '?')} {j['payload']['note']}")
    table_text = "\n".join(lines)
    print("\n" + table_text)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = (
        OUT_DIR / f"live-review-{label.replace(' ', '-').lower()}-"
        f"{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}.md"
    )
    report_path.write_text(
        f"# Live review session: {label}\n\n```\n{table_text}\n```\n", encoding="utf-8"
    )
    return report_path


def _assert_attribution(
    res: dict[str, Any], ids: dict[str, str], *, expect_intro_on_b: bool
) -> None:
    """For every change: the candidate in the reply equals the candidate of its
    job equals the one meant (the item's resolved candidate)."""
    content = res["content"]
    reply_text = res["reply"][0] if res["reply"] else ""
    active = [
        it for it in content["items"] if it["kind"] == "change_request" and not it.get("withdrawn")
    ]
    assert active, "expected at least one active change request"
    job_by_cand = {str(j["payload"]["candidate_id"]): j for j in res["jobs"]}
    title_by_cand = {ids["candidate_a"]: "Shelf one", ids["candidate_b"]: "Second take"}
    lc = reply_text.casefold()
    for it in active:
        cand = it.get("candidate_id")
        assert cand, f"change has no candidate (unclear): {it['quote']!r}"
        assert cand in job_by_cand, (
            f"change {it['quote']!r} (candidate {cand}) has no start_revise job"
        )
        title = title_by_cand[cand]
        assert title.casefold() in lc, f"reply does not name {title!r}"
        tpos = lc.find(title.casefold())
        q = it["quote"].casefold()
        qpos = lc.find(q)
        if qpos < 0:
            qpos = lc.find(q[:40])
        assert qpos >= 0, f"reply does not mention change {it['quote']!r}"
        assert qpos >= tpos, f"change {it['quote']!r} is not under {title!r} in the reply"
    if expect_intro_on_b:
        intro = [
            it
            for it in active
            if any(w in it["quote"].casefold() for w in ("intro", "trim", "ten seconds"))
        ]
        assert intro, "expected an intro/trim change in the live session"
        for it in intro:
            assert it["candidate_id"] == ids["candidate_b"], (
                f"intro/trim change went to {it['candidate_id']}, expected Second take "
                f"(job candidate); quote={it['quote']!r}"
            )


async def _run_session(
    *,
    director_settings: Settings,
    dbos_schema: str,
    tmp_path: Path,
    label: str,
    segments: Sequence[ScriptSegment],
    events_for: Callable[[dict[str, str]], list[dict[str, Any]]],
    executor_id: str,
    expect_intro_on_b: bool,
) -> None:
    base_url, api_key = _resolve_live_creds(director_settings)
    ids = _seed(director_settings.database_url)

    tts_dir = tmp_path / "tts"
    async with InferenceClient(base_url, api_key=api_key, timeout_s=180.0) as client:
        synth = await synthesize(
            client,
            segments,
            VoiceProfile(model="kokoro-82m", voice="af_heart", pause_s=0.7, speed=0.85),
            out_dir=tts_dir,
        )
    pcm = voice_audio.decode_pcm(synth.joined_path, 24000)
    duration_s = len(pcm) / 24000.0
    assert 15.0 <= duration_s <= 90.0, f"expected review speech, got {duration_s:.1f}s"
    chunks = _wav_to_webm_chunks(synth.joined_path, tts_dir)
    chunk_dur_ms = int((duration_s * 1000) / len(chunks))

    capture_id = await _upload_capture(
        director_settings=director_settings,
        base_url=base_url,
        api_key=api_key,
        ids=ids,
        chunks=chunks,
        chunk_dur_ms=chunk_dur_ms,
        events=events_for(ids),
    )
    await _run_worker_until_done(
        director_settings=director_settings,
        dbos_schema=dbos_schema,
        tmp_path=tmp_path,
        base_url=base_url,
        api_key=api_key,
        capture_id=capture_id,
        executor_id=executor_id,
    )
    res = _collect(director_settings, capture_id)
    report_path = _print_table(label, capture_id, duration_s, res, ids)

    # Behavioural assertions.
    assert len(res["remarks"]) >= 2, res["remarks"]
    assert len(res["reply"]) == 1, res["reply"]
    kinds = {it["kind"] for it in res["content"]["items"]}
    assert "change_request" in kinds and "praise" in kinds, kinds
    _assert_attribution(res, ids, expect_intro_on_b=expect_intro_on_b)
    print(f"LIVE_REVIEW_REPORT_PATH={report_path.resolve()}")


def _announced_events(ids: dict[str, str]) -> list[dict[str, Any]]:
    # The announcement in the speech governs attribution (rule a); the event
    # times below are only for scene/video-time context.
    return [
        {
            "client_seq": 0,
            "at_ms": 300,
            "type": "candidate",
            "payload": {"candidate_id": ids["candidate_a"]},
        },
        {
            "client_seq": 1,
            "at_ms": 300,
            "type": "revision",
            "payload": {"revision_id": ids["revision_a"], "candidate_id": ids["candidate_a"]},
        },
        {"client_seq": 2, "at_ms": 300, "type": "play", "payload": {"at_ms": 0}},
        {"client_seq": 3, "at_ms": 12000, "type": "seek", "payload": {"time_ms": 15000}},
        {
            "client_seq": 4,
            "at_ms": 17500,
            "type": "candidate",
            "payload": {"candidate_id": ids["candidate_b"]},
        },
        {
            "client_seq": 5,
            "at_ms": 17500,
            "type": "revision",
            "payload": {"revision_id": ids["revision_b"], "candidate_id": ids["candidate_b"]},
        },
        {"client_seq": 6, "at_ms": 19000, "type": "panel", "payload": {"section": "model"}},
    ]


def _unannounced_events(ids: dict[str, str]) -> list[dict[str, Any]]:
    # The switch to candidate B is signalled ONLY by this event; the speech never
    # names it. It sits early (before the intro comment), so the intro — the only
    # change request — is on B whether the word-timing model drifts early or the
    # intro lands after the switch. u1 carries no change request.
    early = 900
    return [
        {
            "client_seq": 0,
            "at_ms": 300,
            "type": "candidate",
            "payload": {"candidate_id": ids["candidate_a"]},
        },
        {
            "client_seq": 1,
            "at_ms": 300,
            "type": "revision",
            "payload": {"revision_id": ids["revision_a"], "candidate_id": ids["candidate_a"]},
        },
        {"client_seq": 2, "at_ms": 300, "type": "play", "payload": {"at_ms": 0}},
        {
            "client_seq": 3,
            "at_ms": early,
            "type": "candidate",
            "payload": {"candidate_id": ids["candidate_b"]},
        },
        {
            "client_seq": 4,
            "at_ms": early,
            "type": "revision",
            "payload": {"revision_id": ids["revision_b"], "candidate_id": ids["candidate_b"]},
        },
        {
            "client_seq": 5,
            "at_ms": early + 500,
            "type": "seek",
            "payload": {"time_ms": early + 3000},
        },
    ]


async def test_live_kokoro_review_session(
    director_settings: Settings, dbos_schema: str, tmp_path: Path
):
    await _run_session(
        director_settings=director_settings,
        dbos_schema=dbos_schema,
        tmp_path=tmp_path,
        label="announced switch",
        segments=ANNOUNCED_SEGMENTS,
        events_for=_announced_events,
        executor_id="live-review-announced",
        expect_intro_on_b=True,
    )


async def test_live_kokoro_review_unannounced_switch(
    director_settings: Settings, dbos_schema: str, tmp_path: Path
):
    await _run_session(
        director_settings=director_settings,
        dbos_schema=dbos_schema,
        tmp_path=tmp_path,
        label="unannounced switch",
        segments=UNANNOUNCED_SEGMENTS,
        events_for=_unannounced_events,
        executor_id="live-review-unannounced",
        expect_intro_on_b=True,
    )
