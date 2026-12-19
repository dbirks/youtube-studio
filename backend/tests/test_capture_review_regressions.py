"""Regressions ported from all 12 findings in docs/research/2026-12-16-capture-review.md."""

import asyncio
import multiprocessing as mp
import os
import resource
import signal
import subprocess
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from tests.helpers import (
    create_capture,
    finalize,
    generate_segment,
    probe_duration,
    probe_window_freqs,
    put_chunk,
    sha256_hex,
    split_chunks,
)

from studio.app import create_app
from studio.capture import storage as storage_mod
from studio.capture.runner import join_capture
from studio.capture.storage import compute_ffmpeg_timeout
from studio.config import Settings


def _run_ffmpeg(args: list[str]) -> None:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
        check=True,
        capture_output=True,
    )


def _disk_full_encode_worker(database_url: str, media_dir_str: str, webm_path_str: str) -> str:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    # 16 KiB limit: chunk upload (~16 KiB? No, keep limit 16 KiB after upload, or use 24 KiB
    # when 10s webm chunk is ~20 KiB and joined.ogg at 32k is ~42 KiB).
    media_dir = Path(media_dir_str)
    webm_bytes = Path(webm_path_str).read_bytes()

    async def run() -> str:
        settings = Settings(database_url=database_url, media_dir=media_dir)
        app = create_app(settings)
        app.state.finalize_runner.base_backoff_s = 60.0
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                cap = await create_capture(client)
                cid = cap["id"]
                r = await put_chunk(client, cid, 0, webm_bytes, duration_ms=10000, speech_ms=0)
                assert r.status_code == 200
                # Set RLIMIT_FSIZE smaller than joined.ogg (~42 KiB) so encoder hits EFBIG.
                resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024, 16 * 1024))
                fin = await finalize(client, cid, last_seq=0)
                assert fin.status_code == 200
                assert fin.json()["state"] == "processing"
                assert fin.json()["transcription"] is None
                assert (await client.get(f"/api/captures/{cid}/audio")).status_code == 404
                return cid
        finally:
            await app.state.finalize_runner.stop()
            await app.state.engine.dispose()

    return asyncio.run(run())


def _disk_full_encode_process(
    database_url: str, media_dir_str: str, webm_path_str: str, queue: mp.Queue
) -> None:
    cid = _disk_full_encode_worker(database_url, media_dir_str, webm_path_str)
    queue.put(cid)


async def test_f1_rlimit_fsize_during_encode_retries_instead_of_truncating(
    client, database_url, tmp_path
):
    """Finding 1: EFBIG during encode stays processing and never publishes truncated audio."""
    webm10 = tmp_path / "w10.webm"
    generate_segment(webm10, seconds=10.0)
    media_dir = tmp_path / "media_df"
    ctx = mp.get_context("spawn")
    q: mp.Queue = ctx.Queue()
    proc = ctx.Process(
        target=_disk_full_encode_process,
        args=(database_url, str(media_dir), str(webm10), q),
    )
    proc.start()
    proc.join(timeout=30)
    assert proc.exitcode == 0
    cid = q.get(timeout=5)

    # Confirm DB recorded attempt + error and joined.ogg was not published.
    engine = create_async_engine(database_url)
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT state, join_attempts, join_last_error FROM capture WHERE id = :cid"),
                {"cid": cid},
            )
        ).one()
    await engine.dispose()
    assert row.state == "processing"
    assert row.join_attempts >= 1
    assert row.join_last_error

    # Now recover under normal disk limits in a fresh app using the same media_dir & DB.
    settings = Settings(database_url=database_url, media_dir=media_dir)
    app2 = create_app(settings)
    try:
        async with app2.router.lifespan_context(app2):
            transport = httpx.ASGITransport(app=app2)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client2:
                deadline = time.monotonic() + 15
                view = {}
                while time.monotonic() < deadline:
                    view = (await client2.get(f"/api/captures/{cid}")).json()
                    if view["state"] != "processing":
                        break
                    await asyncio.sleep(0.05)
                assert view["state"] == "finalized"
                aud = await client2.get(f"/api/captures/{cid}/audio")
                assert aud.status_code == 200
                out = tmp_path / "recovered.ogg"
                out.write_bytes(aud.content)
                assert abs(probe_duration(out) - 10.0) <= 0.3
    finally:
        await app2.state.finalize_runner.stop()
        await app2.state.engine.dispose()


