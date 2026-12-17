"""Tests for narration in the owner's own voice (docs/contracts/app.md).

Covers: the four endpoints, the durable background word check (including a
simulated server restart mid-check), the capture-kind contract (narration
captures never become messages or director runs), choose/build semantics, and
the export refusal paths shared with test_export.py.

The word check runs with an injected transcriber except for the one ``live``
test at the bottom, which synthesizes real Kokoro clips and runs the real
recogniser.
"""

import asyncio
import json
import os
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select, text
from tests.helpers import (
    create_capture,
    finalize,
    generate_segment,
    probe_duration,
    put_chunk,
)

from studio.capture.storage import ChunkStorage
from studio.core.models import Event, JobOutbox, Revision
from studio.core.services.narration import NarrationCheckRunner
from studio.voice.asr import TranscriptResult

SEGMENT_1 = "The cache keeps generation cheap and steady."
SEGMENT_2 = "We measure speed in tokens per second."


async def _seed_revision(session, *, state: str = "ready", texts=None) -> Revision:
    from studio.core.models import Candidate, Project

    texts = texts or [SEGMENT_1, SEGMENT_2]
    project = Project(
        slug=f"narration-{uuid.uuid4().hex[:8]}", title="Narration test", state="idle"
    )
    session.add(project)
    await session.flush()
    candidate = Candidate(project_id=project.id, title="Narration test")
    session.add(candidate)
    await session.flush()
    rev = Revision(
        candidate_id=candidate.id,
        project_id=project.id,
        number=1,
        state=state,
        duration_ms=10000,
        title="Narration test",
        script=[
            {
                "id": f"line-{index + 1}",
                "written": text_value,
                "spoken": text_value,
                "start_ms": index * 5000,
                "end_ms": (index + 1) * 5000,
                "scene_id": "scene-1",
            }
            for index, text_value in enumerate(texts)
        ],
    )
    session.add(rev)
    await session.flush()
    return rev


async def _recorded_capture(client, tmp_path: Path, name: str = "seg") -> str:
    """A finalized narration capture with one 2 s sine chunk."""
    capture = await create_capture(client, kind="narration")
    capture_id = capture["id"]
    data = generate_segment(tmp_path / f"{name}.webm", seconds=2.0)
    response = await put_chunk(client, capture_id, 0, data, duration_ms=2000, speech_ms=2000)
    assert response.status_code == 200, response.text
    done = await finalize(client, capture_id, last_seq=0)
    assert done.status_code == 200, done.text
    assert done.json()["state"] == "finalized"
    return capture_id


def _fake_transcriber(text_value: str, calls: list | None = None):
    async def fake(audio_path, model):
        if calls is not None:
            calls.append(str(audio_path))
        return TranscriptResult(text=text_value, model=model)

    return fake


def _runner(app, *, transcriber=None, **kwargs) -> NarrationCheckRunner:
    return NarrationCheckRunner(
        app.state.engine,
        app.state.session_factory,
        app.state.settings,
        app.state.storage,
        transcriber=transcriber,
        poll_interval_s=0.05,
        **kwargs,
    )


async def _wait_for_check(db_session, take_id: str, timeout_s: float = 10.0) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        state = (
            await db_session.execute(
                text("SELECT state FROM narration_take WHERE id = :tid"), {"tid": take_id}
            )
        ).scalar_one_or_none()
        if state is not None and state != "checking":
            return state
        await asyncio.sleep(0.05)
    pytest.fail(f"take {take_id} still checking after {timeout_s}s")


async def test_narration_capture_kind_is_accepted(client, tmp_path):
    capture = await create_capture(client, kind="narration")
    assert capture["kind"] == "narration"
    # Other kinds still work; unknown kinds are refused.
    assert (await create_capture(client, kind="note"))["kind"] == "note"
    response = await client.post(
        "/api/captures",
        json={
            "client_id": str(uuid.uuid4()),
            "kind": "whatever",
            "mime_type": "audio/webm;codecs=opus",
            "started_at": datetime.now(UTC).isoformat(),
        },
    )
    assert response.status_code == 422


