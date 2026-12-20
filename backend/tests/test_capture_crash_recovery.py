"""Real-process durability test: SIGKILL uvicorn mid-capture, restart, verify.

Every chunk the server acknowledged before the kill must still be on disk,
byte for byte, and the capture must continue and finalize afterwards.
"""

import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from tests.helpers import generate_segment, probe_duration, put_chunk, sha256_hex

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class UvicornProcess:
    def __init__(self, database_url: str, media_dir: Path) -> None:
        self.database_url = database_url
        self.media_dir = media_dir
        self.port = _free_port()
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        env = {
            **os.environ,
            "STUDIO_DATABASE_URL": self.database_url,
            "STUDIO_MEDIA_DIR": str(self.media_dir),
            # These tests cover capture recovery, not director/ASR.  The default
            # api+worker roles can claim the new transcription job before the
            # first poll and legitimately move it to running or failed.
            "STUDIO_ROLES": "api",
        }
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "--factory",
                "studio.app:create_app",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--log-level",
                "warning",
            ],
            cwd=str(BACKEND_DIR),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + 30
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                stderr = (self.process.stderr.read() if self.process.stderr else b"").decode()
                raise RuntimeError(
                    f"uvicorn exited early (code {self.process.returncode}): {stderr}"
                )
            try:
                with httpx.Client(base_url=self.base_url, timeout=2) as client:
                    if client.get("/healthz").status_code == 200:
                        return
            except Exception as exc:  # not up yet; keep polling
                last_error = exc
            time.sleep(0.25)
        raise RuntimeError(f"uvicorn did not become healthy: {last_error}")

    def kill(self) -> None:
        assert self.process is not None
        os.kill(self.process.pid, signal.SIGKILL)
        self.process.wait(timeout=10)
        self.process = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=10)
        self.process = None


@pytest.fixture
def uvicorn_process(database_url: str, tmp_path: Path):
    server = UvicornProcess(database_url, tmp_path / "media")
    server.start()
    try:
        yield server
    finally:
        server.stop()


async def test_acknowledged_chunks_survive_sigkill(uvicorn_process: UvicornProcess, tmp_path: Path):
    media_dir = tmp_path / "media"
    segment = generate_segment(tmp_path / "seg.webm", seconds=2.0)
    chunk_bytes = [segment[:3000], segment[3000:7000], segment[7000:]]

    async with httpx.AsyncClient(base_url=uvicorn_process.base_url, timeout=10) as client:
        created = await client.post(
            "/api/captures",
            json={
                "client_id": str(uuid.uuid4()),
                "kind": "note",
                "mime_type": "audio/webm;codecs=opus",
                "device_label": "crash test mic",
                "started_at": datetime.now(UTC).isoformat(),
            },
        )
        assert created.status_code == 201, created.text
        capture_id = created.json()["id"]

        acknowledged: list[dict] = []
        for seq in (0, 1):
            response = await put_chunk(
                client, capture_id, seq, chunk_bytes[seq], duration_ms=1000, speech_ms=2000
            )
            assert response.status_code == 200, response.text
            acknowledged.append(response.json())
        assert acknowledged[1]["next_seq"] == 2

    # Hard kill: no shutdown hooks, no chance to flush anything.
    uvicorn_process.kill()

    # Every acknowledged chunk is still on disk, byte for byte.
    chunks_dir = media_dir / "captures" / capture_id / "chunks"
    for seq, data in enumerate(chunk_bytes[:2]):
        stored = chunks_dir / f"{seq:06d}.webm"
        assert stored.is_file(), f"chunk {seq} lost after SIGKILL"
        assert stored.read_bytes() == data, f"chunk {seq} corrupted after SIGKILL"

    # Restart against the same database and media dir; continue and finalize.
    uvicorn_process.start()
    async with httpx.AsyncClient(base_url=uvicorn_process.base_url, timeout=30) as client:
        view = (await client.get(f"/api/captures/{capture_id}")).json()
        assert view["state"] == "recording"
        assert view["next_seq"] == 2
        assert view["saved_through_ms"] == 2000

        response = await put_chunk(
            client, capture_id, 2, chunk_bytes[2], duration_ms=1000, speech_ms=2000
        )
        assert response.status_code == 200, response.text

        response = await client.post(f"/api/captures/{capture_id}/finalize", json={"last_seq": 2})
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "finalized"
        assert response.json()["transcription"] == "pending"

        # Pre-kill files are untouched.
        for seq, data in enumerate(chunk_bytes[:2]):
            assert (chunks_dir / f"{seq:06d}.webm").read_bytes() == data