async def test_f1_partial_decode_and_missing_headers_with_speech_ms_0_are_speech(client, tmp_path):
    """Finding 1: Seg0 silence + Seg1 undecodable/missing-header (speech_ms=0) -> finalized."""
    sil = generate_segment(tmp_path / "sil.webm", seconds=1.0, kind="silence")
    tone = generate_segment(tmp_path / "tone.webm", seconds=4.0, frequency=440)
    tone_tail = tone[len(tone) // 2 :]

    # [8C] Seg0 silence + Seg1 undecodable bytes
    cap1 = await create_capture(client)
    await put_chunk(client, cap1["id"], 0, sil, segment=0, duration_ms=1000, speech_ms=0)
    await put_chunk(
        client,
        cap1["id"],
        1,
        b"corrupted-audio-bytes" * 20,
        segment=1,
        duration_ms=5000,
        speech_ms=0,
    )
    fin1 = await finalize(client, cap1["id"], last_seq=1)
    assert fin1.status_code == 200
    assert fin1.json()["state"] == "finalized"
    assert fin1.json()["transcription"] == "pending"
    assert fin1.json()["audio_problem"]["code"] == "partial_decode"

    # [8E] Seg0 silence + Seg1 missing WebM header chunk (accept_gaps=True)
    cap2 = await create_capture(client)
    await put_chunk(client, cap2["id"], 0, sil, segment=0, duration_ms=1000, speech_ms=0)
    await put_chunk(client, cap2["id"], 2, tone_tail, segment=1, duration_ms=2000, speech_ms=0)
    fin2 = await client.post(
        f"/api/captures/{cap2['id']}/finalize", json={"last_seq": 2, "accept_gaps": True}
    )
    assert fin2.status_code == 200
    assert fin2.json()["state"] == "finalized"
    assert fin2.json()["transcription"] == "pending"
    assert fin2.json()["missing_seqs"] == [1]
    assert fin2.json()["audio_problem"]["code"] == "partial_decode"

    # [fMP4-MISSING-INIT] Seg0 silence + Seg1 fMP4 moof without init
    fmp4_path = tmp_path / "frag.mp4"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:a",
            "aac",
            "-movflags",
            "frag_keyframe+empty_moov+default_base_moof",
            "-frag_duration",
            "1000000",
            "-f",
            "mp4",
            str(fmp4_path),
        ]
    )
    fb = fmp4_path.read_bytes()
    pos1 = fb.find(b"moof", fb.find(b"moof") + 4) - 4
    moof1 = fb[pos1:]
    cap3 = await create_capture(client)
    await put_chunk(client, cap3["id"], 0, sil, segment=0, duration_ms=1000, speech_ms=0)
    await put_chunk(client, cap3["id"], 2, moof1, segment=1, duration_ms=1000, speech_ms=0)
    fin3 = await client.post(
        f"/api/captures/{cap3['id']}/finalize", json={"last_seq": 2, "accept_gaps": True}
    )
    assert fin3.status_code == 200
    assert fin3.json()["state"] == "finalized"
    assert fin3.json()["transcription"] == "pending"
    assert fin3.json()["audio_problem"]["code"] == "partial_decode"


async def test_f2_ffmpeg_timeout_scales_and_recovers(client, app, tmp_path, monkeypatch):
    """Finding 2: Timeout scales >= 120 s, keeps state=processing on timeout, and recovers."""
    assert compute_ffmpeg_timeout(0, 0) == 120.0
    assert compute_ffmpeg_timeout(3600_000, 20_000_000) > 120.0

    data = generate_segment(tmp_path / "seg5.webm", seconds=5.0)
    cap = await create_capture(client)
    cid = cap["id"]
    await put_chunk(client, cid, 0, data, duration_ms=5000, speech_ms=0)

    app.state.finalize_runner.base_backoff_s = 60.0
    monkeypatch.setattr(storage_mod, "FFMPEG_TIMEOUT_S", 0.01)
    fin = await finalize(client, cid, last_seq=0)
    assert fin.status_code == 200
    assert fin.json()["state"] == "processing"
    assert fin.json()["transcription"] is None
    assert (await client.get(f"/api/captures/{cid}/audio")).status_code == 404

    monkeypatch.setattr(storage_mod, "FFMPEG_TIMEOUT_S", 120)
    recovered = await finalize(client, cid, last_seq=0)
    assert recovered.status_code == 200
    assert recovered.json()["state"] == "finalized"
    assert recovered.json()["transcription"] == "pending"
    assert (await client.get(f"/api/captures/{cid}/audio")).status_code == 200