async def test_take_lifecycle_word_check_choose_build(
    core_client, core_app, db_session, tmp_path, database_url
):
    rev = await _seed_revision(db_session)
    await db_session.commit()
    capture_id = await _recorded_capture(core_client, tmp_path)

    # A narration capture never queues a transcription job (that path would
    # create an owner message and a director run).
    jobs = (
        await db_session.execute(
            text("SELECT count(*) FROM transcription_job WHERE capture_id = :cid"),
            {"cid": capture_id},
        )
    ).scalar_one()
    messages = (
        await db_session.execute(
            text("SELECT count(*) FROM message WHERE capture_id = :cid"), {"cid": capture_id}
        )
    ).scalar_one()
    assert jobs == 0 and messages == 0

    # POST takes -> 201 checking; same capture again -> same take.
    created = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": capture_id, "segment_id": "line-1"},
    )
    assert created.status_code == 201, created.text
    take = created.json()
    assert take["state"] == "checking"
    assert take["media_url"] == f"/api/captures/{capture_id}/audio"
    assert take["duration_ms"] == 2000
    repeat = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": capture_id, "segment_id": "line-1"},
    )
    assert repeat.status_code == 200
    assert repeat.json()["id"] == take["id"]

    # Bad inputs are refused in plain words.
    unknown_segment = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": capture_id, "segment_id": "line-9"},
    )
    assert unknown_segment.status_code == 422
    other = await create_capture(core_client, kind="note")
    note_take = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": other["id"], "segment_id": "line-1"},
    )
    assert note_take.status_code == 422
    not_finalized = await create_capture(core_client, kind="narration")
    early = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": not_finalized["id"], "segment_id": "line-1"},
    )
    assert early.status_code == 409

    # The background check with a recogniser that hears the script exactly.
    calls: list = []
    runner = _runner(core_app, transcriber=_fake_transcriber(SEGMENT_1, calls))
    assert await runner.drain_once(limit=4) == 1
    fetched = await core_client.get(f"/api/revisions/{rev.id}/narration")
    assert fetched.status_code == 200
    narration = fetched.json()
    assert narration["revision_id"] == str(rev.id)
    assert [s["segment_id"] for s in narration["segments"]] == ["line-1", "line-2"]
    line1 = narration["segments"][0]
    assert line1["text"] == SEGMENT_1
    assert line1["takes"][0]["state"] == "ok"
    assert line1["takes"][0]["heard"] == SEGMENT_1
    assert line1["takes"][0]["differences"] == []
    assert line1["takes"][0]["problem"] is None
    assert await asyncio.to_thread(Path(calls[0]).is_file)  # checked the joined capture audio
    assert narration["missing"] == 2 and narration["ready"] is False
    assert narration["result_revision_id"] is None

    # A take that differs is still choosable: the owner decides.
    capture2 = await _recorded_capture(core_client, tmp_path, name="seg2")
    wrong = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": capture2, "segment_id": "line-1"},
    )
    assert wrong.status_code == 201
    runner2 = _runner(
        core_app, transcriber=_fake_transcriber("The cache keeps generation expensive and steady.")
    )
    await runner2.drain_once(limit=4)
    after = (await core_client.get(f"/api/revisions/{rev.id}/narration")).json()
    wrong_take = after["segments"][0]["takes"][1]
    assert wrong_take["state"] == "differs"
    assert wrong_take["differences"] == [{"expected": "cheap", "heard": "expensive"}]

    # Choose, then build.
    chosen = await core_client.post(
        f"/api/revisions/{rev.id}/narration/choose",
        json={"segment_id": "line-1", "take_id": take["id"]},
    )
    assert chosen.status_code == 200
    assert chosen.json()["segments"][0]["chosen_take_id"] == take["id"]
    assert chosen.json()["missing"] == 1

    # Back to the synthetic voice.
    reverted = await core_client.post(
        f"/api/revisions/{rev.id}/narration/choose",
        json={"segment_id": "line-1", "take_id": None},
    )
    assert reverted.json()["segments"][0]["chosen_take_id"] is None
    assert reverted.json()["missing"] == 2

    # Build without a chosen take -> 409 nothing_chosen.
    nothing = await core_client.post(f"/api/revisions/{rev.id}/narration/build")
    assert nothing.status_code == 409
    assert nothing.json()["error"]["code"] == "nothing_chosen"

    await core_client.post(
        f"/api/revisions/{rev.id}/narration/choose",
        json={"segment_id": "line-1", "take_id": take["id"]},
    )
    built = await core_client.post(f"/api/revisions/{rev.id}/narration/build")
    assert built.status_code == 202, built.text
    summary = built.json()
    assert summary["state"] == "queued"
    assert summary["id"] != str(rev.id)
    outbox = (
        (await db_session.execute(select(JobOutbox).where(JobOutbox.job_type == "start_revise")))
        .scalars()
        .all()
    )
    assert len(outbox) == 1
    assert str(outbox[0].target_id) == summary["id"]
    result = (await core_client.get(f"/api/revisions/{rev.id}/narration")).json()
    assert result["result_revision_id"] == summary["id"]

    events = (
        (
            await db_session.execute(
                select(Event).where(Event.name == "narration.updated").order_by(Event.seq.asc())
            )
        )
        .scalars()
        .all()
    )
    assert len(events) >= 3  # take created, checks finished, choice, build


