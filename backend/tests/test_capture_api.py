"""Contract tests for the capture API (docs/contracts/capture-api.md)."""

import asyncio
import os
import time
import uuid
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from tests.helpers import (
    create_capture,
    finalize,
    generate_segment,
    probe_duration,
    put_chunk,
    sha256_hex,
    split_chunks,
)


async def test_healthz(client):
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_create_capture_roundtrip_and_client_id_repeat(client):
    client_id = str(uuid.uuid4())
    capture = await create_capture(client, client_id)
    assert capture["state"] == "recording"
    assert capture["next_seq"] == 0
    assert capture["saved_through_ms"] == 0
    assert capture["missing_seqs"] == []
    assert capture["interrupted"] is False
    assert capture["transcription"] is None
    assert capture["device_label"] == "pytest microphone"

    fetched = await client.get(f"/api/captures/{capture['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == capture["id"]

    # Repeating client_id returns the existing capture with 200, not a new row.
    response = await client.post(
        "/api/captures",
        json={
            "client_id": client_id,
            "kind": "note",
            "mime_type": "audio/webm;codecs=opus",
            "started_at": datetime.now(UTC).isoformat(),
        },
    )
    assert response.status_code == 200
    assert response.json()["id"] == capture["id"]


async def test_create_capture_validation(client):
    response = await client.post(
        "/api/captures",
        json={
            "client_id": str(uuid.uuid4()),
            "kind": "bogus",
            "mime_type": "audio/webm;codecs=opus",
            "started_at": datetime.now(UTC).isoformat(),
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_happy_path_single_segment(client, tmp_path):
    segment = generate_segment(tmp_path / "seg.webm", seconds=3.0)
    chunks = [segment[:4000], segment[4000:9000], segment[9000:]]
    capture = await create_capture(client)
    capture_id = capture["id"]
    for seq, chunk in enumerate(chunks):
        response = await put_chunk(client, capture_id, seq, chunk, duration_ms=1000, speech_ms=3000)
        assert response.status_code == 200, response.text
        assert response.json()["duplicate"] is False
    assert (await client.get(f"/api/captures/{capture_id}")).json()["next_seq"] == 3

    response = await finalize(client, capture_id, last_seq=2)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "finalized"
    assert body["transcription"] == "pending"
    assert body["finalized_at"] is not None

    audio = await client.get(f"/api/captures/{capture_id}/audio")
    assert audio.status_code == 200
    assert audio.headers["content-type"] == "audio/ogg"
    assert len(audio.content) > 0


async def test_duplicate_chunk_same_hash(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    first = await put_chunk(client, capture_id, 0, data, duration_ms=1000)
    assert first.status_code == 200
    assert first.json()["duplicate"] is False

    second = await put_chunk(client, capture_id, 0, data, duration_ms=1000)
    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["next_seq"] == first.json()["next_seq"]
    assert second.json()["saved_through_ms"] == 1000

    # Exactly one stored file.
    chunk_files = list((tmp_path / "media" / "captures" / capture_id / "chunks").iterdir())
    assert len(chunk_files) == 1


async def test_duplicate_conflicting_hash(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    assert (await put_chunk(client, capture_id, 0, data)).status_code == 200

    conflict = await put_chunk(client, capture_id, 0, data + b"extra")
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "chunk_conflict"

    stored = (tmp_path / "media" / "captures" / capture_id / "chunks" / "000000.webm").read_bytes()
    assert stored == data  # stored chunk untouched


async def test_hash_header_mismatch_and_missing(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]

    wrong = await put_chunk(client, capture_id, 0, data, sha256=sha256_hex(b"other"))
    assert wrong.status_code == 422
    assert wrong.json()["error"]["code"] == "hash_mismatch"

    missing = await client.put(f"/api/captures/{capture_id}/chunks/0", content=data)
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "missing_hash"

    capture_view = (await client.get(f"/api/captures/{capture_id}")).json()
    assert capture_view["next_seq"] == 0
    assert capture_view["missing_seqs"] == []


async def test_empty_and_oversize_body(client, settings):
    capture = await create_capture(client)
    capture_id = capture["id"]

    empty = await client.put(
        f"/api/captures/{capture_id}/chunks/0",
        content=b"",
        headers={"X-Chunk-Sha256": sha256_hex(b"")},
    )
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "empty_body"

    # Oversize via Content-Length.
    big = b"x" * (settings.max_chunk_bytes + 1)
    response = await client.put(
        f"/api/captures/{capture_id}/chunks/0",
        content=big,
        headers={"X-Chunk-Sha256": sha256_hex(big)},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "chunk_too_large"

    # Oversize via chunked transfer (no Content-Length): the bounded stream read
    # must stop at the cap instead of buffering the whole body.
    async def stream_body():
        yield b"x" * (1024 * 1024)
        yield b"x" * (settings.max_chunk_bytes + 1)

    chunked = await client.put(
        f"/api/captures/{capture_id}/chunks/0",
        content=stream_body(),
        headers={"X-Chunk-Sha256": sha256_hex(b"")},
    )
    assert chunked.status_code == 413


async def test_out_of_order_and_gap(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]

    # seq 2 first: nothing contiguous yet.
    first = await put_chunk(client, capture_id, 2, data, duration_ms=1000)
    assert first.status_code == 200
    assert first.json()["next_seq"] == 0
    assert first.json()["saved_through_ms"] == 0

    view = (await client.get(f"/api/captures/{capture_id}")).json()
    assert view["missing_seqs"] == [0, 1]  # gaps below the highest stored seq

    # seq 0 closes nothing yet; seq 1 completes the run 0..2.
    await put_chunk(client, capture_id, 0, data, duration_ms=1000)
    await put_chunk(client, capture_id, 1, data, duration_ms=1000)
    view = (await client.get(f"/api/captures/{capture_id}")).json()
    assert view["next_seq"] == 3
    assert view["saved_through_ms"] == 3000
    assert view["missing_seqs"] == []


async def test_resume_from_next_seq(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]

    # Simulate a client that lost acks for 0 and 1: it resumes from next_seq.
    await put_chunk(client, capture_id, 1, data, duration_ms=1000)
    view = (await client.get(f"/api/captures/{capture_id}")).json()
    resume_from = view["next_seq"]
    assert resume_from == 0
    for seq in range(resume_from, 3):
        response = await put_chunk(client, capture_id, seq, data, duration_ms=1000)
        assert response.status_code == 200
    view = (await client.get(f"/api/captures/{capture_id}")).json()
    assert view["next_seq"] == 3


async def test_orphan_file_retry_succeeds(client, tmp_path, settings):
    """A crash after rename but before commit leaves an orphan file; retry wins."""
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]

    # Place the chunk file as if a previous request renamed it but died before commit.
    orphan = tmp_path / "media" / "captures" / capture_id / "chunks" / "000000.webm"
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"orphan garbage")

    response = await put_chunk(client, capture_id, 0, data, duration_ms=1000)
    assert response.status_code == 200
    assert orphan.read_bytes() == data  # replaced, not appended or rejected


async def test_finalize_twice_gives_one_job(client, tmp_path, database_url):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)

    first = await finalize(client, capture_id, last_seq=0)
    assert first.status_code == 200
    assert first.json()["state"] == "finalized"
    assert first.json()["transcription"] == "pending"

    second = await finalize(client, capture_id, last_seq=0)
    assert second.status_code == 200
    assert second.json()["state"] == "finalized"
    assert second.json()["transcription"] == "pending"

    engine = create_async_engine(database_url)
    async with engine.connect() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM transcription_job WHERE capture_id = :cid"),
                {"cid": capture_id},
            )
        ).scalar_one()
    await engine.dispose()
    assert count == 1


async def test_two_segments_joined_duration(client, tmp_path):
    seg0 = generate_segment(tmp_path / "seg0.webm", seconds=1.0, frequency=440)
    seg1 = generate_segment(tmp_path / "seg1.webm", seconds=1.0, frequency=880)
    chunks0 = [seg0[:3000], seg0[3000:]]
    chunks1 = [seg1[:2500], seg1[2500:]]
    capture = await create_capture(client)
    capture_id = capture["id"]

    for seq, chunk in enumerate(chunks0):
        response = await put_chunk(
            client, capture_id, seq, chunk, segment=0, duration_ms=500, speech_ms=500
        )
        assert response.status_code == 200
    for offset, chunk in enumerate(chunks1):
        response = await put_chunk(
            client,
            capture_id,
            2 + offset,
            chunk,
            segment=1,
            start_ms=1000 + offset * 500,
            duration_ms=500,
            speech_ms=500,
        )
        assert response.status_code == 200

    response = await finalize(client, capture_id, last_seq=3)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "finalized"
    assert response.json()["saved_through_ms"] == 2000

    audio = await client.get(f"/api/captures/{capture_id}/audio")
    assert audio.status_code == 200
    joined = tmp_path / "joined.ogg"
    joined.write_bytes(audio.content)
    duration = probe_duration(joined)
    # Expected sum is 2.0 s; allow 150 ms of codec tolerance.
    assert abs(duration - 2.0) <= 0.15, f"joined duration {duration:.3f}s drifts past 150 ms"


async def test_finalize_incomplete_gap(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data)
    await put_chunk(client, capture_id, 2, data)

    response = await finalize(client, capture_id, last_seq=2)
    assert response.status_code == 409
    body = response.json()["error"]
    assert body["code"] == "incomplete"
    assert body["missing_seqs"] == [1]


async def test_finalize_rejects_when_highest_below_last_seq(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data)

    # No internal gaps, but the client claims seqs the server never stored.
    response = await finalize(client, capture_id, last_seq=5)
    assert response.status_code == 409
    body = response.json()["error"]
    assert body["code"] == "incomplete"
    assert body["missing_seqs"] == [1, 2, 3, 4, 5]
    assert body["highest_seq"] == 0


async def test_finalize_incomplete_stays_recording(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data)
    await finalize(client, capture_id, last_seq=3)
    view = (await client.get(f"/api/captures/{capture_id}")).json()
    assert view["state"] == "recording"


async def test_silent_capture_gives_no_speech_and_no_job(client, tmp_path, database_url):
    silence = generate_segment(tmp_path / "silence.webm", seconds=2.0, kind="silence")
    capture = await create_capture(client)
    capture_id = capture["id"]
    # Split proportionally: opus compresses silence to a very small file, so a
    # fixed byte offset could yield an empty (and correctly rejected) chunk.
    for seq, chunk in enumerate(split_chunks(silence, 2)):
        response = await put_chunk(client, capture_id, seq, chunk, duration_ms=1000, speech_ms=0)
        assert response.status_code == 200

    response = await finalize(client, capture_id, last_seq=1)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "no_speech"
    assert body["transcription"] is None

    engine = create_async_engine(database_url)
    async with engine.connect() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM transcription_job WHERE capture_id = :cid"),
                {"cid": capture_id},
            )
        ).scalar_one()
    await engine.dispose()
    assert count == 0

    # Raw files are kept until an explicit purge (contract rule 5).
    chunks_dir = tmp_path / "media" / "captures" / capture_id / "chunks"
    assert sorted(p.name for p in chunks_dir.iterdir()) == ["000000.webm", "000001.webm"]


