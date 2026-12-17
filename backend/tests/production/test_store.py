"""store(): content-addressed artifacts, every Revision field filled, the core
ready transition, refusal of failed checks / out-of-range cues, and
idempotence (no second artifact, no second state change)."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.models import Artifact, Candidate, Project, Revision
from studio.errors import ApiError
from studio.production.media.script import (
    CheckRow,
    CueRow,
    SceneRow,
    ScriptRow,
    VoiceInfo,
)
from studio.production.media.store import ArtifactBundle, RevisionContent, store

from .fake_inference import tone_pcm, wav_bytes

VIDEO_BYTES = b"fake-rendered-video-bytes-for-the-store-test"
POSTER_BYTES = b"\x89PNG\r\n\x1a\n" + b"poster-bytes" * 32
FRAME_BYTES = b"\x89PNG\r\n\x1a\n" + b"frame-bytes" * 16
SRT_TEXT = "1\n00:00:00,000 --> 00:00:01,000\nThe table is huge.\n"
VTT_TEXT = "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nThe table is huge.\n"
DURATION_MS = 2000


async def seed_revision(session: AsyncSession) -> tuple[Project, Candidate, Revision]:
    project = Project(slug=f"produce-{uuid.uuid4().hex[:8]}", title="Produce test")
    session.add(project)
    await session.flush()
    candidate = Candidate(project_id=project.id, title="Candidate")
    session.add(candidate)
    await session.flush()
    revision = Revision(
        candidate_id=candidate.id, project_id=project.id, number=1, state="checking"
    )
    session.add(revision)
    await session.commit()
    return project, candidate, revision


def make_content(render_sha256: str, *, checks: list[CheckRow] | None = None) -> RevisionContent:
    return RevisionContent(
        title="Why one lookup reads 24 rows",
        mental_object={"name": "an index seek", "one_line": "find one row without scanning"},
        script_rows=[
            ScriptRow(
                id="s1",
                written="The table is huge.",
                spoken="The table is huge.",
                start_ms=0,
                end_ms=1000,
                scene_id="a",
            ),
            ScriptRow(
                id="s2",
                written="One lookup reads one row.",
                spoken="One lookup reads one row.",
                start_ms=1000,
                end_ms=2000,
                scene_id="a",
            ),
        ],
        scene_rows=[
            SceneRow(
                id="a",
                title="Table",
                showing="a huge table",
                simplifies="indexing",
                start_ms=0,
                end_ms=DURATION_MS,
            )
        ],
        cue_rows=[
            CueRow(start_ms=0, end_ms=1000, text="The table is huge."),
            CueRow(start_ms=1000, end_ms=2000, text="One lookup reads one row."),
        ],
        claim_ids=["c1"],
        voice=VoiceInfo(),
        checks=checks
        or [CheckRow(code="format", label="Video format", status="pass", detail="ok")],
        duration_ms=DURATION_MS,
        render_sha256=render_sha256,
    )


def make_bundle(tmp_path: Path, video_bytes: bytes = VIDEO_BYTES) -> ArtifactBundle:
    video = tmp_path / "video.mp4"
    video.write_bytes(video_bytes)
    poster = tmp_path / "poster.png"
    poster.write_bytes(POSTER_BYTES)
    narration = tmp_path / "narration.wav"
    narration.write_bytes(wav_bytes(tone_pcm(0.5)))
    frame_a = tmp_path / "frame-a.png"
    frame_a.write_bytes(FRAME_BYTES)
    frame_b = tmp_path / "frame-b.png"
    frame_b.write_bytes(FRAME_BYTES + b"x")
    return ArtifactBundle(
        video_path=video,
        poster_path=poster,
        narration_path=narration,
        srt=SRT_TEXT,
        vtt=VTT_TEXT,
        frame_paths=[frame_a, frame_b],
    )


async def test_store_marks_ready_and_fills_every_field(db_session, tmp_path):
    _project, candidate, revision = await seed_revision(db_session)
    revision_id = revision.id
    media_dir = tmp_path / "media"
    content = make_content(hashlib.sha256(VIDEO_BYTES).hexdigest())
    summary = await store(
        db_session, revision_id, content, make_bundle(tmp_path), media_dir=media_dir
    )
    assert summary["state"] == "ready"
    await db_session.commit()

    stored = (
        await db_session.execute(select(Revision).where(Revision.id == revision_id))
    ).scalar_one()
    assert stored.state == "ready"
    assert stored.title == content.title
    assert stored.mental_object == content.mental_object
    assert stored.duration_ms == DURATION_MS
    assert stored.render_sha256 == content.render_sha256
    assert [row["id"] for row in stored.script] == ["s1", "s2"]
    assert [row["id"] for row in stored.scenes] == ["a"]
    assert [row["text"] for row in stored.cues] == [
        "The table is huge.",
        "One lookup reads one row.",
    ]
    assert stored.claim_ids == ["c1"]
    assert stored.voice == {"model": "kokoro-82m", "voice": "af_heart"}
    assert [row["code"] for row in stored.checks] == ["format"]
    assert stored.script_text == "The table is huge. One lookup reads one row."
    assert stored.video_artifact_id is not None
    assert stored.poster_artifact_id is not None
    assert stored.srt_artifact_id is not None
    assert stored.vtt_artifact_id is not None
    assert stored.ready_at is not None

    kinds = (
        (
            await db_session.execute(
                select(Artifact.kind)
                .where(Artifact.revision_id == revision_id)
                .order_by(Artifact.kind)
            )
        )
        .scalars()
        .all()
    )
    assert kinds == ["frame", "frame", "narration_wav", "poster_png", "srt", "video_mp4", "vtt"]

    candidate_row = (
        await db_session.execute(select(Candidate).where(Candidate.id == candidate.id))
    ).scalar_one()
    assert candidate_row.latest_ready_revision_id == revision_id


async def test_store_refuses_failed_checks(db_session, tmp_path):
    _project, _candidate, revision = await seed_revision(db_session)
    revision_id = revision.id
    checks = [
        CheckRow(code="format", label="Video format", status="pass", detail="ok"),
        CheckRow(code="words", label="Spoken words", status="fail", detail="dropped 'not'"),
    ]
    content = make_content(hashlib.sha256(VIDEO_BYTES).hexdigest(), checks=checks)
    with pytest.raises(ApiError) as excinfo:
        await store(
            db_session, revision_id, content, make_bundle(tmp_path), media_dir=tmp_path / "media"
        )
    assert excinfo.value.status_code == 409
    assert "words" in str(excinfo.value)
    await db_session.rollback()
    stored = (
        await db_session.execute(select(Revision).where(Revision.id == revision_id))
    ).scalar_one()
    assert stored.state == "checking"  # never marked ready


async def test_store_refuses_cues_outside_duration(db_session, tmp_path):
    _project, _candidate, revision = await seed_revision(db_session)
    revision_id = revision.id
    content = make_content(hashlib.sha256(VIDEO_BYTES).hexdigest())
    content.cue_rows = [
        CueRow(start_ms=0, end_ms=1000, text="The table is huge."),
        CueRow(start_ms=1000, end_ms=5000, text="One lookup reads one row."),
    ]
    with pytest.raises(ApiError) as excinfo:
        await store(
            db_session, revision_id, content, make_bundle(tmp_path), media_dir=tmp_path / "media"
        )
    assert excinfo.value.status_code == 409
    assert "cues" in str(excinfo.value).lower()


async def test_store_is_idempotent(db_session, tmp_path):
    _project, _candidate, revision = await seed_revision(db_session)
    revision_id = revision.id
    media_dir = tmp_path / "media"
    sha = hashlib.sha256(VIDEO_BYTES).hexdigest()
    content = make_content(sha)
    bundle = make_bundle(tmp_path)
    first = await store(db_session, revision_id, content, bundle, media_dir=media_dir)
    await db_session.commit()
    video_artifact = (
        (
            await db_session.execute(
                select(Artifact).where(
                    Artifact.revision_id == revision_id, Artifact.kind == "video_mp4"
                )
            )
        )
        .scalars()
        .one()
    )
    stored_path = media_dir / video_artifact.path
    first_mtime = stored_path.stat().st_mtime_ns
    first_sha = hashlib.sha256(stored_path.read_bytes()).hexdigest()

    second = await store(db_session, revision_id, content, bundle, media_dir=media_dir)
    await db_session.commit()
    assert second == first
    count = (
        await db_session.execute(
            select(func.count()).select_from(Artifact).where(Artifact.revision_id == revision_id)
        )
    ).scalar_one()
    assert count == 7  # no second artifact for the same content
    assert stored_path.stat().st_mtime_ns == first_mtime
    assert hashlib.sha256(stored_path.read_bytes()).hexdigest() == first_sha


async def test_store_unknown_revision_is_404(db_session, tmp_path):
    content = make_content(hashlib.sha256(VIDEO_BYTES).hexdigest())
    with pytest.raises(ApiError) as excinfo:
        await store(
            db_session,
            uuid.uuid4(),
            content,
            make_bundle(tmp_path),
            media_dir=tmp_path / "media",
        )
    assert excinfo.value.status_code == 404