async def test_check_survives_server_restart(core_client, core_app, db_session, tmp_path):
    """A check interrupted by a restart is recovered, never lost."""
    rev = await _seed_revision(db_session)
    await db_session.commit()
    capture_id = await _recorded_capture(core_client, tmp_path)
    created = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": capture_id, "segment_id": "line-1"},
    )
    take_id = created.json()["id"]

    # Simulate a crash mid-check: the row stays marked running forever.
    await db_session.execute(
        text("UPDATE narration_take SET check_state = 'running' WHERE id = :tid"),
        {"tid": take_id},
    )
    await db_session.commit()

    # "Restart": a brand-new runner over the same database.
    runner = _runner(core_app, transcriber=_fake_transcriber(SEGMENT_1))
    await runner.start()
    try:
        state = await _wait_for_check(db_session, take_id)
    finally:
        await runner.stop()
    assert state == "ok"
    narration = (await core_client.get(f"/api/revisions/{rev.id}/narration")).json()
    assert narration["segments"][0]["takes"][0]["state"] == "ok"


async def test_check_retries_transient_errors_then_fails(
    core_client, core_app, db_session, tmp_path
):
    rev = await _seed_revision(db_session)
    await db_session.commit()
    capture_id = await _recorded_capture(core_client, tmp_path)
    created = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": capture_id, "segment_id": "line-1"},
    )
    take_id = created.json()["id"]

    async def boom(audio_path, model):
        raise RuntimeError("recogniser is down")

    runner = _runner(core_app, transcriber=boom, max_attempts=2)
    assert await runner.drain_once(limit=1) == 1  # attempt 1: requeued
    assert await runner.drain_once(limit=1) == 1  # attempt 2: failed for good
    row = (
        await db_session.execute(
            text(
                "SELECT state, check_state, problem, check_attempts "
                "FROM narration_take WHERE id = :tid"
            ),
            {"tid": take_id},
        )
    ).one()
    assert row.state == "failed"
    assert row.check_state == "failed"
    assert row.check_attempts == 2
    assert "recogniser is down" in row.problem


async def test_check_without_audio_fails_in_plain_words(
    core_client, core_app, db_session, tmp_path
):
    rev = await _seed_revision(db_session)
    await db_session.commit()
    capture_id = await _recorded_capture(core_client, tmp_path)
    created = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": capture_id, "segment_id": "line-1"},
    )
    take_id = created.json()["id"]
    joined = ChunkStorage(core_app.state.settings.media_dir).joined_audio_path(
        uuid.UUID(capture_id)
    )
    joined.unlink(missing_ok=True)

    runner = _runner(core_app, transcriber=_fake_transcriber(SEGMENT_1))
    assert await runner.drain_once(limit=1) == 1
    row = (
        await db_session.execute(
            text("SELECT state, problem FROM narration_take WHERE id = :tid"), {"tid": take_id}
        )
    ).one()
    assert row.state == "failed"
    assert "audio" in row.problem


async def test_check_without_inference_configured_fails_plainly(
    core_client, core_app, db_session, tmp_path
):
    rev = await _seed_revision(db_session)
    await db_session.commit()
    capture_id = await _recorded_capture(core_client, tmp_path)
    created = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": capture_id, "segment_id": "line-1"},
    )
    take_id = created.json()["id"]

    runner = _runner(core_app)  # no transcriber, core_settings has no inference endpoint
    assert await runner.drain_once(limit=1) == 1
    row = (
        await db_session.execute(
            text("SELECT state, problem FROM narration_take WHERE id = :tid"), {"tid": take_id}
        )
    ).one()
    assert row.state == "failed"
    assert "not configured" in row.problem


