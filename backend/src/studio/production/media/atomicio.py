"""Atomic file writes: temp file, fsync, rename. A crash never leaves a
half-written artifact at its final path, and readers never observe partial
content (the rename is atomic on POSIX)."""

from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path

import numpy as np

from studio.voice import audio


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic_bytes(path: Path, data: bytes) -> None:
    """Write bytes to ``path`` via a temp file in the same directory."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".tmp-{uuid.uuid4().hex}"
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


def write_atomic_wav(path: Path, pcm: np.ndarray, sample_rate: int) -> None:
    """Write int16 mono PCM to a WAV file (via the voice writer) atomically."""
    tmp = Path(path).parent / f".tmp-{uuid.uuid4().hex}.wav"
    try:
        audio.write_wav(tmp, pcm, sample_rate)
        write_atomic_bytes(path, tmp.read_bytes())
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


async def write_atomic_bytes_async(path: Path, data: bytes) -> None:
    await asyncio.to_thread(write_atomic_bytes, path, data)


async def write_atomic_wav_async(path: Path, pcm: np.ndarray, sample_rate: int) -> None:
    await asyncio.to_thread(write_atomic_wav, path, pcm, sample_rate)


async def copy_atomic(source: Path, destination: Path) -> None:
    data = await asyncio.to_thread(Path(source).read_bytes)
    await write_atomic_bytes_async(Path(destination), data)
