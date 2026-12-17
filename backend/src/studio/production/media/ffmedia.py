"""ffmpeg/ffprobe subprocess helpers. Argument lists only (never a shell),
bounded timeouts, and errors that carry the tool's own message."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

FFMPEG_TIMEOUT_S = 180


class FFmpegError(Exception):
    """An ffmpeg/ffprobe invocation failed."""


async def run_ffmpeg(args: list[str], *, timeout_s: float = FFMPEG_TIMEOUT_S) -> None:
    """Run ffmpeg with ``args`` (no leading 'ffmpeg'); raise FFmpegError."""
    cmd = ["ffmpeg", "-v", "error", *args]
    await _run(cmd, timeout_s)


async def run_ffmpeg_verbose(args: list[str], *, timeout_s: float = FFMPEG_TIMEOUT_S) -> str:
    """Run ffmpeg at default log level; return stderr (filter summaries)."""
    cmd = ["ffmpeg", *args]
    _stdout, stderr = await _run(cmd, timeout_s)
    return stderr


async def run_ffprobe(path: str | Path) -> dict:
    """ffprobe JSON facts (streams + format) for one file."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    text = await _run(cmd, FFMPEG_TIMEOUT_S)
    try:
        return json.loads(text[0])
    except ValueError as exc:
        raise FFmpegError(f"ffprobe returned non-JSON output for {path}") from exc


async def _run(cmd: list[str], timeout_s: float) -> tuple[str, str]:
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            cmd,
            stdin=subprocess.DEVNULL,  # a background job that reads the terminal is frozen
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise FFmpegError(f"{cmd[0]} timed out after {timeout_s}s") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace")[:400].strip()
        raise FFmpegError(f"{cmd[0]} failed ({result.returncode}): {detail}")
    return result.stdout.decode("utf-8", "replace"), result.stderr.decode("utf-8", "replace")


def video_stream(probe: dict) -> dict | None:
    for stream in probe.get("streams") or []:
        if isinstance(stream, dict) and stream.get("codec_type") == "video":
            return stream
    return None


def audio_stream(probe: dict) -> dict | None:
    for stream in probe.get("streams") or []:
        if isinstance(stream, dict) and stream.get("codec_type") == "audio":
            return stream
    return None


def format_duration_s(probe: dict) -> float | None:
    raw = (probe.get("format") or {}).get("duration")
    try:
        return float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None
