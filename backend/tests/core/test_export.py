"""Tests for GET /api/revisions/{id}/export (docs/contracts/app.md).

A real small MP4 is generated with ffmpeg, stored content-addressed, and
attached to a ready revision. The test proves the zip opens, the MP4 and the
caption files are byte-identical to the stored ones, the SRT parses, the file
names are readable and safe, a revision that is not ready is refused in plain
words, and the response is streamed (no precomputed Content-Length).
"""

import io
import re
import subprocess
import uuid
import zipfile
from pathlib import Path

from studio.core.media import store_bytes
from studio.core.models import Artifact, Candidate, Claim, Project, Revision, Source

SRT_TEXT = """1
00:00:00,000 --> 00:00:02,000
Real allocators reserve blocks.

2
00:00:02,000 --> 00:00:04,000
of sixteen tokens each.
"""

VTT_TEXT = """WEBVTT

00:00:00.000 --> 00:00:02.000
Real allocators reserve blocks.

00:00:02.000 --> 00:00:04.000
of sixteen tokens each.
"""

SRT_CUE_RE = re.compile(
    r"(\d+)\r?\n(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})\r?\n([^\r\n]+)"
)


def _make_mp4(dest: Path) -> bytes:
    """A real, small MP4 (1 s of test pattern at 64x64)."""
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x64:rate=10",
            "-t",
            "1",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            str(dest),
        ],
        check=True,
        capture_output=True,
    )
    return dest.read_bytes()


async def _seed_ready_revision(
    session, *, state: str = "ready", title: str = "Growing shelf"
) -> tuple[Revision, Source, Claim]:
    project = Project(slug=f"export-{uuid.uuid4().hex[:8]}", title="Export test")
    session.add(project)
    await session.flush()
    candidate = Candidate(project_id=project.id, title="Export test")
    session.add(candidate)
    await session.flush()
    rev = Revision(
        candidate_id=candidate.id,
        project_id=project.id,
        number=1,
        state=state,
        duration_ms=4000,
        title=title,
        mental_object={"summary": "A shelf with one row per token."},
        script_text="Real allocators reserve blocks of sixteen tokens.",
    )
    session.add(rev)
    await session.flush()

    source = Source(
        project_id=project.id, title="PagedAttention paper", url="https://example.org/paged"
    )
    session.add(source)
    await session.flush()
    claim = Claim(
        project_id=project.id,
        source_id=source.id,
        text="Blocks are 16 tokens.",
        status="sourced",
    )
    session.add(claim)
    await session.flush()
    rev.claim_ids = [str(claim.id)]
    return rev, source, claim


async def _seed_project_with_revisions(session, revisions: list[tuple[int, str]]) -> list[Revision]:
    """One project with several ready revisions carrying the given titles."""
    project = Project(slug=f"export-{uuid.uuid4().hex[:8]}", title="Export test")
    session.add(project)
    await session.flush()
    candidate = Candidate(project_id=project.id, title="Export test")
    session.add(candidate)
    await session.flush()
    revs: list[Revision] = []
    for number, title in revisions:
        rev = Revision(
            candidate_id=candidate.id,
            project_id=project.id,
            number=number,
            state="ready",
            duration_ms=4000,
            title=title,
            mental_object={"summary": "A shelf with one row per token."},
            script_text="Real allocators reserve blocks of sixteen tokens.",
        )
        session.add(rev)
        await session.flush()
        revs.append(rev)
    return revs


async def _attach_files(session, media_dir: Path, rev: Revision) -> tuple[bytes, bytes, bytes]:
    mp4_bytes = _make_mp4(media_dir.parent / "clip.mp4")
    video_blob = store_bytes(media_dir, mp4_bytes)
    srt_blob = store_bytes(media_dir, SRT_TEXT.encode())
    vtt_blob = store_bytes(media_dir, VTT_TEXT.encode())
    video = Artifact(
        id=uuid.uuid4(),
        project_id=rev.project_id,
        revision_id=rev.id,
        kind="video",
        title="video",
        mime_type="video/mp4",
        path=video_blob.rel_path,
        size_bytes=video_blob.size_bytes,
        sha256=video_blob.sha256,
    )
    srt = Artifact(
        id=uuid.uuid4(),
        project_id=rev.project_id,
        revision_id=rev.id,
        kind="caption",
        title="srt",
        mime_type="application/x-subrip",
        path=srt_blob.rel_path,
        size_bytes=srt_blob.size_bytes,
        sha256=srt_blob.sha256,
    )
    vtt = Artifact(
        id=uuid.uuid4(),
        project_id=rev.project_id,
        revision_id=rev.id,
        kind="caption",
        title="vtt",
        mime_type="text/vtt",
        path=vtt_blob.rel_path,
        size_bytes=vtt_blob.size_bytes,
        sha256=vtt_blob.sha256,
    )
    session.add_all([video, srt, vtt])
    await session.flush()  # artifacts must exist before the revision FKs point at them
    rev.video_artifact_id = video.id
    rev.srt_artifact_id = srt.id
    rev.vtt_artifact_id = vtt.id
    await session.flush()
    return mp4_bytes, SRT_TEXT.encode(), VTT_TEXT.encode()


