"""Sample data seeder matching design/handoff/screens; test and design use only."""

import argparse
import asyncio
import hashlib
import shutil
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from studio.config import Settings
from studio.core.media import store_bytes
from studio.core.models import (
    Artifact,
    Candidate,
    Card,
    Claim,
    GuidanceProposal,
    GuidanceVersion,
    Message,
    Project,
    PublishOperation,
    Remark,
    Revision,
    Run,
    Setting,
    Source,
    Task,
    Transcript,
)
from studio.db import make_engine, make_session_factory
from studio.models import Capture


def _ts(minutes_ago: int = 0) -> datetime:
    return datetime.now(UTC) - timedelta(minutes=minutes_ago)


# --- Sample media (real files, generated once per media dir with ffmpeg) ---
#
# The seed video is a real 1080x1920 clip with an audio track, and the seed
# poster a dark-plum image carrying the candidate title. Both are generated
# with ffmpeg into media_dir/.seed-cache and reused; without ffmpeg the
# seeder says so and stops rather than storing fake text bytes as media.

_SEED_CACHE_DIR = ".seed-cache"
_SEED_POSTER_COLOR = "0x3B1F3A"  # dark plum
_SEED_POSTER_TEXT_COLOR = "0xF2E9F0"
_SEED_FONTS = (
    "/usr/share/fonts/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
)


def _ffmpeg_bin() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise RuntimeError(
            "ffmpeg is required to generate the sample video and poster "
            "(1080x1920 clip with sound + dark-plum title poster). "
            "Install ffmpeg, then seed again."
        )
    return ffmpeg


def _run_ffmpeg(ffmpeg: str, args: list[str], dest: Path) -> Path:
    # Keep the final extension on the temp file so ffmpeg picks the muxer.
    tmp = dest.with_name(f"{dest.stem}.tmp{dest.suffix}")
    subprocess.run([ffmpeg, "-y", "-v", "error", *args, str(tmp)], check=True)
    tmp.replace(dest)
    return dest


def _sample_clip(cache_dir: Path) -> Path:
    # 14 s so the seeded script cue at 12 s is inside the file (the deep
    # link ?t=12000 from a Library script hit must land on real picture).
    dest = cache_dir / "sample-14s-1080x1920.mp4"
    if dest.is_file():
        return dest
    return _run_ffmpeg(
        _ffmpeg_bin(),
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=1080x1920:rate=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "14",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "30",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
        ],
        dest,
    )


def _sample_poster(cache_dir: Path, title: str) -> Path:
    digest = hashlib.sha256(title.encode()).hexdigest()[:12]
    dest = cache_dir / f"sample-poster-{digest}.png"
    if dest.is_file():
        return dest
    font = next((path for path in _SEED_FONTS if Path(path).is_file()), None)
    # drawtext escaping: backslash and colon are special in filter graphs.
    escaped = title.replace("\\", "\\\\").replace(":", "\\:")
    # No font on this machine: still a real dark-plum poster, just plain.
    vf = (
        f"format=rgb24,drawtext=fontfile={font}:text='{escaped}'"
        f":fontcolor={_SEED_POSTER_TEXT_COLOR}:fontsize=64:x=(w-text_w)/2:y=(h-text_h)/2"
        if font is not None
        else "format=rgb24"
    )
    return _run_ffmpeg(
        _ffmpeg_bin(),
        [
            "-f",
            "lavfi",
            "-i",
            f"color=c={_SEED_POSTER_COLOR}:s=1080x1920",
            "-vf",
            vf,
            "-frames:v",
            "1",
        ],
        dest,
    )


def _store_seed_media(media_dir: Path, title: str) -> tuple[Path, Path]:
    """Generate (once) and return (clip, poster) paths under media_dir."""
    cache_dir = media_dir / _SEED_CACHE_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)
    return _sample_clip(cache_dir), _sample_poster(cache_dir, title)


