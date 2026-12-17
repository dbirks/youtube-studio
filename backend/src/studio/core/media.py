"""Content-addressed media storage, safe path resolution, and HTTP Range responses."""

import hashlib
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi.responses import Response, StreamingResponse

from studio.errors import ApiError

_STREAM_CHUNK_BYTES = 64 * 1024
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class StoredBlob:
    rel_path: str
    sha256: str
    size_bytes: int


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mkdir_durable(directory: Path) -> None:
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


def store_bytes(media_dir: Path, data: bytes) -> StoredBlob:
    """Persist bytes content-addressed under media_dir (write temp, fsync, rename)."""
    digest = hashlib.sha256(data).hexdigest()
    rel_path = f"blobs/{digest[:2]}/{digest}"
    dest = media_dir / rel_path
    if dest.is_file() and dest.stat().st_size == len(data):
        return StoredBlob(rel_path=rel_path, sha256=digest, size_bytes=len(data))

    tmp_dir = media_dir / ".tmp"
    _mkdir_durable(tmp_dir)
    tmp_path = tmp_dir / f".tmp-{uuid.uuid4().hex}"
    try:
        with open(tmp_path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _mkdir_durable(dest.parent)
        os.replace(tmp_path, dest)
        _fsync_dir(dest.parent)
    except BaseException:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise
    return StoredBlob(rel_path=rel_path, sha256=digest, size_bytes=len(data))


def resolve_artifact_path(media_dir: Path, rel_path: str | None) -> Path:
    """Resolve an artifact relative path strictly inside media_dir."""
    if not rel_path or "\x00" in rel_path:
        raise ApiError(403, "invalid_path", "artifact path is invalid")
    candidate_rel = Path(rel_path)
    if candidate_rel.is_absolute() or ".." in candidate_rel.parts:
        raise ApiError(403, "invalid_path", "artifact path escapes media directory")
    base = media_dir.resolve()
    resolved = (media_dir / candidate_rel).resolve()
    if resolved == base or not resolved.is_relative_to(base):
        raise ApiError(403, "invalid_path", "artifact path escapes media directory")
    if not resolved.is_file():
        raise ApiError(404, "not_found", "media file not found")
    return resolved


def parse_byte_range(range_header: str, file_size: int) -> tuple[int, int] | None:
    """Parse a single HTTP bytes Range header.

    Returns (start, end) inclusive, or None when the client sent multi-range.
    Raises ApiError(416) on malformed or unsatisfiable ranges.
    """
    spec = range_header.strip()
    if not spec.lower().startswith("bytes="):
        raise ApiError(416, "range_not_satisfiable", "unsupported range unit")
    if "," in spec:
        return None
    match = _RANGE_RE.match(spec)
    if match is None:
        raise ApiError(416, "range_not_satisfiable", "invalid range syntax")
    start_raw, end_raw = match.groups()
    if not start_raw and not end_raw:
        raise ApiError(416, "range_not_satisfiable", "empty byte range")
    if file_size <= 0:
        raise ApiError(416, "range_not_satisfiable", "file is empty")

    if start_raw == "":
        suffix = int(end_raw)
        if suffix <= 0:
            raise ApiError(416, "range_not_satisfiable", "suffix range must be positive")
        start = max(0, file_size - suffix)
        end = file_size - 1
        return start, end

    start = int(start_raw)
    if start >= file_size:
        raise ApiError(416, "range_not_satisfiable", "range start past end of file")
    if end_raw == "":
        end = file_size - 1
    else:
        end = min(int(end_raw), file_size - 1)
    if end < start:
        raise ApiError(416, "range_not_satisfiable", "range end precedes start")
    return start, end


def _iter_file_slice(path: Path, start: int, length: int):
    with open(path, "rb") as handle:
        handle.seek(start)
        remaining = length
        while remaining > 0:
            chunk = handle.read(min(_STREAM_CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


def range_file_response(path: Path, media_type: str, range_header: str | None) -> Response:
    """Build a 200 or 206 StreamingResponse (or 416) for a resolved media file."""
    file_size = path.stat().st_size
    if range_header is not None:
        try:
            parsed = parse_byte_range(range_header, file_size)
        except ApiError:
            return Response(
                status_code=416,
                headers={"Content-Range": f"bytes */{file_size}", "Accept-Ranges": "bytes"},
            )
        if parsed is not None:
            start, end = parsed
            length = end - start + 1
            return StreamingResponse(
                _iter_file_slice(path, start, length),
                status_code=206,
                media_type=media_type,
                headers={
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                    "Content-Length": str(length),
                    "Accept-Ranges": "bytes",
                    "X-Content-Type-Options": "nosniff",
                },
            )

    return StreamingResponse(
        _iter_file_slice(path, 0, file_size),
        status_code=200,
        media_type=media_type,
        headers={
            "Content-Length": str(file_size),
            "Accept-Ranges": "bytes",
            "X-Content-Type-Options": "nosniff",
        },
    )