async def test_export_zip_is_byte_exact_and_safe(core_client, core_settings, db_session):
    rev, source, claim = await _seed_ready_revision(db_session)
    await db_session.commit()
    mp4_bytes, srt_bytes, vtt_bytes = await _attach_files(db_session, core_settings.media_dir, rev)
    await db_session.commit()

    response = await core_client.get(f"/api/revisions/{rev.id}/export")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    # Streamed: the size is not known up front, so no Content-Length is sent.
    assert "content-length" not in response.headers
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment; filename=")

    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.testzip() is None  # every CRC checks out
    names = archive.namelist()
    assert len(names) == 4
    base = "Growing-shelf"
    assert sorted(names) == sorted(
        [f"{base}-video.mp4", f"{base}-captions.srt", f"{base}-captions.vtt", f"{base}-details.txt"]
    )
    for name in names:
        # Readable and safe: no directories, no traversal, no odd characters.
        assert "/" not in name and "\\" not in name
        assert ".." not in name and not name.startswith(".")
        assert re.fullmatch(r"[A-Za-z0-9._-]+", name)

    assert archive.read(f"{base}-video.mp4") == mp4_bytes
    assert archive.read(f"{base}-captions.srt") == srt_bytes
    assert archive.read(f"{base}-captions.vtt") == vtt_bytes

    # The SRT parses: two well-formed cues with the expected text.
    cues = SRT_CUE_RE.findall(archive.read(f"{base}-captions.srt").decode())
    assert [cue[0] for cue in cues] == ["1", "2"]
    assert cues[0][1:] == ("00:00:00,000", "00:00:02,000", "Real allocators reserve blocks.")
    assert cues[1][1:] == ("00:00:02,000", "00:00:04,000", "of sixteen tokens each.")

    details = archive.read(f"{base}-details.txt").decode()
    assert "Growing shelf" in details
    assert "Real allocators reserve blocks of sixteen tokens." in details  # description
    assert "A shelf with one row per token." in details  # mental object, guard-passing
    assert "PagedAttention paper" in details and "https://example.org/paged" in details  # sources

    # The media endpoint still serves the exact same stored video.
    media = await core_client.get(f"/api/media/{rev.video_artifact_id}")
    assert media.status_code == 200
    assert media.content == mp4_bytes


async def test_export_unsafe_title_is_sanitized(core_client, core_settings, db_session):
    rev, _, _ = await _seed_ready_revision(db_session, title="Why? KV cache *now* ../etc")
    await db_session.commit()
    await _attach_files(db_session, core_settings.media_dir, rev)
    await db_session.commit()

    response = await core_client.get(f"/api/revisions/{rev.id}/export")
    assert response.status_code == 200, response.text
    names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
    for name in names:
        assert re.fullmatch(r"[A-Za-z0-9._-]+", name), name
        assert ".." not in name and "/" not in name
    assert any(name.endswith("-video.mp4") for name in names)


async def test_export_duplicate_titles_get_version_names(core_client, core_settings, db_session):
    # Re-renders of one script can share a title; each export must still have
    # its own file names, versioned by the revision number.
    title = "Lookup tables in DeepSeek and Qwen models"
    revs = await _seed_project_with_revisions(db_session, [(1, title), (2, title)])
    await db_session.commit()
    for rev in revs:
        await _attach_files(db_session, core_settings.media_dir, rev)
    await db_session.commit()

    bases: list[str] = []
    for rev in revs:
        response = await core_client.get(f"/api/revisions/{rev.id}/export")
        assert response.status_code == 200, response.text
        names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
        assert len(names) == 4
        base = f"Lookup-tables-in-DeepSeek-and-Qwen-models-v{rev.number}"
        expected = [
            f"{base}-video.mp4",
            f"{base}-captions.srt",
            f"{base}-captions.vtt",
            f"{base}-details.txt",
        ]
        assert sorted(names) == sorted(expected)
        for name in names:
            assert re.fullmatch(r"[A-Za-z0-9._-]+", name), name
            assert ".." not in name and "/" not in name
        assert response.headers["content-disposition"] == f'attachment; filename="{base}.zip"'
        bases.append(base)
    assert bases[0] != bases[1]


async def test_export_same_title_in_different_projects_is_not_versioned(
    core_client, core_settings, db_session
):
    # The version suffix only disambiguates within a project; a lone revision
    # keeps the plain title even when another project repeats it.
    title = "Why the Biggest Tables Live Off-Chip"
    revs_a = await _seed_project_with_revisions(db_session, [(1, title)])
    revs_b = await _seed_project_with_revisions(db_session, [(1, title)])
    await db_session.commit()
    for rev in [*revs_a, *revs_b]:
        await _attach_files(db_session, core_settings.media_dir, rev)
    await db_session.commit()

    base = "Why-the-Biggest-Tables-Live-Off-Chip"
    for rev in [*revs_a, *revs_b]:
        response = await core_client.get(f"/api/revisions/{rev.id}/export")
        assert response.status_code == 200, response.text
        names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
        expected = [
            f"{base}-video.mp4",
            f"{base}-captions.srt",
            f"{base}-captions.vtt",
            f"{base}-details.txt",
        ]
        assert sorted(names) == sorted(expected)
        assert response.headers["content-disposition"] == f'attachment; filename="{base}.zip"'


async def test_export_refuses_not_ready_revision(core_client, core_settings, db_session):
    rev, _, _ = await _seed_ready_revision(db_session, state="rendering")
    await db_session.commit()

    response = await core_client.get(f"/api/revisions/{rev.id}/export")
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "invalid_state"
    assert "not ready" in error["message"]
    assert error["state"] == "rendering"


async def test_export_refuses_missing_files(core_client, core_settings, db_session):
    rev, _, _ = await _seed_ready_revision(db_session)
    await db_session.commit()  # ready but no artifacts attached
    response = await core_client.get(f"/api/revisions/{rev.id}/export")
    assert response.status_code == 409
    assert "missing" in response.json()["error"]["message"]


async def test_export_unknown_revision(core_client):
    response = await core_client.get(f"/api/revisions/{uuid.uuid4()}/export")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
