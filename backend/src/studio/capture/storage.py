"""Durable chunk storage and streaming audio assembly.

Durability contract (capture-api.md rule 1): an acknowledgement means the chunk
file was written, fsynced, atomically renamed into place, the directory was
fsynced, and the database row committed — in that order — before the response.

Temp chunk files live in ``media_dir/.tmp`` (same filesystem) so a purge can
remove a capture directory without racing chunk uploads. Streaming PCM pipes
directly from decoder ffmpeg to SpeechStreamAnalyzer and encoder ffmpeg, so no
uncompressed PCM is ever written to disk.
"""

import asyncio
import logging
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from studio.capture import speech
from studio.capture.media import ChunkRef, DecodeSubRun, build_decode_runs

#: Minimum ffmpeg wall-clock timeout (seconds); scales up with audio length.
FFMPEG_TIMEOUT_S = 120

#: Decoding/joining sample rate. Opus encodes natively at 48 kHz.
AUDIO_SAMPLE_RATE = 48000

#: Startup sweep removes abandoned temp work and .tmp files older than this.
STALE_WORK_AGE_S = 3600

_WORK_PREFIX = ".work-"
_TMP_PREFIX = ".tmp-"
_TRANSIENT_STDERR_MARKERS = (
    "no space left on device",
    "file too large",
    "cannot allocate memory",
    "disk quota exceeded",
    "read-only file system",
)

logger = logging.getLogger(__name__)


class StorageError(Exception):
    """A storage or media-tooling failure."""


class TransientStorageError(StorageError):
    """Retryable storage/IO/timeout/signal failure."""


class UndecodableAudioError(StorageError):
    """All runs produced zero decodable PCM without transient IO errors."""


def compute_ffmpeg_timeout(expected_duration_ms: int, total_bytes: int) -> float:
    """Scale ffmpeg timeout with recording length (minimum 120 s in production)."""
    if FFMPEG_TIMEOUT_S < 120:
        return float(FFMPEG_TIMEOUT_S)
    estimated_s = max(expected_duration_ms / 1000.0, total_bytes / 4000.0)
    return max(float(FFMPEG_TIMEOUT_S), estimated_s * 0.5 + 60.0)


