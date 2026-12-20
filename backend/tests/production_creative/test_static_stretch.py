"""The deterministic static-stretch check: a picture that never changes while
the narration moves on is flagged, naming the sentences it covers; normal slow
motion is not. Clips and frames are generated with ffmpeg (the project has no
image library) and read through the same decoder path the check uses on the
final MP4 (fps=2 samples outside the caption band) and on the preview's
sentence frames.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from studio.production.creative.schemas import ScreenScript, ScriptLine, ScriptSceneSpec
from studio.production.creative.static_stretch import (
    PREVIEW_STATIC_MIN_MS,
    STATIC_STRETCH_MIN_MS,
    _narration_overlaps,
    _static_sample_runs,
    preview_static_facts,
    static_stretch_runs,
)

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")

BACKGROUND = "0x120a1f"
BOX = "0xc9b6ff"


def _run(args: list[str]) -> None:
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")[:300]


def make_static_clip(path: Path, seconds: int = 12) -> Path:
    """A clip whose picture never changes: a frozen scene, one static box."""
    _run(
        [
            "-f",
            "lavfi",
            "-i",
            f"color=c={BACKGROUND}:s=1080x1920:d={seconds}:r=30",
            "-vf",
            f"drawbox=x=100:y=200:w=600:h=400:color={BOX}:t=fill",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "veryfast",
            str(path),
        ]
    )
    return path


def make_moving_clip(
    path: Path, speed: int, seconds: int = 12, stop_after_s: int | None = None
) -> Path:
    """A box crossing at ``speed`` px/s; ``stop_after_s`` freezes it afterwards.

    The motion is a real overlay move (drawbox cannot take a time expression
    here), so the sampled picture change is measured exactly like on a render.
    """
    x = f"100+min(t*{speed},{speed * (stop_after_s or 10000)})"
    _run(
        [
            "-f",
            "lavfi",
            "-i",
            f"color=c={BACKGROUND}:s=1080x1920:d={seconds}:r=30",
            "-f",
            "lavfi",
            "-i",
            f"color=c={BOX}:s=300x200:d={seconds}:r=30",
            "-filter_complex",
            f"[0][1]overlay=x='{x}':y=200",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "veryfast",
            str(path),
        ]
    )
    return path


def make_caption_only_clip(path: Path, seconds: int = 12) -> Path:
    """A frozen scene above, motion only inside the caption band (y >= 1400)."""
    _run(
        [
            "-f",
            "lavfi",
            "-i",
            f"color=c={BACKGROUND}:s=1080x1920:d={seconds}:r=30",
            "-f",
            "lavfi",
            "-i",
            f"color=c={BOX}:s=300x60:d={seconds}:r=30",
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x8fa8c9:s=600x400:d={seconds}:r=30",
            "-filter_complex",
            "[0][1]overlay=x='100+t*60':y=1400[bg];[bg][2]overlay=x=100:y=200",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "veryfast",
            str(path),
        ]
    )
    return path


def make_png(path: Path, color: str) -> Path:
    _run(
        [
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s=540x960:d=0.04",
            "-frames:v",
            "1",
            str(path),
        ]
    )
    return path


def two_line_timing(*, end_ms: int = 12000) -> dict:
    """Spoken lines over the clip: s1 in 0..5.5 s, s2 in 6 s..end_ms (omitted
    when the narration ends before 6 s)."""
    bounds: dict[str, dict[str, int]] = {"s1": {"start_ms": 0, "end_ms": min(5500, end_ms)}}
    cues: list[dict[str, object]] = [
        {
            "index": 1,
            "start_ms": 0,
            "end_ms": min(5500, end_ms),
            "text": "The first sentence is spoken.",
        }
    ]
    if end_ms > 6000:
        bounds["s2"] = {"start_ms": 6000, "end_ms": end_ms}
        cues.append(
            {
                "index": 2,
                "start_ms": 6000,
                "end_ms": end_ms,
                "text": "The second sentence is spoken.",
            }
        )
    return {"duration_ms": 12000, "line_bounds": bounds, "cues": cues}


def two_line_screen() -> ScreenScript:
    return ScreenScript(
        title="Static picture",
        scenes=[ScriptSceneSpec(id="a", title="A", showing="a box", simplifies="nothing")],
        lines=[
            ScriptLine(
                id="s1", scene_id="a", text="The first sentence is spoken.", claim_ids=["c1"]
            ),
            ScriptLine(
                id="s2", scene_id="a", text="The second sentence is spoken.", claim_ids=["c1"]
            ),
        ],
    )


def test_a_static_clip_is_flagged_and_names_the_sentences(tmp_path: Path):
    clip = make_static_clip(tmp_path / "static.mp4")
    runs = static_stretch_runs(clip, 12000, two_line_timing(), two_line_screen())
    assert len(runs) == 1
    run = runs[0]
    assert run["end_ms"] - run["start_ms"] > STATIC_STRETCH_MIN_MS
    assert [item["line_id"] for item in run["lines"]] == ["s1", "s2"]
    assert run["lines"][0]["text"] == "The first sentence is spoken."


def test_a_moving_clip_is_not_flagged(tmp_path: Path):
    clip = make_moving_clip(tmp_path / "moving.mp4", speed=60)
    assert static_stretch_runs(clip, 12000, two_line_timing(), two_line_screen()) == []


def test_normal_slow_motion_is_not_flagged(tmp_path: Path):
    # 4 px/s: a 300 px box needs 75 s to cross - measured mean pixel change
    # 0.118 per 0.5 s, above the 0.05 "no meaningful change" threshold.
    clip = make_moving_clip(tmp_path / "slow.mp4", speed=4)
    assert static_stretch_runs(clip, 12000, two_line_timing(), two_line_screen()) == []


def test_caption_band_changes_are_not_picture_motion(tmp_path: Path):
    # The scene never changes; only the caption band (y >= 1400) moves. The
    # renderer's composited fingerprint would call this motion; the check
    # samples outside the band and flags the frozen picture.
    clip = make_caption_only_clip(tmp_path / "caption-only.mp4")
    runs = static_stretch_runs(clip, 12000, two_line_timing(), two_line_screen())
    assert len(runs) == 1
    assert runs[0]["end_ms"] - runs[0]["start_ms"] > STATIC_STRETCH_MIN_MS


def test_a_stretch_after_the_narration_stops_is_not_flagged(tmp_path: Path):
    # The box moves for the first 4 s, then freezes for 8 s. With the narration
    # still speaking, the stretch is flagged; when the narration has ended by
    # 4 s, a still picture is not this rule's business.
    clip = make_moving_clip(tmp_path / "freeze-tail.mp4", speed=60, stop_after_s=4)
    assert len(static_stretch_runs(clip, 12000, two_line_timing(), two_line_screen())) == 1
    early_end = two_line_timing(end_ms=4000)
    assert static_stretch_runs(clip, 12000, early_end, two_line_screen()) == []


def test_static_stretch_runs_need_timing(tmp_path: Path):
    # Without timing there is nothing to name and no narration to continue.
    clip = make_static_clip(tmp_path / "static.mp4")
    assert static_stretch_runs(clip, 12000, {}) == []


def test_preview_static_frames_are_flagged(tmp_path: Path):
    frames = []
    for at_ms in (0, 4000, 8000, 12000):
        path = make_png(tmp_path / f"frame-{at_ms}.png", BACKGROUND)
        frames.append({"rel": path.name, "at_ms": at_ms, "full_path": str(path)})
    facts = preview_static_facts({"preview_frames": frames}, two_line_timing(), two_line_screen())
    assert len(facts) == 1
    assert "make the picture show" in facts[0]
    assert "0.000 s" in facts[0] and "12.000 s" in facts[0]
    assert "s1" in facts[0] and "The first sentence is spoken." in facts[0]


def test_preview_moving_frames_are_not_flagged(tmp_path: Path):
    colors = ("0x101010", "0x303030", "0x505050", "0x707070")
    frames = []
    for at_ms, color in zip((0, 4000, 8000, 12000), colors, strict=True):
        path = make_png(tmp_path / f"frame-{at_ms}.png", color)
        frames.append({"rel": path.name, "at_ms": at_ms, "full_path": str(path)})
    assert (
        preview_static_facts({"preview_frames": frames}, two_line_timing(), two_line_screen()) == []
    )


def test_preview_static_frames_without_narration_are_not_flagged(tmp_path: Path):
    path = make_png(tmp_path / "frame.png", BACKGROUND)
    frames = [
        {"rel": path.name, "at_ms": at_ms, "full_path": str(path)}
        for at_ms in (0, 4000, 8000, 12000)
    ]
    assert preview_static_facts({"preview_frames": frames}, {}, two_line_screen()) == []


#: The picture change between consecutive 0.5 s samples measured on the live
#: round-2 video "Why a Lookup Beats a Calculation" (v1r2.mp4, 2026-12-19):
#: samples 0..78 are frozen (0.0) and sample 79 jumps to 8.51 when the picture
#: finally moves. The revise path never sampled these diffs at all (it called
#: the final sanity without timing), so this 39.5 s empty picture passed.
LIVE_SAMPLED_DIFFS = [0.0] * 79 + [8.51, 0.4, 0.3, 0.5, 0.2, 0.6]

#: The live narration cues over the frozen stretch (v1r2.json), 27.1 s to 39.8 s.
LIVE_CUES = [
    {"start_ms": 27100, "end_ms": 29040, "text": "You need one address and one read."},
    {"start_ms": 34560, "end_ms": 36240, "text": "The table hands back a vector."},
    {"start_ms": 38140, "end_ms": 39760, "text": "into the token's representation."},
]


def test_the_live_empty_picture_is_a_flagged_static_stretch():
    # The live defect as a fixture: the sampled diffs of v1r2.mp4 show a frozen
    # picture from 0:00 to 0:39.5 while the narration speaks, and the run
    # detection names it. This is exactly what the revise final check missed.
    runs = _static_sample_runs(LIVE_SAMPLED_DIFFS)
    assert runs[0] == (0, 79)
    start_ms, end_ms = 0 * 500, 79 * 500
    assert end_ms - start_ms > STATIC_STRETCH_MIN_MS
    assert _narration_overlaps({"cues": LIVE_CUES}, start_ms, end_ms)


def test_preview_flags_a_stretch_over_three_seconds(tmp_path: Path):
    # An empty picture over 3 s while the narration speaks is caught before the
    # render: three near-identical sentence frames spanning 4 s are a stretch.
    frames = []
    for at_ms in (0, 2000, 4000):
        path = make_png(tmp_path / f"frame-{at_ms}.png", BACKGROUND)
        frames.append({"rel": path.name, "at_ms": at_ms, "full_path": str(path)})
    timing = {"duration_ms": 12000, "cues": [{"start_ms": 0, "end_ms": 12000, "text": "t"}]}
    facts = preview_static_facts({"preview_frames": frames}, timing, two_line_screen())
    assert len(facts) == 1


def test_preview_does_not_flag_a_stretch_under_three_seconds(tmp_path: Path):
    # Two identical frames 2 s apart span less than the 3 s preview floor.
    frames = []
    for at_ms, color in ((0, BACKGROUND), (2000, BACKGROUND), (4000, "0x707070")):
        path = make_png(tmp_path / f"frame-{at_ms}.png", color)
        frames.append({"rel": path.name, "at_ms": at_ms, "full_path": str(path)})
    timing = {"duration_ms": 12000, "cues": [{"start_ms": 0, "end_ms": 12000, "text": "t"}]}
    assert preview_static_facts({"preview_frames": frames}, timing, two_line_screen()) == []


def test_preview_floor_is_three_seconds_and_final_floor_stays_six(tmp_path: Path):
    assert PREVIEW_STATIC_MIN_MS == 3000
    assert STATIC_STRETCH_MIN_MS == 6000


def test_the_final_check_still_ignores_a_stretch_under_six_seconds(tmp_path: Path):
    # The final MP4 threshold stays at 6 s (tuned on the ready videos): a box
    # that moves for 8 s and freezes for the last 4 s is not flagged there.
    clip = make_moving_clip(tmp_path / "freeze-tail-4s.mp4", speed=60, stop_after_s=8)
    assert static_stretch_runs(clip, 12000, two_line_timing(), two_line_screen()) == []
