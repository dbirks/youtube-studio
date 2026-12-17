"""store(): content-addressed artifacts, Revision fields, ready transition.

Stores the MP4, poster, SRT, VTT, narration WAV and frames under the media
directory content-addressed (``core.media.store_bytes``: identical bytes are
stored once), fills every Revision field of the application contract, and
marks the revision ready through the core transition - which refuses failed
checks, missing files, hash mismatches and cues outside the duration.

Idempotent: re-storing the same revision with the same ``render_sha256``
returns the stored summary and creates no second artifact or revision.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.media import StoredBlob, resolve_artifact_path, store_bytes
from studio.core.models import Artifact, Revision
from studio.core.services.revisions import revision_summary_dict, transition_revision
from studio.errors import ApiError
from studio.production.media.script import (
    CheckRow,
    CueRow,
    SceneRow,
    ScriptRow,
    VoiceInfo,
)


class RevisionContent(BaseModel):
    """All Revision fields the produce pipeline fills (contract types)."""

    title: str
    mental_object: dict = Field(default_factory=dict)
    script_rows: list[ScriptRow]
    scene_rows: list[SceneRow]
    cue_rows: list[CueRow]
    claim_ids: list[str] = Field(default_factory=list)
    voice: VoiceInfo
    checks: list[CheckRow]
    duration_ms: int
    render_sha256: str
    script_text: str = ""


class ArtifactBundle(BaseModel):
    """Files produced by the media pipeline, ready to be stored."""

    video_path: Path
    poster_path: Path
    narration_path: Path
    srt: str
    vtt: str
    frame_paths: list[Path] = Field(default_factory=list)


async def _get_or_create_artifact(
    session: AsyncSession,
    revision: Revision,
    *,
    kind: str,
    title: str,
    mime_type: str | None,
    blob: StoredBlob,
    search_text: str | None = None,
) -> Artifact:
    """Reuse this revision's artifact for the same content when it exists."""
    existing = (
        (
            await session.execute(
                select(Artifact).where(
                    Artifact.revision_id == revision.id,
                    Artifact.kind == kind,
                    Artifact.sha256 == blob.sha256,
                )
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        return existing
    artifact = Artifact(
        project_id=revision.project_id,
        revision_id=revision.id,
        kind=kind,
        title=title,
        mime_type=mime_type,
        path=blob.rel_path,
        size_bytes=blob.size_bytes,
        sha256=blob.sha256,
        search_text=search_text,
    )
    session.add(artifact)
    await session.flush()
    return artifact


async def _store_text(
    session: AsyncSession,
    revision: Revision,
    media_dir: Path,
    *,
    kind: str,
    title: str,
    mime_type: str | None,
    text: str,
) -> Artifact:
    """Store inline text (captions) content-addressed, like any other file."""
    blob = await asyncio.to_thread(store_bytes, media_dir, text.encode("utf-8"))
    return await _get_or_create_artifact(
        session,
        revision,
        kind=kind,
        title=title,
        mime_type=mime_type,
        blob=blob,
        search_text=text,
    )


async def _store_file(
    session: AsyncSession,
    revision: Revision,
    media_dir: Path,
    *,
    kind: str,
    title: str,
    mime_type: str | None,
    path: Path,
    search_text: str | None = None,
) -> Artifact:
    data = await asyncio.to_thread(Path(path).read_bytes)
    blob = await asyncio.to_thread(store_bytes, media_dir, data)
    return await _get_or_create_artifact(
        session,
        revision,
        kind=kind,
        title=title,
        mime_type=mime_type,
        blob=blob,
        search_text=search_text,
    )


async def store(
    session: AsyncSession,
    revision_id,
    content: RevisionContent,
    artifacts: ArtifactBundle,
    *,
    media_dir: str | Path,
) -> dict:
    """Store every file, fill the Revision, and mark it ready via the core."""
    media_dir = Path(media_dir)
    media_dir.mkdir(parents=True, exist_ok=True)
    revision = (
        await session.execute(select(Revision).where(Revision.id == revision_id))
    ).scalar_one_or_none()
    if revision is None:
        raise ApiError(404, "not_found", "revision not found", revision_id=str(revision_id))
    if revision.state == "ready" and revision.render_sha256 == content.render_sha256:
        # Idempotent: the same input never produces a second artifact or state.
        return revision_summary_dict(revision)

    video = await _store_file(
        session,
        revision,
        media_dir,
        kind="video_mp4",
        title="video.mp4",
        mime_type="video/mp4",
        path=artifacts.video_path,
    )
    poster = await _store_file(
        session,
        revision,
        media_dir,
        kind="poster_png",
        title="poster.png",
        mime_type="image/png",
        path=artifacts.poster_path,
    )
    await _store_file(
        session,
        revision,
        media_dir,
        kind="narration_wav",
        title="narration.wav",
        mime_type="audio/wav",
        path=artifacts.narration_path,
    )
    srt = await _store_text(
        session,
        revision,
        media_dir,
        kind="srt",
        title="captions.srt",
        mime_type="application/x-subrip",
        text=artifacts.srt,
    )
    vtt = await _store_text(
        session,
        revision,
        media_dir,
        kind="vtt",
        title="captions.vtt",
        mime_type="text/vtt",
        text=artifacts.vtt,
    )
    for frame_path in artifacts.frame_paths:
        await _store_file(
            session,
            revision,
            media_dir,
            kind="frame",
            title=Path(frame_path).name,
            mime_type="image/png",
            path=frame_path,
        )

    revision.video_artifact_id = video.id
    revision.poster_artifact_id = poster.id
    revision.srt_artifact_id = srt.id
    revision.vtt_artifact_id = vtt.id
    revision.script = [row.model_dump() for row in content.script_rows]
    revision.scenes = [row.model_dump() for row in content.scene_rows]
    revision.cues = [row.model_dump() for row in content.cue_rows]
    revision.claim_ids = list(content.claim_ids)
    revision.voice = {"model": content.voice.model, "voice": content.voice.voice}
    revision.checks = [row.model_dump() for row in content.checks]
    revision.render_sha256 = content.render_sha256
    revision.duration_ms = content.duration_ms
    revision.title = content.title
    revision.mental_object = dict(content.mental_object)
    revision.script_text = content.script_text or " ".join(
        row.written for row in content.script_rows
    )
    await session.flush()

    # The stored video must resolve inside the media directory and match the
    # recorded hash; transition_revision enforces this and the other
    # ready-invariants (including refusing failed checks).
    resolved = resolve_artifact_path(media_dir, video.path)
    if not resolved.is_file():
        raise ApiError(409, "invalid_state", "the stored video file is missing")

    summary = await transition_revision(session, revision_id, "ready", media_dir=media_dir)
    return summary