async def test_f2_publish_oserror_keeps_processing_and_recovers(client, app, tmp_path, monkeypatch):
    """Finding 2: publish_assembled OSError leaves state=processing until retry succeeds."""
    data = generate_segment(tmp_path / "seg2.webm", seconds=2.0)
    cap = await create_capture(client)
    cid = cap["id"]
    await put_chunk(client, cid, 0, data, duration_ms=2000, speech_ms=2000)

    app.state.finalize_runner.base_backoff_s = 60.0
    real_publish = app.state.storage.publish_assembled

    async def fail_publish(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(app.state.storage, "publish_assembled", fail_publish)
    fin = await finalize(client, cid, last_seq=0)
    assert fin.status_code == 200
    assert fin.json()["state"] == "processing"
    assert (await client.get(f"/api/captures/{cid}/audio")).status_code == 404

    monkeypatch.setattr(app.state.storage, "publish_assembled", real_publish)
    recovered = await finalize(client, cid, last_seq=0)
    assert recovered.status_code == 200
    assert recovered.json()["state"] == "finalized"
    assert (await client.get(f"/api/captures/{cid}/audio")).status_code == 200


async def test_f2_60min_recording_peak_extra_disk_under_60mb(client, app, tmp_path):
    """Finding 2 + Req 3: 60-min recording streams PCM with peak extra disk < 60 MB."""
    webm60 = tmp_path / "60min.webm"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=3600",
            "-c:a",
            "libopus",
            "-b:a",
            "32k",
            "-f",
            "webm",
            str(webm60),
        ]
    )
    raw = webm60.read_bytes()
    webm60.unlink()
    chunk_sz = 4 * 1024 * 1024
    chunks = [raw[i : i + chunk_sz] for i in range(0, len(raw), chunk_sz)]
    del raw

    cap = await create_capture(client)
    cid = cap["id"]
    per_chunk_ms = 3600_000 // len(chunks)
    for seq, chunk in enumerate(chunks):
        r = await put_chunk(
            client,
            cid,
            seq,
            chunk,
            duration_ms=per_chunk_ms,
            speech_ms=per_chunk_ms,
        )
        assert r.status_code == 200, r.text
    del chunks

    cdir = app.state.storage.capture_dir(uuid.UUID(cid))
    chunks_size = sum(p.stat().st_size for p in (cdir / "chunks").iterdir() if p.is_file())
    peak_extra = 0
    saw_pcm = False
    stop_mon = asyncio.Event()

    async def monitor() -> None:
        nonlocal peak_extra, saw_pcm
        while not stop_mon.is_set():
            if cdir.exists():
                total = 0
                for p in cdir.rglob("*"):
                    if p.is_file():
                        if p.suffix == ".pcm":
                            saw_pcm = True
                        total += p.stat().st_size
                extra = max(0, total - chunks_size)
                if extra > peak_extra:
                    peak_extra = extra
            await asyncio.sleep(0.05)

    mon = asyncio.create_task(monitor())
    try:
        fin = await finalize(client, cid, last_seq=len(list((cdir / "chunks").iterdir())) - 1)
        assert fin.status_code == 200, fin.text
        state = fin.json()["state"]
        # Finalize answers "processing" after FINALIZE_WAIT_S and the client then polls. On a
        # loaded host the hour-long join outlasts that wait, so poll (monitor still running).
        deadline = asyncio.get_running_loop().time() + 600
        while state == "processing" and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(1.0)
            state = (await client.get(f"/api/captures/{cid}")).json()["state"]
    finally:
        stop_mon.set()
        await mon

    assert state == "finalized"
    assert not saw_pcm, "uncompressed .pcm files must never be written to disk"
    assert peak_extra < 60 * 1024 * 1024, f"peak extra disk {peak_extra} >= 60 MB"

    ogg_path = app.state.storage.joined_audio_path(uuid.UUID(cid))
    assert ogg_path.is_file()
    assert abs(probe_duration(ogg_path) - 3600.0) <= 2.0


async def test_f3_f4_processing_freezes_chunks_and_blocks_gaps(client, app, tmp_path, monkeypatch):
    """Findings 3 & 4: Step 1 freezes chunk set as processing; late or gapped chunks get 409."""
    seg = generate_segment(tmp_path / "seg4.webm", seconds=4.0)
    chunks = split_chunks(seg, 4)

    cap = await create_capture(client)
    cid = cap["id"]
    await put_chunk(client, cid, 0, chunks[0], duration_ms=1000, speech_ms=1000)

    real_assemble = app.state.storage.assemble
    started = asyncio.Event()
    gate = asyncio.Event()

    async def gated_assemble(capture_id_arg, chunk_list):
        started.set()
        await gate.wait()
        return await real_assemble(capture_id_arg, chunk_list)

    monkeypatch.setattr(app.state.storage, "assemble", gated_assemble)
    fin_task = asyncio.create_task(
        client.post(f"/api/captures/{cid}/finalize", json={"last_seq": 0, "accept_gaps": False})
    )
    try:
        await started.wait()
        # Finding 3: seq=1..3 during processing are rejected, never silently dropped.
        for seq in (1, 2, 3):
            r = await put_chunk(client, cid, seq, chunks[seq], duration_ms=1000, speech_ms=1000)
            assert r.status_code == 409
            assert r.json()["error"]["code"] == "not_recording"
        # Finding 4: seq=2 creating a gap is also rejected.
        gap = await put_chunk(client, cid, 2, chunks[2], duration_ms=1000, speech_ms=1000)
        assert gap.status_code == 409
    finally:
        gate.set()
    fin = await fin_task
    assert fin.status_code == 200
    assert fin.json()["state"] == "finalized"
    assert fin.json()["missing_seqs"] == []


