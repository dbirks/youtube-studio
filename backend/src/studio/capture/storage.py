"""Durable chunk storage and audio assembly.

Durability contract (capture-api.md rule 1): an acknowledgement means the chunk
file was written, fsynced, atomically renamed into place, the directory was
fsynced, and the database row committed — in that order — before the response.

Paths are always derived from server-side capture UUIDs and integer seq values,
never from client strings.
"""

import asyncio
import logging
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

#: ffmpeg wall-clock timeout for one decode/encode invocation.
FFMPEG_TIMEOUT_S = 120

#: Decoding/joining sample rate. Opus encodes natively at 48 kHz.
AUDIO_SAMPLE_RATE = 48000

#: Startup sweep removes abandoned temp work and .tmp files older than this.
STALE_WORK_AGE_S = 3600

_WORK_PREFIX = ".work-"
_TMP_PREFIX = ".tmp-"

logger = logging.getLogger(__name__)


class StorageError(Exception):
    """A storage or media-tooling failure."""


def _write_fsync(path: Path, data: bytes) -> None:
    with open(path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _fsync_file(path: Path) -> None:
    with open(path, "rb") as handle:
        os.fsync(handle.fileno())


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mkdir_durable(directory: Path) -> None:
    """Create a directory tree, fsyncing the parent of every directory created."""
    missing: list[Path] = []
    current = directory
    while True:
        try:
            current.stat()
            break
        except FileNotFoundError:
            missing.append(current)
            parent = current.parent
            if parent == current:
                break
            current = parent
    for path in reversed(missing):
        try:
            path.mkdir()
        except FileExistsError:
            continue
        _fsync_dir(path.parent)


def _atomic_place(tmp: Path, dest: Path) -> None:
    _mkdir_durable(dest.parent)
    os.replace(tmp, dest)
    _fsync_dir(dest.parent)


def _rmtree(directory: Path) -> None:
    shutil.rmtree(directory, ignore_errors=True)


def _concat_files(parts: list[Path], dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as out:
        for part in parts:
            with open(part, "rb") as handle:
                shutil.copyfileobj(handle, out, length=1024 * 1024)
        out.flush()
        os.fsync(out.fileno())


@dataclass(frozen=True)
class AssembledAudio:
    pcm_path: Path
    ogg_path: Path
    work_dir: Path
    segment_count: int


class ChunkStorage:
    def __init__(self, media_dir: Path) -> None:
        self.media_dir = Path(media_dir)

    def capture_dir(self, capture_id: uuid.UUID) -> Path:
        return self.media_dir / "captures" / str(capture_id)

    def chunk_path(self, capture_id: uuid.UUID, seq: int) -> Path:
        return self.capture_dir(capture_id) / "chunks" / f"{seq:06d}.webm"

    def chunk_relpath(self, capture_id: uuid.UUID, seq: int) -> str:
        return str(self.chunk_path(capture_id, seq).relative_to(self.media_dir))

    async def write_chunk_temp(self, capture_id: uuid.UUID, data: bytes) -> Path:
        """Write the body to a unique temp file in the capture dir and fsync it.

        The temp name is unique per request so a concurrent retry can never clobber
        a file another request is about to rename into place. The temp lives in the
        capture dir so the final rename stays on one filesystem (atomic).
        """
        directory = self.capture_dir(capture_id)
        await asyncio.to_thread(_mkdir_durable, directory)
        tmp = directory / f".tmp-{uuid.uuid4().hex}"
        await asyncio.to_thread(_write_fsync, tmp, data)
        return tmp

    async def commit_chunk_file(self, tmp: Path, capture_id: uuid.UUID, seq: int) -> None:
        """Atomically rename the temp file to its final path and fsync the directory."""
        await asyncio.to_thread(_atomic_place, tmp, self.chunk_path(capture_id, seq))

    def remove_file(self, path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass

    async def run_ffmpeg(self, args: list[str], *, tolerate_failure: bool = False) -> bool:
        """Run ffmpeg with an argument list (never a shell) under a timeout.

        Returns True on exit code 0. With ``tolerate_failure`` a nonzero exit is
        returned as False so callers can keep whatever partial output decodes.
        """
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            *args,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=FFMPEG_TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise StorageError("ffmpeg timed out") from None
        if proc.returncode != 0:
            if tolerate_failure:
                return False
            tail = (stderr or b"").decode(errors="replace")[-500:]
            raise StorageError(f"ffmpeg failed ({proc.returncode}): {tail}")
        return True

    async def assemble(
        self, capture_id: uuid.UUID, chunks: list[tuple[int, int]]
    ) -> AssembledAudio:
        """Join a capture's chunks into one Opus/ogg artifact.

        ``chunks`` is a list of (segment, seq); files must already be stored.
        Bytes are concatenated within a segment (in seq order), each segment is
        decoded separately, the decoded PCM streams are joined in segment order,
        and the result is encoded to ogg/Opus.

        This runs without a database row lock held: it can take seconds and the
        service layer commits its state checks before calling in. Chunk files are
        only ever replaced atomically, so a read here sees either the old or the
        new complete file, never a partial one.
        """
        if not chunks:
            raise StorageError("no chunks to assemble")
        by_segment: dict[int, list[tuple[int, Path]]] = {}
        for segment, seq in chunks:
            by_segment.setdefault(segment, []).append((seq, self.chunk_path(capture_id, seq)))
        for entries in by_segment.values():
            missing = [seq for seq, path in entries if not path.is_file()]
            if missing:
                raise StorageError(f"chunk files missing for segments: seqs {missing}")

        # Each assembly owns a fresh work directory so overlapping finalizes
        # cannot clobber each other's intermediates or output.
        work = self.capture_dir(capture_id) / f"{_WORK_PREFIX}{uuid.uuid4().hex}"
        try:
            await asyncio.to_thread(_mkdir_durable, work)
            pcm_parts: list[Path] = []
            for segment in sorted(by_segment):
                entries = sorted(by_segment[segment], key=lambda item: item[0])
                segment_webm = work / f"segment-{segment}.webm"
                await asyncio.to_thread(_concat_files, [path for _, path in entries], segment_webm)
                segment_pcm = work / f"segment-{segment}.pcm"
                # A gap inside a segment can make ffmpeg complain; keep whatever
                # decodes and let a fully undecodable segment be skipped.
                await self.run_ffmpeg(
                    [
                        "-i",
                        str(segment_webm),
                        "-vn",
                        "-ac",
                        "1",
                        "-ar",
                        str(AUDIO_SAMPLE_RATE),
                        "-c:a",
                        "pcm_s16le",
                        "-f",
                        "s16le",
                        str(segment_pcm),
                    ],
                    tolerate_failure=True,
                )
                if segment_pcm.is_file() and segment_pcm.stat().st_size > 0:
                    pcm_parts.append(segment_pcm)
            if not pcm_parts:
                raise StorageError("no segment produced decodable audio")

            joined_pcm = work / "joined.pcm"
            await asyncio.to_thread(_concat_files, pcm_parts, joined_pcm)
            ogg_path = work / "joined.ogg"
            await self.run_ffmpeg(
                [
                    "-f",
                    "s16le",
                    "-ar",
                    str(AUDIO_SAMPLE_RATE),
                    "-ac",
                    "1",
                    "-i",
                    str(joined_pcm),
                    "-c:a",
                    "libopus",
                    "-b:a",
                    "32k",
                    str(ogg_path),
                ]
            )
            return AssembledAudio(
                pcm_path=joined_pcm,
                ogg_path=ogg_path,
                work_dir=work,
                segment_count=len(by_segment),
            )
        except BaseException:
            await asyncio.to_thread(_rmtree, work)
            raise

    async def publish_assembled(self, capture_id: uuid.UUID, assembled: AssembledAudio) -> None:
        """Fsync the finished ogg and atomically place it at the final path."""
        dest = self.joined_audio_path(capture_id)

        def publish() -> None:
            _fsync_file(assembled.ogg_path)
            _atomic_place(assembled.ogg_path, dest)

        await asyncio.to_thread(publish)

    async def remove_work_dir(self, work_dir: Path) -> None:
        await asyncio.to_thread(_rmtree, work_dir)

    def joined_audio_path(self, capture_id: uuid.UUID) -> Path:
        return self.capture_dir(capture_id) / "assembled" / "joined.ogg"

    async def cleanup_stale(self, max_age_s: int = STALE_WORK_AGE_S) -> None:
        """Remove abandoned temp work dirs and .tmp files older than an hour."""
        cutoff = time.time() - max_age_s
        await asyncio.to_thread(self._cleanup_stale_sync, cutoff)

    def _cleanup_stale_sync(self, cutoff: float) -> None:
        captures_dir = self.media_dir / "captures"
        if not captures_dir.is_dir():
            return
        for capture_dir in captures_dir.iterdir():
            if not capture_dir.is_dir():
                continue
            try:
                self._cleanup_capture_dir(capture_dir, cutoff)
            except OSError as exc:
                logger.warning("stale cleanup failed in %s: %s", capture_dir, exc)

    def _cleanup_capture_dir(self, capture_dir: Path, cutoff: float) -> None:
        for entry in capture_dir.iterdir():
            # Never touch stored chunks.
            if entry.name == "chunks":
                continue
            try:
                mtime = entry.stat().st_mtime
            except FileNotFoundError:
                continue
            if entry.name == "assembled" and entry.is_dir():
                # Old shared intermediates; keep the final joined.ogg.
                for child in entry.iterdir():
                    if child.is_file() and child.name != "joined.ogg":
                        if child.stat().st_mtime < cutoff:
                            child.unlink()
            elif entry.name.startswith(_TMP_PREFIX) and entry.is_file():
                if mtime < cutoff:
                    entry.unlink()
            elif entry.is_dir():
                # Any other capture-dir directory is abandonware temp work.
                if mtime < cutoff:
                    _rmtree(entry)

    async def purge_capture(self, capture_id: uuid.UUID) -> bool:
        """Delete every file for a capture. Returns True if a directory existed."""
        directory = self.capture_dir(capture_id)
        if not directory.exists():
            return False
        await asyncio.to_thread(shutil.rmtree, directory)
        return True