async def test_client_speech_overrides_server_silence(client, tmp_path):
    """Client meter heard speech but the server finds none: file it anyway."""
    silence = generate_segment(tmp_path / "silence.webm", seconds=2.0, kind="silence")
    capture = await create_capture(client)
    capture_id = capture["id"]
    response = await put_chunk(client, capture_id, 0, silence, duration_ms=2000, speech_ms=1500)
    assert response.status_code == 200

    response = await finalize(client, capture_id, last_seq=0)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "finalized"
    assert body["transcription"] == "pending"


async def test_transient_join_failure_keeps_processing_and_recovers(
    tmp_path, database_url, settings
):
    """Under rule 6, transient join failure stays processing with attempts/error and recovers."""
    from studio.app import create_app
    from studio.capture.storage import StorageError

    app = create_app(settings)
    app.state.finalize_runner.base_backoff_s = 60.0
    real_assemble = app.state.storage.assemble

    async def failing_assemble(*args, **kwargs):
        raise StorageError("simulated join failure")

    app.state.storage.assemble = failing_assemble
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as http_client:
            capture = await create_capture(http_client)
            capture_id = capture["id"]
            data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
            await put_chunk(http_client, capture_id, 0, data, duration_ms=1000, speech_ms=0)

            response = await finalize(http_client, capture_id, last_seq=0)
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["state"] == "processing"
            assert body["transcription"] is None
            assert (await http_client.get(f"/api/captures/{capture_id}/audio")).status_code == 404

            engine = create_async_engine(database_url)
            async with engine.connect() as conn:
                row = (
                    await conn.execute(
                        text("SELECT join_attempts, join_last_error FROM capture WHERE id = :cid"),
                        {"cid": capture_id},
                    )
                ).one()
            await engine.dispose()
            assert row.join_attempts >= 1
            assert "simulated join failure" in (row.join_last_error or "")

            app.state.storage.assemble = real_assemble
            recovered = await finalize(http_client, capture_id, last_seq=0)
            assert recovered.status_code == 200, recovered.text
            assert recovered.json()["state"] == "finalized"
            assert recovered.json()["transcription"] == "pending"
            assert (await http_client.get(f"/api/captures/{capture_id}/audio")).status_code == 200
            assert (
                tmp_path / "media" / "captures" / capture_id / "chunks" / "000000.webm"
            ).is_file()
    finally:
        await app.state.finalize_runner.stop()
        await app.state.engine.dispose()