async def seed_sample_data(session: AsyncSession, media_dir: Path | None = None) -> dict:
    """Populate mock projects, all card kinds, and all revision states."""
    guidance_v7 = GuidanceVersion(
        version=7,
        teaching_guide="Pacing: calm but not sluggish.\nExplain one mechanism before numbers.",
        visual_guide="Isometric ink on integer grid; place labels directly on slabs.",
        pronunciation_glossary={"GQA": "G Q A", "KV": "K V"},
        accepted_at=_ts(60 * 24 * 6),
    )
    session.add(guidance_v7)
    await session.flush()

    cap = Capture(
        client_id=uuid.uuid4(),
        kind="note",
        state="finalized",
        mime_type="audio/webm;codecs=opus",
        started_at=_ts(90),
        last_activity_at=_ts(78),
        finalized_at=_ts(77),
    )
    session.add(cap)
    await session.flush()

    p_kv = Project(
        slug="sample-kv-cache-growth",
        title="Sample: KV cache growth",
        goal="Why transformer KV cache only grows during decode and how vLLM pages it.",
        state="ready",
        status_line="3 candidates ready · 1 rendering",
        needs_you=False,
        playlist="LLM inference",
        is_sample=True,
        updated_at=_ts(12),
    )
    p_spec = Project(
        slug="sample-speculative-decoding",
        title="Sample: Speculative decoding",
        goal="Draft-then-verify intuition with token acceptance tree.",
        state="researching",
        status_line="Researching · 3 tasks",
        needs_you=False,
        is_sample=True,
        updated_at=_ts(20),
    )
    p_quant = Project(
        slug="sample-quantization",
        title="Sample: Quantization",
        goal="INT4 weight-only vs W8A8 memory and compute tradeoffs.",
        state="researching",
        status_line="A question for you",
        needs_you=True,
        is_sample=True,
        updated_at=_ts(30),
    )
    p_gqa = Project(
        slug="sample-what-gqa-actually-shares",
        title="Sample: What GQA actually shares",
        goal="Grouped-query attention head sharing across K and V.",
        state="ready",
        status_line="Published Nov 21 · LLM inference",
        needs_you=False,
        playlist="LLM inference",
        is_sample=True,
        updated_at=_ts(120),
    )
    p_paged = Project(
        slug="sample-paged-attention-drawn",
        title="Sample: Paged attention, drawn",
        goal="Virtual memory block tables for KV cache allocation.",
        state="idle",
        status_line="Research only · never published",
        needs_you=False,
        is_sample=True,
        updated_at=_ts(240),
    )
    session.add_all([p_kv, p_spec, p_quant, p_gqa, p_paged])
    await session.flush()

    src_vllm = Source(
        project_id=p_kv.id,
        title="Sample: vLLM docs · Paged attention",
        url="https://docs.vllm.ai/en/latest/design/paged_attention.html",
        content_text="vLLM allocates the KV cache in paged blocks of 16 tokens by default.",
        retrieved_at=_ts(180),
    )
    session.add(src_vllm)
    await session.flush()

    claim_sourced = Claim(
        project_id=p_kv.id,
        source_id=src_vllm.id,
        text="vLLM allocates the KV cache in blocks of 16 tokens by default.",
        status="sourced",
        quote="vLLM allocates the KV cache in paged blocks of 16 tokens by default.",
        quote_verified=True,
        locator="section 'Block size'",
    )
    claim_assumed = Claim(
        project_id=p_kv.id,
        text="Example model: 32 layers, 8 KV heads, FP16.",
        status="assumed",
    )
    session.add_all([claim_sourced, claim_assumed])
    await session.flush()

    video_art = poster_art = srt_art = vtt_art = None
    if media_dir is not None:
        clip_path, poster_path = _store_seed_media(media_dir, "Sample: Growing shelf")
        v_blob = store_bytes(media_dir, clip_path.read_bytes())
        p_blob = store_bytes(media_dir, poster_path.read_bytes())
        s_blob = store_bytes(media_dir, b"1\n00:00:00,000 --> 00:00:05,000\nSample cue\n")
        w_blob = store_bytes(media_dir, b"WEBVTT\n\n00:00.000 --> 00:05.000\nSample cue\n")
        video_art = Artifact(
            project_id=p_kv.id,
            kind="video",
            title="Sample: Growing shelf video",
            mime_type="video/mp4",
            path=v_blob.rel_path,
            size_bytes=v_blob.size_bytes,
            sha256=v_blob.sha256,
        )
        poster_art = Artifact(
            project_id=p_kv.id,
            kind="poster",
            title="Sample: Growing shelf poster",
            mime_type="image/png",
            path=p_blob.rel_path,
            size_bytes=p_blob.size_bytes,
            sha256=p_blob.sha256,
        )
        srt_art = Artifact(
            project_id=p_kv.id,
            kind="srt",
            title="Sample: Growing shelf SRT",
            mime_type="application/x-subrip",
            path=s_blob.rel_path,
            size_bytes=s_blob.size_bytes,
            sha256=s_blob.sha256,
        )
        vtt_art = Artifact(
            project_id=p_kv.id,
            kind="vtt",
            title="Sample: Growing shelf VTT",
            mime_type="text/vtt",
            path=w_blob.rel_path,
            size_bytes=w_blob.size_bytes,
            sha256=w_blob.sha256,
        )
        session.add_all([video_art, poster_art, srt_art, vtt_art])
        await session.flush()

    c_shelf = Candidate(
        project_id=p_kv.id, title="Sample: Growing shelf", idea="Rows stack per token", position=0
    )
    c_bytes = Candidate(
        project_id=p_kv.id, title="Sample: Bytes per token", idea="Formula breakdown", position=1
    )
    c_prefill = Candidate(
        project_id=p_kv.id,
        title="Sample: Prefill vs decode",
        idea="Parallel vs sequential",
        position=2,
    )
    c_mem = Candidate(
        project_id=p_kv.id, title="Sample: Where memory goes", idea="Weights vs KV", position=3
    )
    c_spec = Candidate(
        project_id=p_spec.id, title="Sample: Draft-verify loop", idea="Token tree", position=0
    )
    c_gqa = Candidate(
        project_id=p_gqa.id, title="Sample: Shared K/V heads", idea="Head grouping", position=0
    )
    session.add_all([c_shelf, c_bytes, c_prefill, c_mem, c_spec, c_gqa])
    await session.flush()

    r_sha = video_art.sha256 if video_art else hashlib.sha256(b"sample-rev").hexdigest()
    rev1 = Revision(
        candidate_id=c_shelf.id,
        project_id=p_kv.id,
        number=1,
        state="ready",
        progress=1.0,
        duration_ms=50000,
        ready_at=_ts(300),
        change_summary="Director's first exploration.",
        title="Sample: Growing shelf",
        render_sha256=r_sha,
        guidance_version_id=guidance_v7.id,
    )
    session.add(rev1)
    await session.flush()

    rev2 = Revision(
        candidate_id=c_shelf.id,
        project_id=p_kv.id,
        number=2,
        parent_ids=[str(rev1.id)],
        state="ready",
        progress=1.0,
        duration_ms=52000,
        ready_at=_ts(200),
        approved_at=_ts(190),
        change_summary="Labels moved onto the slabs.",
        cause_quote="Labels float too far away.",
        title="Sample: Growing shelf",
        render_sha256=r_sha,
        guidance_version_id=guidance_v7.id,
    )
    session.add(rev2)
    await session.flush()

    rev3 = Revision(
        candidate_id=c_shelf.id,
        project_id=p_kv.id,
        number=3,
        parent_ids=[str(rev2.id)],
        branch=True,
        state="ready",
        progress=1.0,
        duration_ms=52000,
        ready_at=_ts(100),
        change_summary="Visuals from Growing shelf, script from Bytes per token.",
        cause_quote="Combine these two.",
        title="Sample: Growing shelf",
        render_sha256=r_sha,
        guidance_version_id=guidance_v7.id,
    )
    rev4 = Revision(
        candidate_id=c_shelf.id,
        project_id=p_kv.id,
        number=4,
        parent_ids=[str(rev2.id)],
        state="ready",
        progress=1.0,
        duration_ms=52000,
        ready_at=_ts(12),
        change_summary="Slowed scene 2 by 4 s; numbers switched to FP16 example.",
        cause_quote="Too fast when the rows stack.",
        title="Sample: Growing shelf",
        mental_object={
            "summary": (
                "A shelf with one row per token, in every layer. It only grows during a request."
            ),
            "mechanism": (
                "Each decode step appends K and V vectors rather than recomputing past tokens."
            ),
            "picture": "Six columns of slabs, one per token.",
            "maps_to": ["KV cache tensor per layer"],
            "breaks_at": ["Real allocators reserve 16-token paged blocks."],
            "viewer_can_predict": ["Longer contexts grow memory linearly."],
        },
        video_artifact_id=video_art.id if video_art else None,
        poster_artifact_id=poster_art.id if poster_art else None,
        srt_artifact_id=srt_art.id if srt_art else None,
        vtt_artifact_id=vtt_art.id if vtt_art else None,
        script=[
            {
                "id": "line-1",
                "written": "Real allocators reserve blocks.",
                "spoken": "Real allocators reserve blocks.",
                "start_ms": 12000,
                "end_ms": 25000,
                "scene_id": "scene-2",
                "claim_ids": [str(claim_sourced.id)],
            }
        ],
        scenes=[
            {
                "id": "scene-2",
                "title": "Rows stack up",
                "start_ms": 12000,
                "end_ms": 25000,
                "showing": "Six columns of slabs, one per token.",
                "simplifies": "16-token blocks",
            }
        ],
        cues=[{"start_ms": 12000, "end_ms": 25000, "text": "Real allocators reserve blocks."}],
        claim_ids=[str(claim_sourced.id), str(claim_assumed.id)],
        voice={"model": "kokoro-82m", "voice": "af_heart"},
        checks=[{"code": "format", "label": "1080x1920", "status": "pass", "detail": "OK"}],
        render_sha256=r_sha,
        guidance_version_id=guidance_v7.id,
        script_text="Real allocators reserve blocks of 16 tokens in scene 3.",
    )
    session.add_all([rev3, rev4])
    await session.flush()

    c_shelf.latest_ready_revision_id = rev4.id
    p_kv.suggested_revision_id = rev4.id
    p_kv.suggestion = "Start with Sample: Growing shelf, the one I'd watch first."
    return {
        "p_kv": p_kv,
        "p_spec": p_spec,
        "p_quant": p_quant,
        "p_gqa": p_gqa,
        "p_paged": p_paged,
        "c_shelf": c_shelf,
        "c_bytes": c_bytes,
        "c_prefill": c_prefill,
        "c_mem": c_mem,
        "c_spec": c_spec,
        "c_gqa": c_gqa,
        "rev4": rev4,
        "cap": cap,
        "guidance_v7": guidance_v7,
        "src_vllm": src_vllm,
    }


