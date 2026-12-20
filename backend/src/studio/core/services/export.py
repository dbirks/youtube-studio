"""Export a ready revision as a zip: MP4, SRT, VTT and a details text file.

Contract: docs/contracts/app.md — ``GET /api/revisions/{id}/export`` returns a
zip with the MP4, SRT, VTT and a text file of title, description and sources.

The zip is streamed, never buffered in memory or duplicated on disk: a
producer thread feeds ``zipfile`` into an OS pipe while the HTTP response
drains it in 64 KiB reads. Source files are copied by ``zipfile`` in 8 KiB
chunks (CPython ``shutil.copyfileobj``), so a large video passes through in
constant memory. Only ready revisions export; everything else is refused in
plain words before any byte is sent.
"""

import asyncio
import logging
import os
import re
import threading
import uuid
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.media import resolve_artifact_path
from studio.core.models import Artifact, Claim, Revision, Source
from studio.core.services.description import fallback_description
from studio.errors import ApiError

logger = logging.getLogger(__name__)

_CHUNK_BYTES = 64 * 1024
_NAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_name(text: str | None, fallback: str) -> str:
    """A readable, filesystem- and zip-safe basename.

    Only letters, digits, ``_`` and ``-`` survive (dots are dropped too, so no
    ``..`` can ever appear); runs collapse and the result is length-capped.
    """
    cleaned = _NAME_SAFE_RE.sub("-", text or "")
    cleaned = cleaned.replace(".", "")
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    cleaned = cleaned[:64].strip("-")
    return cleaned or fallback


async def _export_base_name(session: AsyncSession, rev: Revision) -> str:
    """The export basename: the revision title, versioned when it repeats.

    Several revisions of one project can share a title (re-renders of the same
    script); identical basenames would make their exports indistinguishable
    and their downloads overwrite one another. When another revision of the
    same project sanitizes to the same name, the revision number is appended
    as a version (``Title-v2``). The result stays within the same length cap
    and character set as :func:`safe_name`.
    """
    base = safe_name(rev.title, fallback=f"revision-{rev.number}")
    others = (
        await session.execute(
            select(Revision.number, Revision.title).where(
                Revision.project_id == rev.project_id, Revision.id != rev.id
            )
        )
    ).all()
    repeated = any(
        safe_name(title, fallback=f"revision-{number}") == base for number, title in others
    )
    if not repeated:
        return base
    suffix = f"-v{rev.number}"
    # Keep the same total length cap safe_name enforces.
    trimmed = base[: 64 - len(suffix)].strip("-")
    return f"{trimmed}{suffix}"


def _details_text(rev: Revision, sources: list[Source]) -> str:
    # Viewer-facing body from the script opening (guard-passing sentences
    # only); the mental object is an internal note, never copied verbatim.
    description = fallback_description(
        rev.script_text or "", dict(rev.mental_object or {}), rev.title or ""
    )
    lines = [f"Title: {rev.title or ''}".rstrip(), ""]
    lines += ["Description:", description or "(none recorded)", ""]
    lines.append("Sources:")
    if sources:
        lines += [f"- {src.title} ({src.url})" for src in sources]
    else:
        lines.append("- none recorded")
    return "\n".join(lines) + "\n"


async def _sources_for(session: AsyncSession, rev: Revision) -> list[Source]:
    claim_ids = [uuid.UUID(str(cid)) for cid in (rev.claim_ids or []) if str(cid)]
    if not claim_ids:
        return []
    source_ids = (
        (
            await session.execute(
                select(Claim.source_id).where(Claim.id.in_(claim_ids), Claim.source_id.is_not(None))
            )
        )
        .scalars()
        .all()
    )
    if not source_ids:
        return []
    rows = (await session.execute(select(Source).where(Source.id.in_(source_ids)))).scalars().all()
    by_id = {row.id: row for row in rows}
    ordered: list[Source] = []
    seen: set = set()
    for source_id in source_ids:
        if source_id is None:
            continue
        source = by_id.get(source_id)
        if source is not None and source.id not in seen:
            seen.add(source.id)
            ordered.append(source)
    return ordered


def _stream_zip(
    entries: list[tuple[str, Path]], details_name: str, details_text: str
) -> AsyncIterator[bytes]:
    """Yield the zip bytes as the producer thread writes them into a pipe."""
    read_fd, write_fd = os.pipe()
    errors: list[BaseException] = []

    def produce() -> None:
        try:
            with os.fdopen(write_fd, "wb") as raw:
                with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
                    for arcname, path in entries:
                        # MP4 is already compressed: store, do not burn CPU.
                        archive.write(path, arcname, compress_type=zipfile.ZIP_STORED)
                    archive.writestr(details_name, details_text.encode("utf-8"))
        except BaseException as exc:  # noqa: BLE001 - report via log, stream is open
            errors.append(exc)
            try:
                os.close(write_fd)
            except OSError:
                pass

    thread = threading.Thread(target=produce, name="export-zip", daemon=True)
    thread.start()

    async def chunks() -> AsyncIterator[bytes]:
        loop = asyncio.get_running_loop()
        try:
            while True:
                data = await loop.run_in_executor(None, os.read, read_fd, _CHUNK_BYTES)
                if not data:
                    break
                yield data
        finally:
            # Closing the read end wakes a blocked producer (BrokenPipeError),
            # which exits; the thread is a daemon so nothing can outlive us.
            try:
                os.close(read_fd)
            except OSError:
                pass
            if errors:
                logger.warning("export zip producer failed: %s", errors[0])

    return chunks()


async def build_export(session: AsyncSession, revision_id, media_dir: Path) -> StreamingResponse:
    """Validate and stream the export zip for a ready revision."""
    rev = await session.get(Revision, revision_id)
    if rev is None:
        raise ApiError(404, "not_found", "revision not found", revision_id=str(revision_id))
    if rev.state != "ready":
        raise ApiError(
            409,
            "invalid_state",
            "this revision is not ready yet; export needs a finished render",
            state=rev.state,
        )

    required = (
        ("video", rev.video_artifact_id, "video.mp4"),
        ("captions", rev.srt_artifact_id, "captions.srt"),
        ("captions", rev.vtt_artifact_id, "captions.vtt"),
    )
    paths: list[tuple[str, Path]] = []
    for label, artifact_id, suffix in required:
        if artifact_id is None:
            raise ApiError(
                409,
                "invalid_state",
                f"this revision is missing its {label} file; it cannot be exported",
            )
        artifact = await session.get(Artifact, artifact_id)
        if artifact is None or not artifact.path:
            raise ApiError(
                409,
                "invalid_state",
                f"this revision is missing its {label} file; it cannot be exported",
            )
        paths.append((suffix, resolve_artifact_path(media_dir, artifact.path)))

    base = await _export_base_name(session, rev)
    entries = [(f"{base}-{suffix}", path) for suffix, path in paths]
    details_name = f"{base}-details.txt"
    details_text = _details_text(rev, await _sources_for(session, rev))

    return StreamingResponse(
        _stream_zip(entries, details_name, details_text),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{base}.zip"',
            "X-Content-Type-Options": "nosniff",
        },
    )