def _resolve_base_url() -> str:
    """Live-endpoint base URL: env first, then the local models.json (dev only)."""
    base_url = os.environ.get("STUDIO_INFERENCE_BASE_URL", "").rstrip("/")
    if base_url:
        return base_url
    models_json = Path.home() / ".pi" / "agent" / "models.json"
    if models_json.exists():
        try:
            data = json.loads(models_json.read_text())
            return data.get("providers", {}).get("collective", {}).get("baseUrl", "").rstrip("/")
        except (ValueError, KeyError, AttributeError):
            return ""
    return ""


@pytest.mark.live
async def test_live_kokoro_take_ok_and_wrong_word_differs(
    core_client, core_app, db_session, tmp_path, database_url
):
    """One segment synthesized with Kokoro must check ok; a clip with a wrong
    word (a dropped "not") must differ. Real synthesis, real recogniser."""
    import subprocess

    from pydantic import SecretStr

    from studio.config import Settings
    from studio.voice.client import InferenceClient
    from studio.voice.tts import ScriptSegment, VoiceProfile, synthesize

    base_url = await asyncio.to_thread(_resolve_base_url)
    api_key = os.environ.get("LLMC_API_KEY", "")
    if not base_url or not api_key:
        pytest.skip("no STUDIO_INFERENCE_BASE_URL (or local models.json) or LLMC_API_KEY")

    clean_text = "The numbers matter as much as the words."  # heard verbatim by the recogniser
    expected_not = "Attention does not need to recompute old tokens."
    spoken_without_not = "Attention does need to recompute old tokens."
    rev = await _seed_revision(db_session, texts=[clean_text, expected_not])
    await db_session.commit()

    inference = InferenceClient(base_url, api_key, max_retries=1)
    profile = VoiceProfile(model="kokoro-82m", voice="af_heart")

    async def upload_clip(text_to_speak: str, name: str) -> str:
        result = await synthesize(
            inference,
            [ScriptSegment(id="seg", written=text_to_speak)],
            profile,
            out_dir=tmp_path / name,
        )
        webm = tmp_path / f"{name}.webm"
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(result.joined_path),
                "-c:a",
                "libopus",
                "-f",
                "webm",
                str(webm),
            ],
            check=True,
        )
        data = await asyncio.to_thread(webm.read_bytes)
        capture = await create_capture(core_client, kind="narration")
        capture_id = capture["id"]
        duration_ms = int(await asyncio.to_thread(probe_duration, webm) * 1000)
        response = await put_chunk(
            core_client, capture_id, 0, data, duration_ms=duration_ms, speech_ms=duration_ms
        )
        assert response.status_code == 200, response.text
        done = await finalize(core_client, capture_id, last_seq=0)
        assert done.status_code == 200, done.text
        assert done.json()["state"] == "finalized"
        return capture_id

    clean_capture = await upload_clip(clean_text, "clean")
    wrong_capture = await upload_clip(spoken_without_not, "wrong")
    clean_take = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": clean_capture, "segment_id": "line-1"},
    )
    assert clean_take.status_code == 201, clean_take.text
    wrong_take = await core_client.post(
        f"/api/revisions/{rev.id}/narration/takes",
        json={"capture_id": wrong_capture, "segment_id": "line-2"},
    )
    assert wrong_take.status_code == 201, wrong_take.text

    live_settings = Settings(
        database_url=database_url,
        media_dir=core_app.state.settings.media_dir,
        inference_base_url=base_url,
        inference_api_key=SecretStr(api_key),
    )
    runner = NarrationCheckRunner(
        core_app.state.engine,
        core_app.state.session_factory,
        live_settings,
        ChunkStorage(core_app.state.settings.media_dir),
        poll_interval_s=0.25,
    )
    assert await runner.drain_once(limit=2) == 2

    narration = (await core_client.get(f"/api/revisions/{rev.id}/narration")).json()
    line1, line2 = narration["segments"]
    assert line1["takes"][0]["state"] == "ok", line1["takes"][0]
    assert line2["takes"][0]["state"] == "differs", line2["takes"][0]
    assert any(d["expected"] == "not" for d in line2["takes"][0]["differences"]), line2["takes"][0][
        "differences"
    ]