async def _seed_remaining(session: AsyncSession, ctx: dict) -> dict:
    p_kv, p_spec, p_quant, p_gqa, p_paged = (
        ctx["p_kv"],
        ctx["p_spec"],
        ctx["p_quant"],
        ctx["p_gqa"],
        ctx["p_paged"],
    )
    c_bytes, c_prefill, c_mem, c_spec, c_gqa = (
        ctx["c_bytes"],
        ctx["c_prefill"],
        ctx["c_mem"],
        ctx["c_spec"],
        ctx["c_gqa"],
    )
    rev4, cap, guidance_v7, src_vllm = (
        ctx["rev4"],
        ctx["cap"],
        ctx["guidance_v7"],
        ctx["src_vllm"],
    )
    r_sha = rev4.render_sha256

    r_bytes = Revision(
        candidate_id=c_bytes.id,
        project_id=p_kv.id,
        number=1,
        state="ready",
        progress=1.0,
        duration_ms=41000,
        ready_at=_ts(15),
        change_summary="Initial render.",
        title="Sample: Bytes per token",
        render_sha256=r_sha,
        guidance_version_id=guidance_v7.id,
    )
    r_prefill = Revision(
        candidate_id=c_prefill.id,
        project_id=p_kv.id,
        number=1,
        state="ready",
        progress=1.0,
        duration_ms=68000,
        ready_at=_ts(18),
        change_summary="Initial render.",
        title="Sample: Prefill vs decode",
        render_sha256=r_sha,
        guidance_version_id=guidance_v7.id,
    )
    r_gqa = Revision(
        candidate_id=c_gqa.id,
        project_id=p_gqa.id,
        number=1,
        state="ready",
        progress=1.0,
        duration_ms=45000,
        ready_at=_ts(1000),
        approved_at=_ts(990),
        change_summary="Published cut.",
        title="Sample: Shared K/V heads",
        render_sha256=r_sha,
        guidance_version_id=guidance_v7.id,
    )
    # Remaining 7 non-ready revision states across c_mem and c_spec
    r_mem = Revision(
        candidate_id=c_mem.id,
        project_id=p_kv.id,
        number=1,
        state="rendering",
        progress=0.68,
        detail="captions next",
        title="Sample: Where memory goes",
    )
    spec_states = [
        ("queued", 0.0, "Queued"),
        ("scripting", 0.15, "Drafting script"),
        ("voicing", 0.35, "Synthesizing voice"),
        ("animating", 0.55, "Building Three.js scene"),
        ("checking", 0.90, "Running frame and caption checks"),
        ("failed", 0.42, "Render timed out"),
    ]
    spec_revs = [
        Revision(
            candidate_id=c_spec.id,
            project_id=p_spec.id,
            number=idx + 1,
            state=st,
            progress=prog,
            detail=det,
            error=("sandbox render timed out" if st == "failed" else None),
            title="Sample: Draft-verify loop",
        )
        for idx, (st, prog, det) in enumerate(spec_states)
    ]
    session.add_all([r_bytes, r_prefill, r_gqa, r_mem, *spec_revs])
    await session.flush()

    c_bytes.latest_ready_revision_id = r_bytes.id
    c_prefill.latest_ready_revision_id = r_prefill.id
    c_gqa.latest_ready_revision_id = r_gqa.id

    session.add_all(
        [
            Remark(
                revision_id=rev4.id,
                capture_id=cap.id,
                at_ms=8300,
                text="Too fast when the rows stack.",
                short="Too fast",
                panel="now",
            ),
            Remark(
                revision_id=rev4.id,
                capture_id=cap.id,
                at_ms=32700,
                text="Check the 16-token block size.",
                short="Wrong block size?",
                panel="claims",
            ),
            PublishOperation(
                revision_id=r_gqa.id,
                project_id=p_gqa.id,
                state="published",
                youtube_video_id="sample-yt-gqa",
                youtube_url="https://youtube.com/watch?v=sample",
                playlist_ids=["LLM inference"],
            ),
            Artifact(
                project_id=p_paged.id,
                kind="research_note",
                title="Sample: Paged attention notes",
                content={
                    "markdown": "vLLM allocates the cache in paged blocks of 16 tokens by default."
                },
                search_text="vLLM allocates the cache in paged blocks of 16 tokens by default.",
            ),
            Transcript(
                capture_id=cap.id,
                project_id=p_kv.id,
                variant="cleaned",
                state="done",
                text="Check how vLLM pages it, I think the blocks are sixteen tokens.",
            ),
        ]
    )

    run_kv = Run(project_id=p_kv.id, kind="produce", state="running")
    run_spec = Run(project_id=p_spec.id, kind="explore", state="running")
    session.add_all([run_kv, run_spec])
    await session.flush()

    t_render = Task(
        run_id=run_kv.id,
        project_id=p_kv.id,
        title="Sample: Render Where memory goes",
        goal="Render candidate 4",
        capabilities=["scene.write", "render.preview"],
        state="running",
        progress=0.68,
        detail="captions next",
        started_at=_ts(5),
    )
    t_sweep = Task(
        run_id=run_spec.id,
        project_id=p_spec.id,
        title="Sample: Source sweep",
        goal="Read speculative decoding papers",
        capabilities=["web.search", "web.fetch"],
        state="running",
        progress=0.55,
        detail="read 6 of 11 sources",
        started_at=_ts(6),
    )
    t_hunt = Task(
        run_id=run_spec.id,
        project_id=p_spec.id,
        title="Sample: Counterexample hunt",
        goal="Find edge cases where draft hurts throughput",
        capabilities=["web.search"],
        state="failed",
        progress=0.4,
        detail="stopped: model endpoint timed out",
        error="timeout",
        started_at=_ts(8),
        finished_at=_ts(4),
    )
    t_sketch = Task(
        run_id=run_spec.id,
        project_id=p_spec.id,
        title="Sample: Scene sketch",
        goal="Draft visual layout",
        capabilities=["scene.write"],
        state="queued",
        detail="queued · GPU busy",
    )
    session.add_all([t_render, t_sweep, t_hunt, t_sketch])
    await session.flush()

    msg_owner = Message(
        role="owner",
        project_id=p_kv.id,
        capture_id=cap.id,
        spoken_ms=761000,
        text="Why the cache never shrinks at the end of a turn. Also check how vLLM pages it.",
        transcription_state="done",
        transcription_progress=1.0,
        created_at=_ts(40),
    )
    msg_dir = Message(
        role="director",
        project_id=p_kv.id,
        text="Filed into KV cache growth and started Speculative decoding research.",
        created_at=_ts(39),
    )
    session.add_all([msg_owner, msg_dir])
    await session.flush()

    # All 7 card kinds
    cards = [
        Card(
            message_id=msg_dir.id,
            project_id=p_quant.id,
            kind="question",
            state="open",
            payload={
                "project": "Sample: Quantization",
                "prompt": "For the example, INT4 weight-only or W8A8? They teach different things.",
                "assumption_so_far": "I started research with INT4 weight-only.",
                "blocking": False,
                "choices": [
                    {"id": "int4", "label": "INT4 weight-only"},
                    {"id": "w8a8", "label": "W8A8"},
                    {"id": "both", "label": "Make both"},
                ],
            },
        ),
        Card(
            message_id=msg_dir.id,
            project_id=p_kv.id,
            kind="candidate_gallery",
            state="open",
            payload={
                "project": "Sample: KV cache growth",
                "candidates": [
                    {
                        "revision_id": str(rev4.id),
                        "title": "Sample: Growing shelf",
                        "duration_ms": 52000,
                        "state": "ready",
                    },
                    {
                        "revision_id": str(r_bytes.id),
                        "title": "Sample: Bytes per token",
                        "duration_ms": 41000,
                        "state": "ready",
                    },
                ],
            },
        ),
        Card(
            message_id=msg_dir.id,
            project_id=p_kv.id,
            kind="evidence",
            state="open",
            payload={
                "claim": "vLLM allocates the KV cache in blocks of 16 tokens by default.",
                "status": "sourced",
                "source": {"title": "vLLM docs · Paged attention", "url": src_vllm.url},
                "used_in": ["Sample: Growing shelf rev 4, scene 2"],
            },
        ),
        Card(
            message_id=msg_dir.id,
            project_id=p_kv.id,
            kind="change_to_approve",
            state="open",
            payload={
                "target": "channel",
                "summary": "Append a sources line to the description.",
                "change_id": "sample-chg-1",
                "items": [
                    {
                        "video": "Sample: What GQA actually shares",
                        "field": "description",
                        "before": "...",
                        "after": "+ Notes",
                    }
                ],
                "kept_fields": ["title", "tags", "category"],
            },
        ),
        Card(
            message_id=msg_dir.id,
            project_id=p_spec.id,
            kind="work_row",
            state="open",
            payload={
                "task_id": str(t_sweep.id),
                "goal": "Source sweep",
                "project": "Sample: Speculative decoding",
                "state": "running",
                "progress": 0.55,
                "detail": "read 6 of 11 sources",
            },
        ),
        Card(
            message_id=msg_dir.id,
            project_id=p_kv.id,
            kind="idea",
            state="open",
            payload={
                "title": "Sample: Why a long prompt delays the first token",
                "summary": "Prefill is one big parallel pass, decode is many small ones.",
                "source": "Dec 12 note",
            },
        ),
        Card(
            message_id=msg_dir.id,
            project_id=p_kv.id,
            # A plain-text announcement is a valid fallback card (contract:
            # "fallback | plain text | none"). It must NOT be marked invalid:
            # state "invalid" is what the server writes for a card that failed
            # validation, and the UI then shows "this card couldn't be
            # displayed" for a perfectly good message (usage review
            # 2026-12). The real director only writes question cards.
            kind="fallback",
            state="open",
            payload={"text": "Director: Comparison of the two scene orders is ready."},
        ),
    ]
    session.add_all(cards)
    session.add(
        Setting(
            section="channel",
            data={
                "channel_id": "UC_SAMPLE",
                "channel_title": "Sample Channel",
                "default_visibility": "private",
            },
        )
    )
    session.add_all(
        [
            GuidanceProposal(
                project_id=p_kv.id,
                base_version_id=guidance_v7.id,
                kind="teaching_guide",
                title="Sample: New ideas get more time on screen",
                reason="You said 'too fast' 4 times in 3 projects.",
                diff_text="+ Give a new concept at least 6 s on screen before narration moves on.",
                proposed_content={
                    "text": "Give a new concept at least 6 s on screen before narration moves on."
                },
                evidence=[{"revision_id": str(rev4.id), "at_ms": 8300}],
            ),
            GuidanceProposal(
                project_id=p_kv.id,
                base_version_id=guidance_v7.id,
                kind="pronunciation_glossary",
                title="Sample: Say vLLM letter by letter",
                reason="You corrected it twice while reviewing.",
                diff_text="+ vLLM -> 'v L L M'",
                proposed_content={"term": "vLLM", "pronunciation": "v L L M"},
                evidence=[{"revision_id": str(rev4.id), "at_ms": 31000}],
            ),
        ]
    )
    await session.flush()
    return {"cards": cards, "tasks": [t_render, t_sweep, t_hunt, t_sketch], **ctx}


async def seed_all(session: AsyncSession, media_dir: Path | None = None) -> dict:
    ctx = await seed_sample_data(session, media_dir=media_dir)
    return await _seed_remaining(session, ctx)


async def _cli_run(database_url: str, media_dir: Path, reset: bool) -> None:
    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    try:
        async with factory() as session:
            if reset:
                await session.execute(
                    text(
                        "TRUNCATE publish_operation, approval, event, remark, revision, "
                        "candidate, claim, source, job_outbox, transcript, artifact, card, "
                        "message, task, run, guidance_proposal, guidance_version, setting, "
                        "project, capture_event, capture_chunk, transcription_job, capture CASCADE"
                    )
                )
            await seed_all(session, media_dir=media_dir)
            await session.commit()
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed sample projects for tests/design only")
    parser.add_argument("--reset", action="store_true", help="Truncate tables before seeding")
    args = parser.parse_args(argv)
    settings = Settings()
    try:
        asyncio.run(_cli_run(settings.database_url, settings.media_dir, args.reset))
    except RuntimeError as error:
        # e.g. ffmpeg missing: say so and stop, without a traceback.
        print(f"seed: {error}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