async def test_discard_keeps_files_and_purge_rules(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data, duration_ms=1000)

    # Purge is refused while recording or finalized.
    assert (await client.delete(f"/api/captures/{capture_id}/audio")).status_code == 409

    response = await client.post(f"/api/captures/{capture_id}/discard")
    assert response.status_code == 200
    assert response.json()["state"] == "discarded"
    # Discard keeps the raw files.
    assert (tmp_path / "media" / "captures" / capture_id / "chunks" / "000000.webm").is_file()

    purged = await client.delete(f"/api/captures/{capture_id}/audio")
    assert purged.status_code == 204
    assert not (tmp_path / "media" / "captures" / capture_id).exists()

    # Idempotent: purging again is fine.
    assert (await client.delete(f"/api/captures/{capture_id}/audio")).status_code == 204


async def test_finalize_blocks_purge(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)
    await finalize(client, capture_id, last_seq=0)
    assert (await client.delete(f"/api/captures/{capture_id}/audio")).status_code == 409


async def test_events_dedupe_and_lifecycle(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]

    events = [
        {"client_seq": 1, "at_ms": 0, "type": "candidate", "payload": {"id": "a"}},
        {"client_seq": 2, "at_ms": 500, "type": "play", "payload": {}},
    ]
    response = await client.post(f"/api/captures/{capture_id}/events", json={"events": events})
    assert response.status_code == 200
    assert response.json() == {"accepted": 2, "duplicates": 0}

    # Same client_seq again: deduped, not double-counted.
    repeat = await client.post(
        f"/api/captures/{capture_id}/events",
        json={
            "events": [events[0], {"client_seq": 3, "at_ms": 900, "type": "seek", "payload": {}}]
        },
    )
    assert repeat.status_code == 200
    assert repeat.json() == {"accepted": 1, "duplicates": 1}

    bad_type = await client.post(
        f"/api/captures/{capture_id}/events",
        json={"events": [{"client_seq": 4, "at_ms": 0, "type": "nope", "payload": {}}]},
    )
    assert bad_type.status_code == 422

    await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)
    await finalize(client, capture_id, last_seq=0)
    after = await client.post(
        f"/api/captures/{capture_id}/events",
        json={"events": [{"client_seq": 9, "at_ms": 0, "type": "play", "payload": {}}]},
    )
    assert after.status_code == 409
    assert after.json()["error"]["code"] == "not_recording"