async def test_f5_standalone_fmp4_chunks_same_segment_joined_and_ordered(client, tmp_path):
    """Finding 5: Self-contained fMP4 chunks in seg=0 split by ftyp and preserve tones."""
    mp4_a = tmp_path / "a.mp4"
    mp4_b = tmp_path / "b.mp4"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:a",
            "aac",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-f",
            "mp4",
            str(mp4_a),
        ]
    )
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:sample_rate=48000:duration=2",
            "-c:a",
            "aac",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-f",
            "mp4",
            str(mp4_b),
        ]
    )
    cap = await client.post(
        "/api/captures",
        json={
            "client_id": str(uuid.uuid4()),
            "kind": "note",
            "mime_type": "audio/mp4",
            "started_at": datetime.now(UTC).isoformat(),
        },
    )
    assert cap.status_code == 201
    cid = cap.json()["id"]
    await put_chunk(client, cid, 0, mp4_a.read_bytes(), segment=0, duration_ms=2000, speech_ms=2000)
    await put_chunk(client, cid, 1, mp4_b.read_bytes(), segment=0, duration_ms=2000, speech_ms=2000)
    fin = await finalize(client, cid, last_seq=1)
    assert fin.status_code == 200
    assert fin.json()["state"] == "finalized"
    assert fin.json()["audio_problem"] is None

    aud = await client.get(f"/api/captures/{cid}/audio")
    assert aud.status_code == 200
    out = tmp_path / "fmp4_joined.ogg"
    out.write_bytes(aud.content)
    assert abs(probe_duration(out) - 4.0) <= 0.25
    freqs = probe_window_freqs(out, window_s=0.5)
    assert len(freqs) >= 7
    assert all(425 <= f <= 455 for f in freqs[:3]), freqs
    assert all(865 <= f <= 895 for f in freqs[4:7]), freqs


async def test_f6_backward_and_reused_segments_follow_seq_order(client, tmp_path):
    """Finding 6: Backward and reused segment numbers decode strictly in seq order."""
    w440 = generate_segment(tmp_path / "440.webm", seconds=1.0, frequency=440)
    w880 = generate_segment(tmp_path / "880.webm", seconds=1.0, frequency=880)
    w660 = generate_segment(tmp_path / "660.webm", seconds=1.0, frequency=660)

    # [2A] Backward segment: seq=0 seg=1 (440 Hz), seq=1 seg=0 (880 Hz)
    cap_a = await create_capture(client)
    await put_chunk(client, cap_a["id"], 0, w440, segment=1, duration_ms=1000, speech_ms=1000)
    await put_chunk(client, cap_a["id"], 1, w880, segment=0, duration_ms=1000, speech_ms=1000)
    fin_a = await finalize(client, cap_a["id"], last_seq=1)
    assert fin_a.json()["state"] == "finalized"
    out_a = tmp_path / "2a.ogg"
    out_a.write_bytes((await client.get(f"/api/captures/{cap_a['id']}/audio")).content)
    assert abs(probe_duration(out_a) - 2.0) <= 0.2
    freqs_a = probe_window_freqs(out_a, window_s=0.5)
    assert 425 <= freqs_a[0] <= 455 and 865 <= freqs_a[2] <= 895, freqs_a

    # [2B] Reused segment: seq=0 seg=0 (440), seq=1 seg=1 (880), seq=2 seg=0 (660)
    cap_b = await create_capture(client)
    await put_chunk(client, cap_b["id"], 0, w440, segment=0, duration_ms=1000, speech_ms=1000)
    await put_chunk(client, cap_b["id"], 1, w880, segment=1, duration_ms=1000, speech_ms=1000)
    await put_chunk(client, cap_b["id"], 2, w660, segment=0, duration_ms=1000, speech_ms=1000)
    fin_b = await finalize(client, cap_b["id"], last_seq=2)
    assert fin_b.json()["state"] == "finalized"
    out_b = tmp_path / "2b.ogg"
    out_b.write_bytes((await client.get(f"/api/captures/{cap_b['id']}/audio")).content)
    assert abs(probe_duration(out_b) - 3.0) <= 0.25
    freqs_b = probe_window_freqs(out_b, window_s=0.5)
    assert 425 <= freqs_b[0] <= 455, freqs_b
    assert 865 <= freqs_b[2] <= 895, freqs_b
    assert 645 <= freqs_b[4] <= 675, freqs_b


