"""Live triage-listens test: the real note.wav plus four written notes end to end.

For every note the test prints the reply, any question card, and the stored
style wishes, then checks the three guarantees from real use:
- no owner name in any owner-facing text (messages, cards, project/task titles);
- a question only when the note does not answer it and it changes the work;
- style wishes stored with the project word for word.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import os
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from tests.director.test_live_director import (
    LOOKUP_NOTE_TEXT,
    _resolve_live_creds,
    _wav_to_webm_chunks,
)

from studio.app import create_app
from studio.config import Settings
from studio.director.db import get_sync_engine
from studio.director.intake import DirectorWorker

pytestmark = pytest.mark.live

# A recorded owner note for the live test; set STUDIO_LIVE_NOTE_WAV to its path (never committed).
NOTE_WAV = Path(os.environ.get("STUDIO_LIVE_NOTE_WAV", "/nonexistent/note.wav"))
NOTE_WAV_AVAILABLE = NOTE_WAV.is_file()

OWNER_NAME_RE = re.compile(r"\bDavid\b")

QUESTIONS_NEED_NOTE = (
    "Start a project on transformer efficiency. I have not decided which "
    "efficiency angle matters to me yet, and the answer changes what we build "
    "first, so ask me which one to start with."
)
TWO_TOPICS_NOTE = (
    "Two separate topics tonight: start one project on speculative decoding in "
    "vLLM, and another project on how mixture-of-experts routers balance load. "
    "Keep them as two separate projects."
)
STYLE_WISH_NOTE = (
    "Explain paged attention like I am new to it. "
    "I'd like a short video that makes it click for me. "
    "Don't just read me a spec sheet."
)

TRIAGE_TABLES = (
    "director_effect, remark, revision, candidate, claim, source, job_outbox, "
    "transcript, artifact, card, message, task, run, guidance_proposal, "
    "guidance_version, setting, project, capture_event, capture_chunk, "
    "transcription_job, capture"
)


async def _wait_until(cond, timeout_s: float):
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        val = cond()
        if inspect.isawaitable(val):
            val = await val
        if val:
            return val
        await asyncio.sleep(0.5)
    raise TimeoutError(f"timed out after {timeout_s}s waiting for condition")


def _scalar(eng, sql: str, **params):
    with eng.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


async def _run_note_live(
    *,
    label: str,
    settings: Settings,
    prepare,
    wait_for,
    timeout_s: float,
):
    """Run one note through the real path with its own worker and DBOS schema."""
    schema = f"dbos_live_{uuid.uuid4().hex[:8]}"
    worker = DirectorWorker(
        settings, executor_id=f"listens-{uuid.uuid4().hex[:6]}", dbos_schema=schema
    )
    eng = get_sync_engine(settings.database_url)
    await worker.start()
    try:
        await prepare()
        await _wait_until(wait_for, timeout_s)
        with eng.connect() as conn:
            replies = [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT id, project_id, text FROM message "
                        "WHERE role = 'director' ORDER BY created_at"
                    )
                ).mappings()
            ]
            cards = [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT id, project_id, kind, state, payload FROM card ORDER BY created_at"
                    )
                ).mappings()
            ]
            wishes = [
                dict(r)
                for r in conn.execute(
                    text(
                        "SELECT project_id, content FROM artifact "
                        "WHERE kind = 'style_wishes' ORDER BY created_at"
                    )
                ).mappings()
            ]
            projects = [
                dict(r)
                for r in conn.execute(
                    text("SELECT id, title, goal FROM project ORDER BY created_at")
                ).mappings()
            ]
            tasks = [
                dict(r) for r in conn.execute(text("SELECT project_id, title FROM task")).mappings()
            ]
        print(f"\n===== {label} =====")
        for msg in replies:
            print(f"REPLY: {msg['text']}")
        question_cards = [c for c in cards if c["kind"] == "question"]
        for c in question_cards:
            print(f"QUESTION CARD ({c['state']}): {c['payload']}")
        if not question_cards:
            print("QUESTION CARD: (none)")
        for w in wishes:
            print(f"STORED WISHES (project {str(w['project_id'])[:8]}): {w['content']['wishes']}")
        if not wishes:
            print("STORED WISHES: (none)")
        for p in projects:
            print(f"PROJECT: {p['title']} | goal: {p['goal']}")
        # Guarantee 1: the owner's name never reaches owner-facing text.
        for blob in [
            *[m["text"] for m in replies],
            *[str(c["payload"]) for c in cards],
            *[p["title"] for p in projects],
            *[p["goal"] for p in projects],
            *[t["title"] for t in tasks],
        ]:
            assert not OWNER_NAME_RE.search(blob), (
                f"{label}: owner name in owner-facing text: {blob!r}"
            )
        return {
            "replies": replies,
            "question_cards": question_cards,
            "wishes": wishes,
            "projects": projects,
        }
    finally:
        await worker.stop(destroy_dbos=True)


async def test_live_triage_listens_all_notes(director_settings: Settings, tmp_path: Path):
    assert NOTE_WAV_AVAILABLE, f"real note missing: {NOTE_WAV}"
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
    eng = get_sync_engine(live_settings.database_url)
    work_dir = tmp_path / "audio"
    work_dir.mkdir(parents=True)

    async def _reset():
        with eng.begin() as conn:
            conn.execute(text(f"TRUNCATE {TRIAGE_TABLES} CASCADE"))

    async def _post_text(note: str):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as http:
            resp = await http.post("/api/messages", json={"text": note})
            assert resp.status_code == 201, resp.text

    async def _reply_exists():
        return (
            int(_scalar(eng, "SELECT count(*) FROM message WHERE role = 'director'")) >= 1
            and int(_scalar(eng, "SELECT count(*) FROM artifact WHERE kind = 'triage'")) >= 1
        )

    async def _upload_capture():
        chunks = _wav_to_webm_chunks(NOTE_WAV, work_dir)
        chunk_dur_ms = 6000
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as http:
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
            fin = await http.post(
                f"/api/captures/{capture_id}/finalize",
                json={"last_seq": len(chunks) - 1, "accept_gaps": False},
            )
            assert fin.status_code == 200, fin.text

    async def _capture_triaged():
        state = _scalar(eng, "SELECT state FROM transcription_job ORDER BY created_at DESC LIMIT 1")
        if state != "done":
            return False
        return (
            int(_scalar(eng, "SELECT count(*) FROM message WHERE role = 'director'")) >= 1
            and int(_scalar(eng, "SELECT count(*) FROM artifact WHERE kind = 'triage'")) >= 1
        )

    try:
        # 1) The real 25 s note.wav through capture -> ASR -> triage.
        await _reset()
        capture = await _run_note_live(
            label="note.wav (real capture)",
            settings=live_settings,
            prepare=_upload_capture,
            wait_for=_capture_triaged,
            timeout_s=600.0,
        )
        assert capture["replies"], "no reply for note.wav"
        assert not capture["question_cards"], (
            "note.wav answers its own questions; a question card is not allowed: "
            f"{capture['question_cards']}"
        )

        # 2) A note that really needs a question.
        await _reset()
        needs_q = await _run_note_live(
            label="needs a question",
            settings=live_settings,
            prepare=lambda: _post_text(QUESTIONS_NEED_NOTE),
            wait_for=_reply_exists,
            timeout_s=300.0,
        )
        assert needs_q["question_cards"], (
            "this note leaves the angle open and asks to be asked; expected a question card"
        )

        # 3) A note that answers everything (and carries style wishes).
        await _reset()
        answers_all = await _run_note_live(
            label="answers everything",
            settings=live_settings,
            prepare=lambda: _post_text(LOOKUP_NOTE_TEXT),
            wait_for=_reply_exists,
            timeout_s=300.0,
        )
        assert not answers_all["question_cards"], (
            "the note answers its own questions; no question is allowed: "
            f"{answers_all['question_cards']}"
        )
        wish_texts = [w for row in answers_all["wishes"] for w in row["content"]["wishes"]]
        assert "I'd like a short video that makes it click for me." in wish_texts
        assert "Don't just read me a spec sheet." in wish_texts

        # 4) Two topics -> two projects.
        await _reset()
        two_topics = await _run_note_live(
            label="two topics",
            settings=live_settings,
            prepare=lambda: _post_text(TWO_TOPICS_NOTE),
            wait_for=_reply_exists,
            timeout_s=300.0,
        )
        assert len(two_topics["projects"]) >= 2, (
            f"expected two separate projects, got {two_topics['projects']}"
        )

        # 5) A pure style wish.
        await _reset()
        style_note = await _run_note_live(
            label="style wish",
            settings=live_settings,
            prepare=lambda: _post_text(STYLE_WISH_NOTE),
            wait_for=_reply_exists,
            timeout_s=300.0,
        )
        wish_texts = [w for row in style_note["wishes"] for w in row["content"]["wishes"]]
        assert "I'd like a short video that makes it click for me." in wish_texts
        assert "Don't just read me a spec sheet." in wish_texts
    finally:
        await app.state.engine.dispose()