async def test_bad_origin(client):
    response = await client.post(
        "/api/captures",
        json={
            "client_id": str(uuid.uuid4()),
            "kind": "note",
            "mime_type": "audio/webm;codecs=opus",
            "started_at": datetime.now(UTC).isoformat(),
        },
        headers={"Origin": "http://evil.example"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "bad_origin"

    data = b"not really audio, but the origin check happens before anything else"
    capture = await create_capture(client)
    chunk_response = await client.put(
        f"/api/captures/{capture['id']}/chunks/0",
        content=data,
        headers={"Origin": "http://evil.example", "X-Chunk-Sha256": sha256_hex(data)},
    )
    assert chunk_response.status_code == 403

    allowed = await client.put(
        f"/api/captures/{capture['id']}/chunks/0",
        content=data,
        headers={"Origin": "http://testserver", "X-Chunk-Sha256": sha256_hex(data)},
    )
    assert allowed.status_code == 200


async def test_concurrent_same_seq_same_hash(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]

    responses = await asyncio.gather(
        put_chunk(client, capture_id, 0, data, duration_ms=1000),
        put_chunk(client, capture_id, 0, data, duration_ms=1000),
    )
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    duplicates = sorted(r.json()["duplicate"] for r in responses)
    assert duplicates == [False, True]  # one stored, one acknowledged duplicate

    chunk_files = list((tmp_path / "media" / "captures" / capture_id / "chunks").iterdir())
    assert len(chunk_files) == 1
    assert chunk_files[0].read_bytes() == data


async def test_concurrent_same_seq_conflicting_hash(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]

    responses = await asyncio.gather(
        put_chunk(client, capture_id, 0, data),
        put_chunk(client, capture_id, 0, data + b"different"),
    )
    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200, 409]
    # Either request may win the row lock; the contract only requires one 200,
    # one 409, and that the stored chunk is never overwritten. Assert the
    # acknowledged (200) payload is exactly what is stored, byte for byte.
    winner_index = next(i for i, r in enumerate(responses) if r.status_code == 200)
    loser = responses[1 - winner_index]
    assert loser.json()["error"]["code"] == "chunk_conflict"
    expected_stored = data if winner_index == 0 else data + b"different"
    stored = (tmp_path / "media" / "captures" / capture_id / "chunks" / "000000.webm").read_bytes()
    assert stored == expected_stored


async def test_finalize_races_with_late_chunk(client, tmp_path):
    """Finalize and a late chunk lock the same row: no corruption, no lost row."""
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)

    finish, late = await asyncio.gather(
        finalize(client, capture_id, last_seq=0),
        put_chunk(client, capture_id, 1, data, duration_ms=1000, speech_ms=1000),
    )
    # Either finalize grabbed the lock first (200 finalized, late chunk 409 not_recording),
    # or the late chunk committed seq=1 first (finalize(last_seq=0) -> 409 more_audio_exists).
    if late.status_code == 409:
        assert finish.status_code == 200, finish.text
        view = (await client.get(f"/api/captures/{capture_id}")).json()
        assert view["state"] == "finalized"
    else:
        assert late.status_code == 200
        assert finish.status_code == 409
        assert finish.json()["error"]["code"] == "more_audio_exists"
        assert (tmp_path / "media" / "captures" / capture_id / "chunks" / "000001.webm").is_file()
        second = await finalize(client, capture_id, last_seq=1)
        assert second.status_code == 200
        assert second.json()["state"] == "finalized"