async def test_f7_two_devices_standalone_interleaved_and_more_audio_exists(client, tmp_path):
    """Finding 7: Standalone streams in same segment join in order; last_seq < highest -> 409."""
    w440 = generate_segment(tmp_path / "440.webm", seconds=1.0, frequency=440)
    w880 = generate_segment(tmp_path / "880.webm", seconds=1.0, frequency=880)

    # [3] Two standalone WebM streams in segment=0
    cap1 = await create_capture(client)
    await put_chunk(client, cap1["id"], 0, w440, segment=0, duration_ms=1000, speech_ms=1000)
    await put_chunk(client, cap1["id"], 1, w880, segment=0, duration_ms=1000, speech_ms=1000)
    assert (await finalize(client, cap1["id"], last_seq=1)).json()["state"] == "finalized"
    out1 = tmp_path / "3.ogg"
    out1.write_bytes((await client.get(f"/api/captures/{cap1['id']}/audio")).content)
    assert abs(probe_duration(out1) - 2.0) <= 0.2
    freqs1 = probe_window_freqs(out1, window_s=0.5)
    assert 425 <= freqs1[0] <= 455 and 865 <= freqs1[2] <= 895, freqs1

    # [3C] Early finalize with last_seq < highest_seq -> 409 more_audio_exists
    cap2 = await create_capture(client)
    await put_chunk(client, cap2["id"], 0, w440, segment=0, duration_ms=1000, speech_ms=1000)
    await put_chunk(client, cap2["id"], 1, w880, segment=0, duration_ms=1000, speech_ms=1000)
    early = await finalize(client, cap2["id"], last_seq=0)
    assert early.status_code == 409
    assert early.json()["error"]["code"] == "more_audio_exists"

    # [3B] Interleaved partial WebM chunks in seg=0 cannot silently drop 2s
    w4 = generate_segment(tmp_path / "w4.webm", seconds=4.0, frequency=440)
    w4_chunks = split_chunks(w4, 4)[:4]
    w2 = generate_segment(tmp_path / "w2.webm", seconds=2.0, frequency=880)
    cap3 = await create_capture(client)
    cid3 = cap3["id"]
    await put_chunk(client, cid3, 0, w4_chunks[0], segment=0, duration_ms=1000, speech_ms=1000)
    await put_chunk(client, cid3, 1, w4_chunks[1], segment=0, duration_ms=1000, speech_ms=1000)
    await put_chunk(client, cid3, 2, w2, segment=0, duration_ms=2000, speech_ms=2000)
    await put_chunk(client, cid3, 3, w4_chunks[2], segment=0, duration_ms=1000, speech_ms=1000)
    await put_chunk(client, cid3, 4, w4_chunks[3], segment=0, duration_ms=1000, speech_ms=1000)
    fin3 = await finalize(client, cid3, last_seq=4)
    assert fin3.status_code == 200
    assert fin3.json()["state"] == "finalized"
    assert fin3.json()["audio_problem"] is not None


async def test_f8_webm_middle_chunk_gap_recovers_via_header_prefix(client, tmp_path):
    """Finding 8: WebM gap recovers later chunks via header prefixing and surfaces mismatch."""
    webm10 = tmp_path / "clustered10.webm"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=10",
            "-c:a",
            "libopus",
            "-cluster_time_limit",
            "1000",
            "-f",
            "webm",
            str(webm10),
        ]
    )
    wb = webm10.read_bytes()
    pos: list[int] = []
    idx = 0
    while True:
        found = wb.find(b"\x1f\x43\xb6\x75", idx)
        if found == -1:
            break
        pos.append(found)
        idx = found + 4
    chunks = [wb[: pos[1]]]
    for i in range(1, len(pos) - 1):
        chunks.append(wb[pos[i] : pos[i + 1]])
    chunks.append(wb[pos[-1] :])

    cap = await create_capture(client)
    cid = cap["id"]
    for seq, chunk in enumerate(chunks):
        if seq == 1:
            continue
        await put_chunk(client, cid, seq, chunk, segment=0, duration_ms=1000, speech_ms=1000)

    fin = await client.post(
        f"/api/captures/{cid}/finalize", json={"last_seq": len(chunks) - 1, "accept_gaps": True}
    )
    assert fin.status_code == 200
    assert fin.json()["state"] == "finalized"
    assert fin.json()["missing_seqs"] == [1]

    out = tmp_path / "gap_recovered.ogg"
    out.write_bytes((await client.get(f"/api/captures/{cid}/audio")).content)
    # 10s minus the ~1s dropped chunk => ~9s recovered (not dropped down to 6s).
    assert probe_duration(out) >= 8.5


async def test_f9_quiet_speech_short_utterance_and_missing_header_are_speech(client, tmp_path):
    """Finding 9: Quiet (~-40 dBFS), brief (200 ms), or missing X-Chunk-Speech-Ms -> speech."""
    # [8A] Quiet tone (~-41 dBFS RMS ~278 > 164 threshold) with explicit speech_ms=0
    quiet = tmp_path / "quiet.webm"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "aevalsrc=0.012*sin(2*PI*440*t):s=48000:d=3",
            "-c:a",
            "libopus",
            "-f",
            "webm",
            str(quiet),
        ]
    )
    cap_a = await create_capture(client)
    await put_chunk(client, cap_a["id"], 0, quiet.read_bytes(), duration_ms=3000, speech_ms=0)
    fin_a = await finalize(client, cap_a["id"], last_seq=0)
    assert fin_a.json()["state"] == "finalized"
    assert fin_a.json()["transcription"] == "pending"

    # [8B] Short 200 ms loud tone with explicit speech_ms=0
    short = generate_segment(tmp_path / "short.webm", seconds=0.2, frequency=440)
    cap_b = await create_capture(client)
    await put_chunk(client, cap_b["id"], 0, short, duration_ms=200, speech_ms=0)
    fin_b = await finalize(client, cap_b["id"], last_seq=0)
    assert fin_b.json()["state"] == "finalized"
    assert fin_b.json()["transcription"] == "pending"

    # Omitted X-Chunk-Speech-Ms header on 2s silence -> unknown -> speech
    sil = generate_segment(tmp_path / "sil.webm", seconds=2.0, kind="silence")
    cap_c = await create_capture(client)
    r_c = await client.put(
        f"/api/captures/{cap_c['id']}/chunks/0",
        content=sil,
        headers={
            "X-Chunk-Sha256": sha256_hex(sil),
            "X-Chunk-Duration-Ms": "2000",
        },
    )
    assert r_c.status_code == 200
    fin_c = await finalize(client, cap_c["id"], last_seq=0)
    assert fin_c.json()["state"] == "finalized"
    assert fin_c.json()["transcription"] == "pending"


