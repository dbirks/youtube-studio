"""Helpers: ffmpeg-generated audio fixtures and HTTP request wrappers."""

import hashlib
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx

MIME = "audio/webm;codecs=opus"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run(args: list[str]) -> None:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
        check=True,
        capture_output=True,
    )


def generate_segment(
    dest: Path, seconds: float, kind: str = "speech", frequency: int = 440
) -> bytes:
    """Create a real webm/opus file: sine tone (speech-like) or anullsrc silence."""
    if kind == "silence":
        input_args = ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono"]
        extra = ["-t", str(seconds)]
    elif kind == "noise":
        input_args = [
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=r=48000:color=pink:amplitude=0.4:duration={seconds}",
        ]
        extra = []
    else:
        input_args = [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={frequency}:sample_rate=48000:duration={seconds}",
        ]
        extra = []
    _run([*input_args, *extra, "-c:a", "libopus", "-f", "webm", str(dest)])
    return dest.read_bytes()


def split_chunks(data: bytes, count: int) -> list[bytes]:
    """Split bytes at arbitrary (uneven) boundaries, like a real recorder would."""
    size = max(1, len(data) // count)
    return [data[offset : offset + size] for offset in range(0, len(data), size)]


def probe_duration(path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(result.stdout.strip())


def probe_window_freqs(path: Path, window_s: float = 0.5) -> list[float]:
    """Return the dominant frequency (Hz) in each consecutive ``window_s`` window."""
    import numpy as np

    pcm_proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-ac",
            "1",
            "-ar",
            "48000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
    )
    samples = np.frombuffer(pcm_proc.stdout, dtype="<i2").astype(np.float64)
    win = int(48000 * window_s)
    freqs = np.fft.rfftfreq(win, d=1.0 / 48000.0)
    out: list[float] = []
    for start in range(0, len(samples) - win + 1, win):
        chunk = samples[start : start + win]
        spectrum = np.abs(np.fft.rfft(chunk))
        spectrum[0] = 0.0
        out.append(float(freqs[int(np.argmax(spectrum))]))
    return out


async def create_capture(
    client: httpx.AsyncClient, client_id: str | None = None, kind: str = "note"
) -> dict:
    body = {
        "client_id": client_id or str(uuid.uuid4()),
        "kind": kind,
        "mime_type": MIME,
        "device_label": "pytest microphone",
        "started_at": datetime.now(UTC).isoformat(),
    }
    response = await client.post("/api/captures", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def put_chunk(
    client: httpx.AsyncClient,
    capture_id: str,
    seq: int,
    data: bytes,
    *,
    segment: int = 0,
    start_ms: int = 0,
    duration_ms: int = 0,
    speech_ms: int = 0,
    sha256: str | None = None,
) -> httpx.Response:
    headers = {
        "X-Chunk-Sha256": sha256 if sha256 is not None else sha256_hex(data),
        "X-Chunk-Segment": str(segment),
        "X-Chunk-Start-Ms": str(start_ms),
        "X-Chunk-Duration-Ms": str(duration_ms),
        "X-Chunk-Speech-Ms": str(speech_ms),
    }
    return await client.put(
        f"/api/captures/{capture_id}/chunks/{seq}", content=data, headers=headers
    )


async def finalize(client: httpx.AsyncClient, capture_id: str, last_seq: int) -> httpx.Response:
    return await client.post(f"/api/captures/{capture_id}/finalize", json={"last_seq": last_seq})