async def test_interrupted_flag(client, tmp_path, database_url):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data, duration_ms=1000)

    engine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE capture SET last_activity_at = now() - interval '120 seconds'")
        )
    await engine.dispose()

    view = (await client.get(f"/api/captures/{capture_id}")).json()
    assert view["interrupted"] is True

    listing = (await client.get("/api/captures", params={"interrupted": "true"})).json()
    assert [c["id"] for c in listing["captures"]] == [capture_id]
    listing = (await client.get("/api/captures", params={"interrupted": "false"})).json()
    assert capture_id not in [c["id"] for c in listing["captures"]]

    await put_chunk(client, capture_id, 1, data, duration_ms=1000)
    view = (await client.get(f"/api/captures/{capture_id}")).json()
    assert view["interrupted"] is False  # activity resumed

    await finalize(client, capture_id, last_seq=1)
    view = (await client.get(f"/api/captures/{capture_id}")).json()
    assert view["interrupted"] is False  # only recording captures can be interrupted


async def test_list_newest_first_and_state_filter(client, database_url):
    older = await create_capture(client)
    # Force a distinct, older started_at.
    engine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE capture SET started_at = :started WHERE id = :cid"),
            {"started": datetime.now(UTC) - timedelta(hours=1), "cid": older["id"]},
        )
    await engine.dispose()

    newer = await create_capture(client)
    listing = (await client.get("/api/captures")).json()
    assert [c["id"] for c in listing["captures"]] == [newer["id"], older["id"]]

    filtered = (await client.get("/api/captures", params={"state": "recording"})).json()
    assert len(filtered["captures"]) == 2
    filtered = (await client.get("/api/captures", params={"state": "finalized"})).json()
    assert filtered["captures"] == []


async def test_not_found_and_bad_params(client):
    unknown = str(uuid.uuid4())
    assert (await client.get(f"/api/captures/{unknown}")).status_code == 404
    assert (
        await client.post(f"/api/captures/{unknown}/finalize", json={"last_seq": 0})
    ).status_code == 404
    assert (
        await client.put(
            f"/api/captures/{unknown}/chunks/0",
            content=b"x",
            headers={"X-Chunk-Sha256": sha256_hex(b"x")},
        )
    ).status_code == 404
    assert (await client.get("/api/captures/not-a-uuid")).status_code == 422
    capture = await create_capture(client)
    assert (
        await client.put(f"/api/captures/{capture['id']}/chunks/-1", content=b"x")
    ).status_code == 422