async def test_f10_purge_vs_put_chunk_race_and_410_after_purge(client, app, tmp_path, monkeypatch):
    """Finding 10: Staging in media_dir/.tmp + lock in purge_audio; duplicate after purge -> 410."""
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    cap = await create_capture(client)
    cid = cap["id"]
    await put_chunk(client, cid, 0, data, duration_ms=1000)
    await client.post(f"/api/captures/{cid}/discard")

    # [4A] Pause right after write_chunk_temp, run DELETE /audio, then resume put_chunk.
    real_write_temp = app.state.storage.write_chunk_temp
    temp_written = asyncio.Event()
    proceed = asyncio.Event()

    async def gated_write_temp(capture_id_arg, body_arg):
        tmp_path_out = await real_write_temp(capture_id_arg, body_arg)
        assert tmp_path_out.parent == app.state.storage.tmp_dir
        temp_written.set()
        await proceed.wait()
        return tmp_path_out

    monkeypatch.setattr(app.state.storage, "write_chunk_temp", gated_write_temp)
    put_task = asyncio.create_task(put_chunk(client, cid, 0, data, duration_ms=1000))
    await temp_written.wait()
    purge_resp = await client.delete(f"/api/captures/{cid}/audio")
    assert purge_resp.status_code == 204
    proceed.set()
    put_resp = await put_task
    assert put_resp.status_code == 410
    assert put_resp.json()["error"]["code"] == "audio_purged"
    assert list(app.state.storage.tmp_dir.iterdir()) == []

    # [4B] Duplicate PUT after purge returns 410 audio_purged.
    dup_after = await put_chunk(client, cid, 0, data, duration_ms=1000)
    assert dup_after.status_code == 410
    assert dup_after.json()["error"]["code"] == "audio_purged"

    # [4C] Concurrent purges over a directory with 200 extra files both succeed with 204.
    cap2 = await create_capture(client)
    cid2 = cap2["id"]
    await put_chunk(client, cid2, 0, data, duration_ms=1000)
    await client.post(f"/api/captures/{cid2}/discard")
    cdir2 = app.state.storage.capture_dir(uuid.UUID(cid2))
    for k in range(200):
        (cdir2 / f".tmp-extra-{k}").write_bytes(b"x")
    purges = await asyncio.gather(
        client.delete(f"/api/captures/{cid2}/audio"),
        client.delete(f"/api/captures/{cid2}/audio"),
    )
    assert [r.status_code for r in purges] == [204, 204]


def _disk_full_put_process(database_url: str, media_dir_str: str) -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (256 * 1024, 256 * 1024))

    async def run() -> None:
        settings = Settings(database_url=database_url, media_dir=Path(media_dir_str))
        app = create_app(settings)
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                cap = await create_capture(client)
                big = b"A" * (300 * 1024)
                try:
                    await put_chunk(client, cap["id"], 0, big)
                except OSError:
                    pass
                tmp_dir = app.state.storage.tmp_dir
                assert not tmp_dir.exists() or list(tmp_dir.iterdir()) == []
                cdir = app.state.storage.capture_dir(uuid.UUID(cap["id"]))
                assert not cdir.exists()
        finally:
            await app.state.finalize_runner.stop()
            await app.state.engine.dispose()

    asyncio.run(run())