def _write_fsync(path: Path, data: bytes) -> None:
    try:
        with open(path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        raise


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


def _rmtree_tolerate_missing(directory: Path) -> None:
    def _onexc(_func: object, _path: object, exc: BaseException) -> None:
        if isinstance(exc, FileNotFoundError):
            return
        raise exc

    try:
        shutil.rmtree(directory, onexc=_onexc)
    except FileNotFoundError:
        pass


def _is_transient_ffmpeg_error(returncode: int, stderr_lower: str) -> bool:
    if returncode < 0:
        return True
    return any(marker in stderr_lower for marker in _TRANSIENT_STDERR_MARKERS)


async def _kill_and_reap(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None:
        return
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        await proc.wait()
    except BaseException:
        pass


@dataclass(frozen=True)
class RunDecodeResult:
    seqs: tuple[int, ...]
    expected_ms: int
    decoded_bytes: int
    decoded_ms: float
    ok: bool
    error: str | None = None


@dataclass(frozen=True)
class AssembledAudio:
    ogg_path: Path
    work_dir: Path
    speech_analysis: speech.SpeechAnalysis
    run_results: tuple[RunDecodeResult, ...]
    expected_duration_ms: int
    decoded_duration_ms: float
    all_runs_ok: bool


class ChunkStorage:
    def __init__(self, media_dir: Path) -> None:
        self.media_dir = Path(media_dir)

    @property
    def tmp_dir(self) -> Path:
        return self.media_dir / ".tmp"

    def capture_dir(self, capture_id: uuid.UUID) -> Path:
        return self.media_dir / "captures" / str(capture_id)

    def chunk_path(self, capture_id: uuid.UUID, seq: int) -> Path:
        return self.capture_dir(capture_id) / "chunks" / f"{seq:06d}.webm"

    def chunk_relpath(self, capture_id: uuid.UUID, seq: int) -> str:
        return str(self.chunk_path(capture_id, seq).relative_to(self.media_dir))

    async def write_chunk_temp(self, capture_id: uuid.UUID, data: bytes) -> Path:
        """Write the body to a unique temp file in media_dir/.tmp and fsync it."""
        _ = capture_id
        await asyncio.to_thread(_mkdir_durable, self.tmp_dir)
        tmp = self.tmp_dir / f"{_TMP_PREFIX}{uuid.uuid4().hex}"
        try:
            await asyncio.to_thread(_write_fsync, tmp, data)
        except BaseException:
            self.remove_file(tmp)
            raise
        return tmp

    async def commit_chunk_file(self, tmp: Path, capture_id: uuid.UUID, seq: int) -> None:
        """Atomically rename the temp file to its final path and fsync the directory."""
        await asyncio.to_thread(_atomic_place, tmp, self.chunk_path(capture_id, seq))

    def remove_file(self, path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass

    def joined_audio_path(self, capture_id: uuid.UUID) -> Path:
        return self.capture_dir(capture_id) / "assembled" / "joined.ogg"

    async def publish_assembled(self, capture_id: uuid.UUID, assembled: AssembledAudio) -> None:
        """Fsync the finished ogg and atomically place it at the final path."""
        dest = self.joined_audio_path(capture_id)

        def publish() -> None:
            _fsync_file(assembled.ogg_path)
            _atomic_place(assembled.ogg_path, dest)

        await asyncio.to_thread(publish)

    async def remove_work_dir(self, work_dir: Path) -> None:
        await asyncio.to_thread(_rmtree_tolerate_missing, work_dir)

    async def assemble(self, capture_id: uuid.UUID, chunks: list[ChunkRef]) -> AssembledAudio:
        """Stream-decode runs in seq order, analyze speech, and encode joined.ogg."""
        if not chunks:
            raise StorageError("no chunks to assemble")
        ordered = sorted(chunks, key=lambda item: item.seq)
        missing_files = [chunk.seq for chunk in ordered if not chunk.path.is_file()]
        if missing_files:
            raise TransientStorageError(f"chunk files missing on disk: seqs {missing_files}")

        try:
            sub_runs = await asyncio.to_thread(build_decode_runs, ordered)
        except OSError as exc:
            raise TransientStorageError(f"failed reading chunk headers: {exc}") from exc

        expected_duration_ms = sum(chunk.duration_ms for chunk in ordered)
        total_bytes = sum(chunk.size_bytes for chunk in ordered)
        timeout_s = compute_ffmpeg_timeout(expected_duration_ms, total_bytes)

        work = self.capture_dir(capture_id) / f"{_WORK_PREFIX}{uuid.uuid4().hex}"
        await asyncio.to_thread(_mkdir_durable, work)
        ogg_path = work / "joined.ogg"

        decoder_proc: asyncio.subprocess.Process | None = None
        encoder_proc: asyncio.subprocess.Process | None = None
        encoder_stderr_task: asyncio.Task[bytes] | None = None
        analyzer = speech.SpeechStreamAnalyzer()
        run_results: list[RunDecodeResult] = []
        total_decoded_bytes = 0

        async def _ensure_encoder() -> asyncio.subprocess.Process:
            nonlocal encoder_proc, encoder_stderr_task
            if encoder_proc is None:
                encoder_proc = await asyncio.create_subprocess_exec(
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-f",
                    "s16le",
                    "-ar",
                    str(AUDIO_SAMPLE_RATE),
                    "-ac",
                    "1",
                    "-i",
                    "pipe:0",
                    "-c:a",
                    "libopus",
                    "-b:a",
                    "32k",
                    str(ogg_path),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
                assert encoder_proc.stderr is not None
                encoder_stderr_task = asyncio.create_task(encoder_proc.stderr.read())
            return encoder_proc

        async def _decode_sub_run(sub_run: DecodeSubRun) -> RunDecodeResult:
            nonlocal decoder_proc, total_decoded_bytes
            decoder_proc = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-vn",
                "-ac",
                "1",
                "-ar",
                str(AUDIO_SAMPLE_RATE),
                "-c:a",
                "pcm_s16le",
                "-f",
                "s16le",
                "pipe:1",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            assert decoder_proc.stdin is not None
            assert decoder_proc.stdout is not None
            assert decoder_proc.stderr is not None

            run_decoded_bytes = 0
            stderr_chunks: list[bytes] = []

            async def _feed() -> None:
                assert decoder_proc is not None and decoder_proc.stdin is not None
                try:
                    if sub_run.prefix_header:
                        decoder_proc.stdin.write(sub_run.prefix_header)
                        await decoder_proc.stdin.drain()
                    for chunk in sub_run.chunks:
                        try:
                            handle = await asyncio.to_thread(open, chunk.path, "rb")
                        except OSError as exc:
                            raise TransientStorageError(
                                f"failed opening chunk {chunk.seq}: {exc}"
                            ) from exc
                        try:
                            while True:
                                try:
                                    piece = await asyncio.to_thread(handle.read, 262144)
                                except OSError as exc:
                                    raise TransientStorageError(
                                        f"failed reading chunk {chunk.seq}: {exc}"
                                    ) from exc
                                if not piece:
                                    break
                                decoder_proc.stdin.write(piece)
                                await decoder_proc.stdin.drain()
                        finally:
                            await asyncio.to_thread(handle.close)
                    decoder_proc.stdin.close()
                except (BrokenPipeError, ConnectionResetError):
                    pass

            async def _pump_pcm() -> None:
                nonlocal run_decoded_bytes, total_decoded_bytes
                assert decoder_proc is not None and decoder_proc.stdout is not None
                while True:
                    pcm = await decoder_proc.stdout.read(65536)
                    if not pcm:
                        break
                    enc = await _ensure_encoder()
                    assert enc.stdin is not None
                    analyzer.feed(pcm)
                    try:
                        enc.stdin.write(pcm)
                        await enc.stdin.drain()
                    except (BrokenPipeError, ConnectionResetError) as exc:
                        err_bytes = b""
                        if encoder_stderr_task is not None:
                            err_bytes = await encoder_stderr_task
                        await enc.wait()
                        msg = err_bytes.decode(errors="replace")[-500:]
                        raise TransientStorageError(
                            f"ffmpeg encoder closed pipe ({enc.returncode}): {msg}"
                        ) from exc
                    run_decoded_bytes += len(pcm)
                    total_decoded_bytes += len(pcm)

            async def _read_err() -> None:
                assert decoder_proc is not None and decoder_proc.stderr is not None
                stderr_chunks.append(await decoder_proc.stderr.read())

            async with asyncio.TaskGroup() as tg:
                tg.create_task(_feed())
                tg.create_task(_pump_pcm())
                tg.create_task(_read_err())

            rc = await decoder_proc.wait()
            decoder_proc = None
            stderr_text = b"".join(stderr_chunks).decode(errors="replace")[-500:]
            if rc != 0 and _is_transient_ffmpeg_error(rc, stderr_text.lower()):
                raise TransientStorageError(f"ffmpeg decoder failed ({rc}): {stderr_text}")

            decoded_ms = (run_decoded_bytes / (2 * AUDIO_SAMPLE_RATE)) * 1000.0
            return RunDecodeResult(
                seqs=tuple(chunk.seq for chunk in sub_run.chunks),
                expected_ms=sub_run.expected_ms,
                decoded_bytes=run_decoded_bytes,
                decoded_ms=decoded_ms,
                ok=(rc == 0 and run_decoded_bytes > 0),
                error=stderr_text if rc != 0 else None,
            )

        try:
            async with asyncio.timeout(timeout_s):
                for sub_run in sub_runs:
                    run_results.append(await _decode_sub_run(sub_run))

                if total_decoded_bytes == 0 or encoder_proc is None:
                    raise UndecodableAudioError("no segment produced decodable audio")

                assert encoder_proc.stdin is not None
                try:
                    encoder_proc.stdin.close()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                enc_stderr_bytes = (
                    await encoder_stderr_task if encoder_stderr_task is not None else b""
                )
                enc_rc = await encoder_proc.wait()
                encoder_proc = None
                if enc_rc != 0 or not ogg_path.is_file() or ogg_path.stat().st_size == 0:
                    tail = enc_stderr_bytes.decode(errors="replace")[-500:]
                    raise TransientStorageError(f"ffmpeg encoder failed ({enc_rc}): {tail}")

            speech_analysis = analyzer.finish()
            decoded_duration_ms = (total_decoded_bytes / (2 * AUDIO_SAMPLE_RATE)) * 1000.0
            return AssembledAudio(
                ogg_path=ogg_path,
                work_dir=work,
                speech_analysis=speech_analysis,
                run_results=tuple(run_results),
                expected_duration_ms=expected_duration_ms,
                decoded_duration_ms=decoded_duration_ms,
                all_runs_ok=all(result.ok for result in run_results),
            )
        except TimeoutError as exc:
            await _kill_and_reap(decoder_proc)
            await _kill_and_reap(encoder_proc)
            if encoder_stderr_task is not None and not encoder_stderr_task.done():
                encoder_stderr_task.cancel()
                await asyncio.gather(encoder_stderr_task, return_exceptions=True)
            await asyncio.to_thread(_rmtree_tolerate_missing, work)
            raise TransientStorageError("ffmpeg timed out") from exc
        except BaseException:
            await _kill_and_reap(decoder_proc)
            await _kill_and_reap(encoder_proc)
            if encoder_stderr_task is not None and not encoder_stderr_task.done():
                encoder_stderr_task.cancel()
                await asyncio.gather(encoder_stderr_task, return_exceptions=True)
            await asyncio.to_thread(_rmtree_tolerate_missing, work)
            raise

    async def cleanup_stale(self, max_age_s: int = STALE_WORK_AGE_S) -> None:
        """Remove abandoned temp work dirs and .tmp files older than an hour."""
        cutoff = time.time() - max_age_s
        await asyncio.to_thread(self._cleanup_stale_sync, cutoff)

    def _cleanup_stale_sync(self, cutoff: float) -> None:
        if self.tmp_dir.is_dir():
            for entry in self.tmp_dir.iterdir():
                try:
                    if entry.name.startswith(_TMP_PREFIX) and entry.is_file():
                        if entry.stat().st_mtime < cutoff:
                            entry.unlink()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    logger.warning("stale tmp cleanup failed for %s: %s", entry, exc)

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
            if entry.name == "chunks":
                continue
            try:
                mtime = entry.stat().st_mtime
            except FileNotFoundError:
                continue
            if entry.name == "assembled" and entry.is_dir():
                for child in entry.iterdir():
                    if child.is_file() and child.name != "joined.ogg":
                        if child.stat().st_mtime < cutoff:
                            child.unlink()
            elif entry.name.startswith(_TMP_PREFIX) and entry.is_file():
                if mtime < cutoff:
                    entry.unlink()
            elif entry.is_dir():
                if mtime < cutoff:
                    _rmtree_tolerate_missing(entry)

    async def purge_capture(self, capture_id: uuid.UUID) -> bool:
        """Delete every file for a capture, tolerating already-missing files."""
        directory = self.capture_dir(capture_id)
        if not directory.exists():
            return False
        await asyncio.to_thread(_rmtree_tolerate_missing, directory)
        return True