async def test_audio_before_finalize_and_chunks_after(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)

    assert (await client.get(f"/api/captures/{capture_id}/audio")).status_code == 404

    await finalize(client, capture_id, last_seq=0)
    # A new chunk after finalize is rejected...
    late = await put_chunk(client, capture_id, 1, data, duration_ms=1000)
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "not_recording"
    # ...but an identical duplicate is still acknowledged.
    duplicate = await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True


async def test_discard_idempotent_and_state_rules(client):
    capture = await create_capture(client)
    capture_id = capture["id"]
    first = await client.post(f"/api/captures/{capture_id}/discard")
    assert first.status_code == 200
    second = await client.post(f"/api/captures/{capture_id}/discard")
    assert second.status_code == 200
    assert second.json()["state"] == "discarded"


async def test_late_chunk_after_discard_gets_gone(client, tmp_path):
    """Walk item #1: an upload in flight when the owner discards.

    The discard itself answers 200; a chunk PUT that lands afterwards gets
    410 capture_discarded (not 409), so the client can treat it as done.
    The late chunk is never stored, and an identical duplicate of a chunk
    stored before the discard is still acknowledged.
    """
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    first = await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)
    assert first.status_code == 200

    discarded = await client.post(f"/api/captures/{capture_id}/discard")
    assert discarded.status_code == 200
    assert discarded.json()["state"] == "discarded"

    late = await put_chunk(client, capture_id, 1, data, duration_ms=1000, speech_ms=1000)
    assert late.status_code == 410, late.text
    assert late.json()["error"]["code"] == "capture_discarded"

    view = (await client.get(f"/api/captures/{capture_id}")).json()
    assert view["state"] == "discarded"
    assert view["next_seq"] == 1
    assert not (tmp_path / "media" / "captures" / capture_id / "chunks" / "000001.webm").exists()

    # The pre-discard chunk is untouched and still idempotent.
    duplicate = await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True


async def test_concurrent_finalize_is_safe(client, app, tmp_path, database_url, monkeypatch):
    segment = generate_segment(tmp_path / "seg.webm", seconds=10.0)
    chunks = split_chunks(segment, 10)
    capture = await create_capture(client)
    capture_id = capture["id"]
    for seq, chunk in enumerate(chunks):
        response = await put_chunk(client, capture_id, seq, chunk, duration_ms=1000, speech_ms=1000)
        assert response.status_code == 200, response.text

    real_assemble = app.state.storage.assemble
    assemble_calls = 0

    async def counting_assemble(capture_id_arg, chunk_list):
        nonlocal assemble_calls
        assemble_calls += 1
        await asyncio.sleep(0.05)
        return await real_assemble(capture_id_arg, chunk_list)

    monkeypatch.setattr(app.state.storage, "assemble", counting_assemble)
    responses = await asyncio.gather(
        *(finalize(client, capture_id, last_seq=len(chunks) - 1) for _ in range(5))
    )
    assert assemble_calls == 1, "advisory lock + runner must run only one join"
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    for response in responses:
        assert response.json()["state"] == "finalized"
        assert response.json()["transcription"] == "pending"

    engine = create_async_engine(database_url)
    async with engine.connect() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM transcription_job WHERE capture_id = :cid"),
                {"cid": capture_id},
            )
        ).scalar_one()
    await engine.dispose()
    assert count == 1

    audio = await client.get(f"/api/captures/{capture_id}/audio")
    assert audio.status_code == 200
    joined = tmp_path / "joined.ogg"
    joined.write_bytes(audio.content)
    duration = probe_duration(joined)
    assert abs(duration - 10.0) <= 0.2, f"joined duration {duration:.3f}s is not 10.0s"