async def test_sigkill_during_step_two_recovers_on_restart(
    uvicorn_process: UvicornProcess, database_url: str, tmp_path: Path
):
    """SIGKILL while state='processing' recovers automatically on startup without re-POSTing."""
    seg = generate_segment(tmp_path / "seg.webm", seconds=0.5, frequency=440)
    num_segments = 25

    async with httpx.AsyncClient(base_url=uvicorn_process.base_url, timeout=30) as client:
        created = await client.post(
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

        for seq in range(num_segments):
            resp = await put_chunk(
                client,
                capture_id,
                seq,
                seg,
                segment=seq,
                start_ms=seq * 500,
                duration_ms=500,
                speech_ms=500,
            )
            assert resp.status_code == 200, resp.text

        fin_task = asyncio.create_task(
            client.post(f"/api/captures/{capture_id}/finalize", json={"last_seq": num_segments - 1})
        )
        engine = create_async_engine(database_url)
        saw_processing = False
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                async with engine.connect() as conn:
                    state = (
                        await conn.execute(
                            text("SELECT state FROM capture WHERE id = :cid"),
                            {"cid": capture_id},
                        )
                    ).scalar_one()
                if state == "processing":
                    saw_processing = True
                    break
                await asyncio.sleep(0.01)
        finally:
            await engine.dispose()

        assert saw_processing, "capture never entered processing before step two finished"
        # Hard-kill uvicorn right in the middle of step two.
        uvicorn_process.kill()
        fin_task.cancel()
        await asyncio.gather(fin_task, return_exceptions=True)

    # Confirm DB is still processing before restart.
    engine = create_async_engine(database_url)
    async with engine.connect() as conn:
        state_after_kill = (
            await conn.execute(
                text("SELECT state FROM capture WHERE id = :cid"),
                {"cid": capture_id},
            )
        ).scalar_one()
    await engine.dispose()
    assert state_after_kill == "processing"

    # Restart uvicorn: startup must pick up the processing capture and finish by itself.
    uvicorn_process.start()
    async with httpx.AsyncClient(base_url=uvicorn_process.base_url, timeout=30) as client:
        deadline = time.monotonic() + 30
        view = {}
        while time.monotonic() < deadline:
            resp = await client.get(f"/api/captures/{capture_id}")
            assert resp.status_code == 200
            view = resp.json()
            if view["state"] != "processing":
                break
            await asyncio.sleep(0.1)
        assert view["state"] == "finalized"
        assert view["transcription"] == "pending"

        aud = await client.get(f"/api/captures/{capture_id}/audio")
        assert aud.status_code == 200
        out_path = tmp_path / "recovered.ogg"
        out_path.write_bytes(aud.content)
        duration = probe_duration(out_path)
        expected_s = num_segments * 0.5
        assert abs(duration - expected_s) <= 0.5, f"duration {duration:.2f}s != {expected_s:.2f}s"


async def test_uvicorn_tcp_disconnect_does_not_cancel_join(
    uvicorn_process: UvicornProcess, tmp_path: Path
):
    """Closing the client TCP socket mid-finalize must not cancel the background join."""
    seg = generate_segment(tmp_path / "seg10.webm", seconds=5.0, frequency=440)
    async with httpx.AsyncClient(base_url=uvicorn_process.base_url, timeout=15) as client:
        created = await client.post(
            "/api/captures",
            json={
                "client_id": str(uuid.uuid4()),
                "kind": "note",
                "mime_type": "audio/webm;codecs=opus",
                "started_at": datetime.now(UTC).isoformat(),
            },
        )
        assert created.status_code == 201
        capture_id = created.json()["id"]
        put_resp = await client.put(
            f"/api/captures/{capture_id}/chunks/0",
            content=seg,
            headers={
                "X-Chunk-Sha256": sha256_hex(seg),
                "X-Chunk-Duration-Ms": "5000",
                "X-Chunk-Speech-Ms": "5000",
            },
        )
        assert put_resp.status_code == 200

    sock = socket.create_connection(("127.0.0.1", uvicorn_process.port), timeout=5)
    body = b'{"last_seq": 0}'
    req = (
        f"POST /api/captures/{capture_id}/finalize HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{uvicorn_process.port}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode() + body
    sock.sendall(req)
    # Close only once the server has begun the finalize: a fixed 30 ms sleep raced the server
    # under load (gate E: the request was never read, so the capture stayed 'recording').
    async with httpx.AsyncClient(base_url=uvicorn_process.base_url, timeout=15) as client:
        started_by = time.monotonic() + 15
        while time.monotonic() < started_by:
            state = (await client.get(f"/api/captures/{capture_id}")).json()["state"]
            if state != "recording":
                break
            await asyncio.sleep(0.01)
    sock.close()

    async with httpx.AsyncClient(base_url=uvicorn_process.base_url, timeout=15) as client:
        deadline = time.monotonic() + 15
        view = {}
        while time.monotonic() < deadline:
            view = (await client.get(f"/api/captures/{capture_id}")).json()
            if view["state"] != "processing":
                break
            await asyncio.sleep(0.05)
        assert view["state"] == "finalized"
        assert (await client.get(f"/api/captures/{capture_id}/audio")).status_code == 200