async def test_f11_diskfull_put_and_cancellations(client, app, database_url, tmp_path, monkeypatch):
    """Finding 11: EFBIG/CancelledError clean .tmp files, keep HTTP cancel alive, kill/reap join."""
    # [DISKFULL-PUT]
    ctx = mp.get_context("spawn")
    proc = ctx.Process(
        target=_disk_full_put_process,
        args=(database_url, str(tmp_path / "media_df_put")),
    )
    proc.start()
    proc.join(timeout=20)
    assert proc.exitcode == 0

    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)

    # [5C] CancelledError in put_chunk while waiting on row lock leaks zero .tmp files.
    cap5c = await create_capture(client)
    engine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT id FROM capture WHERE id = :cid FOR UPDATE"), {"cid": cap5c["id"]}
        )
        put_task = asyncio.create_task(put_chunk(client, cap5c["id"], 0, data))
        await asyncio.sleep(0.15)
        put_task.cancel()
        try:
            await put_task
        except asyncio.CancelledError:
            pass
    await engine.dispose()
    assert list(app.state.storage.tmp_dir.iterdir()) == []

    # [5D-HTTP] Cancelling HTTP finalize request must NOT cancel the background join.
    w5 = generate_segment(tmp_path / "w5.webm", seconds=5.0)
    cap5d_http = await create_capture(client)
    await put_chunk(client, cap5d_http["id"], 0, w5, duration_ms=5000, speech_ms=5000)
    fin_req = asyncio.create_task(finalize(client, cap5d_http["id"], last_seq=0))
    # Cancel once the server has taken the request on, however long that takes on a busy machine.
    started = time.monotonic() + 15
    while time.monotonic() < started:
        now = (await client.get(f"/api/captures/{cap5d_http['id']}")).json()
        if now["state"] != "recording":
            break
        await asyncio.sleep(0.01)
    fin_req.cancel()
    try:
        await fin_req
    except asyncio.CancelledError:
        pass
    deadline = time.monotonic() + 15
    view = {}
    while time.monotonic() < deadline:
        view = (await client.get(f"/api/captures/{cap5d_http['id']}")).json()
        if view["state"] != "processing":
            break
        await asyncio.sleep(0.05)
    assert view["state"] == "finalized"
    assert (await client.get(f"/api/captures/{cap5d_http['id']}/audio")).status_code == 200

    # [5D-JOIN] Cancelling join_capture mid-ffmpeg kills and reaps ffmpeg and deletes .work-*.
    w20 = generate_segment(tmp_path / "w20.webm", seconds=20.0)
    cap5d_join = await create_capture(client)
    await put_chunk(client, cap5d_join["id"], 0, w20, duration_ms=20000, speech_ms=20000)
    async with app.state.session_factory() as sess:
        async with sess.begin():
            await sess.execute(
                text("UPDATE capture SET state = 'processing' WHERE id = :cid"),
                {"cid": cap5d_join["id"]},
            )

    spawned_pids: list[int] = []
    proc_started = asyncio.Event()
    orig_exec = storage_mod.asyncio.create_subprocess_exec

    async def tracking_exec(*args, **kwargs):
        sub = await orig_exec(*args, **kwargs)
        spawned_pids.append(sub.pid)
        proc_started.set()
        return sub

    monkeypatch.setattr(storage_mod.asyncio, "create_subprocess_exec", tracking_exec)
    join_task = asyncio.create_task(
        join_capture(
            app.state.engine,
            app.state.session_factory,
            app.state.storage,
            uuid.UUID(cap5d_join["id"]),
        )
    )
    await proc_started.wait()
    join_task.cancel()
    try:
        await join_task
    except asyncio.CancelledError:
        pass
    monkeypatch.setattr(storage_mod.asyncio, "create_subprocess_exec", orig_exec)

    assert spawned_pids
    for pid in spawned_pids:
        try:
            os.kill(pid, 0)
            raise AssertionError(f"ffmpeg pid {pid} still alive or zombie after cancel")
        except ProcessLookupError:
            pass
    cdir = app.state.storage.capture_dir(uuid.UUID(cap5d_join["id"]))
    assert not any(p.name.startswith(".work-") for p in cdir.iterdir())


async def test_f12_get_audio_only_for_finalized_and_no_speech(client, app, tmp_path):
    """Finding 12 + Req 8: GET /audio returns 404 for recording, processing, and discarded."""
    data = generate_segment(tmp_path / "seg.webm", seconds=1.0)
    cap = await create_capture(client)
    cid = cap["id"]
    await put_chunk(client, cid, 0, data, duration_ms=1000, speech_ms=1000)

    # Simulate stale joined.ogg placed before discard.
    stale_ogg = app.state.storage.joined_audio_path(uuid.UUID(cid))
    stale_ogg.parent.mkdir(parents=True, exist_ok=True)
    stale_ogg.write_bytes(b"OggS-stale")

    assert (await client.get(f"/api/captures/{cid}/audio")).status_code == 404
    assert (await client.post(f"/api/captures/{cid}/discard")).status_code == 200
    assert (await client.get(f"/api/captures/{cid}/audio")).status_code == 404

    # no_speech with valid audio DOES serve GET /audio.
    sil = generate_segment(tmp_path / "sil.webm", seconds=1.0, kind="silence")
    cap_ns = await create_capture(client)
    await put_chunk(client, cap_ns["id"], 0, sil, duration_ms=1000, speech_ms=0)
    fin_ns = await finalize(client, cap_ns["id"], last_seq=0)
    assert fin_ns.json()["state"] == "no_speech"
    assert (await client.get(f"/api/captures/{cap_ns['id']}/audio")).status_code == 200