async def test_late_chunk_rejected_once_processing_starts(client, app, tmp_path, monkeypatch):
    """Step one freezes the chunk set as processing; new chunks during step two return 409."""
    segment = generate_segment(tmp_path / "seg.webm", seconds=2.0)
    chunks = split_chunks(segment, 2)
    capture = await create_capture(client)
    capture_id = capture["id"]
    response = await put_chunk(client, capture_id, 0, chunks[0], duration_ms=1000, speech_ms=1000)
    assert response.status_code == 200

    real_assemble = app.state.storage.assemble
    started = asyncio.Event()
    gate = asyncio.Event()

    async def hooked_assemble(capture_id_arg, chunk_list):
        started.set()
        await gate.wait()
        return await real_assemble(capture_id_arg, chunk_list)

    monkeypatch.setattr(app.state.storage, "assemble", hooked_assemble)
    finisher = asyncio.create_task(finalize(client, capture_id, last_seq=0))
    try:
        await started.wait()
        late = await put_chunk(client, capture_id, 1, chunks[1], duration_ms=1000, speech_ms=1000)
        assert late.status_code == 409, late.text
        assert late.json()["error"]["code"] == "not_recording"
        assert late.json()["error"]["state"] == "processing"
    finally:
        gate.set()
    response = await finisher
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "finalized"
    assert response.json()["next_seq"] == 1

    audio = await client.get(f"/api/captures/{capture_id}/audio")
    assert audio.status_code == 200
    joined = tmp_path / "joined-frozen.ogg"
    joined.write_bytes(audio.content)
    duration = probe_duration(joined)
    assert duration > 0.5


async def test_accept_gaps_middle_chunk_missing(client, tmp_path):
    segment = generate_segment(tmp_path / "seg.webm", seconds=3.0)
    chunks = split_chunks(segment, 3)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, chunks[0], duration_ms=1000, speech_ms=1000)
    await put_chunk(client, capture_id, 2, chunks[2], duration_ms=1000, speech_ms=1000)

    response = await client.post(
        f"/api/captures/{capture_id}/finalize",
        json={"last_seq": 2, "accept_gaps": True},
    )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "finalized"
    assert response.json()["missing_seqs"] == [1]
    audio = await client.get(f"/api/captures/{capture_id}/audio")
    assert audio.status_code == 200
    assert len(audio.content) > 0


async def test_accept_gaps_missing_header_segment_keeps_other_segment(client, tmp_path):
    seg0 = generate_segment(tmp_path / "seg0.webm", seconds=1.0, frequency=440)
    seg1 = generate_segment(tmp_path / "seg1.webm", seconds=1.0, frequency=880)
    chunks0 = split_chunks(seg0, 2)
    chunks1 = split_chunks(seg1, 2)
    capture = await create_capture(client)
    capture_id = capture["id"]
    # seq 0 of segment 0 is missing: the remaining chunk has no webm header.
    await put_chunk(
        client, capture_id, 1, chunks0[1], segment=0, start_ms=500, duration_ms=500, speech_ms=500
    )
    await put_chunk(
        client, capture_id, 2, chunks1[0], segment=1, start_ms=1000, duration_ms=500, speech_ms=500
    )
    await put_chunk(
        client, capture_id, 3, chunks1[1], segment=1, start_ms=1500, duration_ms=500, speech_ms=500
    )

    response = await client.post(
        f"/api/captures/{capture_id}/finalize",
        json={"last_seq": 3, "accept_gaps": True},
    )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "finalized"
    assert response.json()["missing_seqs"] == [0]
    audio = await client.get(f"/api/captures/{capture_id}/audio")
    assert audio.status_code == 200
    joined = tmp_path / "joined-seg1.ogg"
    joined.write_bytes(audio.content)
    duration = probe_duration(joined)
    assert abs(duration - 1.0) <= 0.15, f"joined duration {duration:.3f}s is not 1.0s"


async def test_accept_gaps_zero_chunks_is_no_speech(client, database_url):
    capture = await create_capture(client)
    capture_id = capture["id"]
    response = await client.post(
        f"/api/captures/{capture_id}/finalize",
        json={"last_seq": 0, "accept_gaps": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["state"] == "no_speech"
    assert body["transcription"] is None
    engine = create_async_engine(database_url)
    async with engine.connect() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM transcription_job WHERE capture_id = :cid"),
                {"cid": capture_id},
            )
        ).scalar_one()
    await engine.dispose()
    assert count == 0


async def test_finalize_cleans_work_directory_success(client, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)
    response = await finalize(client, capture_id, last_seq=0)
    assert response.status_code == 200, response.text

    capture_dir = tmp_path / "media" / "captures" / capture_id
    files = sorted(
        path.relative_to(capture_dir).as_posix()
        for path in capture_dir.rglob("*")
        if path.is_file()
    )
    assert files == ["assembled/joined.ogg", "chunks/000000.webm"]


async def test_finalize_cleans_work_directory_on_failure(client, tmp_path):
    capture = await create_capture(client)
    capture_id = capture["id"]
    bad = b"not webm audio"
    await put_chunk(client, capture_id, 0, bad, duration_ms=1000, speech_ms=0)
    response = await finalize(client, capture_id, last_seq=0)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "finalized"
    assert response.json()["audio_problem"]["code"] == "undecodable"
    assert response.json()["transcription"] is None

    capture_dir = tmp_path / "media" / "captures" / capture_id
    files = sorted(
        path.relative_to(capture_dir).as_posix()
        for path in capture_dir.rglob("*")
        if path.is_file()
    )
    assert files == ["chunks/000000.webm"]


async def test_new_capture_and_chunks_directories_fsync_parents(client, tmp_path, monkeypatch):
    real_fsync = os.fsync
    synced: set[str] = set()

    def recording_fsync(fd: int) -> None:
        try:
            synced.add(os.readlink(f"/proc/self/fd/{fd}"))
        except OSError:
            pass
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", recording_fsync)
    capture = await create_capture(client)
    capture_id = capture["id"]
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    response = await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)
    assert response.status_code == 200, response.text

    captures_dir = str(tmp_path / "media" / "captures")
    capture_dir = str(tmp_path / "media" / "captures" / capture_id)
    assert captures_dir in synced, synced
    assert capture_dir in synced, synced


async def test_startup_cleans_stale_work_and_tmp_never_chunks(client, app, tmp_path):
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    capture = await create_capture(client)
    capture_id = capture["id"]
    await put_chunk(client, capture_id, 0, data, duration_ms=1000, speech_ms=1000)

    capture_dir = tmp_path / "media" / "captures" / capture_id
    chunk_file = capture_dir / "chunks" / "000000.webm"
    stale_tmp = capture_dir / ".tmp-stale"
    stale_tmp.write_bytes(b"stale")
    fresh_tmp = capture_dir / ".tmp-fresh"
    fresh_tmp.write_bytes(b"fresh")
    stale_work = capture_dir / ".work-stale"
    stale_work.mkdir()
    (stale_work / "segment-0.pcm").write_bytes(b"pcm")
    legacy = capture_dir / "assembled" / "segment-0.pcm"
    legacy.parent.mkdir(exist_ok=True)
    legacy.write_bytes(b"legacy pcm")

    old = time.time() - 7200
    for path in (stale_tmp, chunk_file, stale_work, stale_work / "segment-0.pcm", legacy):
        os.utime(path, (old, old))

    async with app.router.lifespan_context(app):
        pass

    assert not stale_tmp.exists()
    assert not stale_work.exists()
    assert not legacy.exists()
    assert fresh_tmp.exists()
    assert chunk_file.exists()
    assert chunk_file.read_bytes() == data


async def test_capture_reply_is_null_until_the_director_replies(client, database_url):
    """The review dock reads the director's answer through the capture:
    ``reply`` is null until a director message links the capture, then it
    carries the message id, the plain text and the project."""
    capture = await create_capture(client, kind="review")
    capture_id = capture["id"]

    fetched = await client.get(f"/api/captures/{capture_id}")
    assert fetched.status_code == 200
    assert fetched.json()["reply"] is None

    # The review workflow writes its reply as a director message linked to
    # the capture (message.capture_id); that is the link read back here.
    reply_id = uuid.uuid4()
    engine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO message (id, role, project_id, text, capture_id, created_at) "
                "VALUES (:id, 'director', NULL, :text, :cid, now())"
            ),
            {
                "id": reply_id,
                "text": "Recorded your review notes: two changes queued.",
                "cid": capture_id,
            },
        )
    await engine.dispose()

    fetched = await client.get(f"/api/captures/{capture_id}")
    reply = fetched.json()["reply"]
    assert reply["message_id"] == str(reply_id)
    assert reply["text"] == "Recorded your review notes: two changes queued."
    assert reply["project_id"] is None

    # A director message not linked to the capture is not anyone's reply.
    engine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE message SET capture_id = NULL WHERE id = :id"), {"id": reply_id}
        )
    await engine.dispose()
    fetched = await client.get(f"/api/captures/{capture_id}")
    assert fetched.json()["reply"] is None