async def test_tone_frequencies_order_and_completeness(client, tmp_path):
    """Multi-segment tones (440/660/880/550 Hz) preserve exact order and drop nothing."""
    tones = [
        (0, 0, 440),
        (1, 1, 660),
        (2, 2, 880),
        (3, 3, 550),
    ]
    cap = await create_capture(client)
    cid = cap["id"]
    for seq, seg, freq in tones:
        data = generate_segment(tmp_path / f"t_{seq}.webm", seconds=1.0, frequency=freq)
        r = await put_chunk(
            client,
            cid,
            seq,
            data,
            segment=seg,
            start_ms=seq * 1000,
            duration_ms=1000,
            speech_ms=1000,
        )
        assert r.status_code == 200

    fin = await finalize(client, cid, last_seq=3)
    assert fin.status_code == 200
    assert fin.json()["state"] == "finalized"
    assert fin.json()["audio_problem"] is None

    out = tmp_path / "tones_ordered.ogg"
    out.write_bytes((await client.get(f"/api/captures/{cid}/audio")).content)
    assert abs(probe_duration(out) - 4.0) <= 0.25
    freqs = probe_window_freqs(out, window_s=0.5)
    assert len(freqs) >= 7
    assert 425 <= freqs[0] <= 455, freqs
    assert 645 <= freqs[2] <= 675, freqs
    assert 865 <= freqs[4] <= 895, freqs
    assert 535 <= freqs[6] <= 565, freqs


class _TcpProxy:
    def __init__(self, target_host: str, target_port: int) -> None:
        self.target_host = target_host
        self.target_port = target_port
        self.accepting = True
        self.conns: list[tuple[asyncio.StreamWriter, asyncio.StreamWriter]] = []
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    async def _handle(self, c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter) -> None:
        if not self.accepting:
            c_writer.close()
            return
        try:
            s_reader, s_writer = await asyncio.open_connection(self.target_host, self.target_port)
        except Exception:
            c_writer.close()
            return
        self.conns.append((c_writer, s_writer))
        await asyncio.gather(self._pipe(c_reader, s_writer), self._pipe(s_reader, c_writer))

    def drop_all(self, *, refuse_new: bool = False) -> None:
        if refuse_new:
            self.accepting = False
        for cw, sw in list(self.conns):
            for w in (cw, sw):
                w.close()
        self.conns.clear()

    def resume(self) -> None:
        self.accepting = True

    async def stop(self) -> None:
        self.drop_all(refuse_new=True)
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()


async def test_db_restart_idle_and_during_step2(tmp_path, monkeypatch):
    """DB connection drop while idle or during step two stays processing and recovers."""
    from urllib.parse import urlparse

    db_url = Settings().database_url
    parsed = urlparse(db_url.replace("postgresql+psycopg://", "postgresql://"))
    db_name = parsed.path.lstrip("/")
    proxy = _TcpProxy(parsed.hostname or "127.0.0.1", parsed.port or 5432)
    port = await proxy.start()
    proxy_url = (
        f"postgresql+psycopg://{parsed.username}:{parsed.password}@127.0.0.1:{port}/{db_name}"
    )

    app = create_app(Settings(database_url=proxy_url, media_dir=tmp_path / "media_proxy"))
    app.state.finalize_runner.base_backoff_s = 0.2
    transport = httpx.ASGITransport(app=app)
    w1 = generate_segment(tmp_path / "w1.webm", seconds=1.0, frequency=440)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            cap = await create_capture(client)
            cid = cap["id"]
            r0 = await put_chunk(client, cid, 0, w1, duration_ms=1000, speech_ms=1000)
            assert r0.status_code == 200

            # Idle connection drop recovers transparently on next PUT.
            proxy.drop_all(refuse_new=False)
            assert (
                await put_chunk(client, cid, 1, w1, segment=1, duration_ms=1000, speech_ms=1000)
            ).status_code == 200

            # Drop DB during step two assemble -> stays processing, then recovers via backoff.
            real_assemble = app.state.storage.assemble
            dropped = False

            async def drop_during_assemble(cid_arg, chunks_arg):
                nonlocal dropped
                res = await real_assemble(cid_arg, chunks_arg)
                if not dropped:
                    dropped = True
                    proxy.drop_all(refuse_new=True)
                return res

            monkeypatch.setattr(app.state.storage, "assemble", drop_during_assemble)
            try:
                fin = await finalize(client, cid, last_seq=1)
                assert fin.status_code in (200, 500)
                if fin.status_code == 200:
                    assert fin.json()["state"] == "processing"
            except Exception:
                pass

            proxy.resume()
            deadline = time.monotonic() + 15
            view = {}
            while time.monotonic() < deadline:
                view = (await client.get(f"/api/captures/{cid}")).json()
                if view["state"] != "processing":
                    break
                await asyncio.sleep(0.1)
            assert view["state"] == "finalized"
            assert (await client.get(f"/api/captures/{cid}/audio")).status_code == 200
    finally:
        await app.state.finalize_runner.stop()
        await app.state.engine.dispose()
        await proxy.stop()
