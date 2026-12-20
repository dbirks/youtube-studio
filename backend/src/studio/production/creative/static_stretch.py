"""Deterministic static-picture detection on rendered videos.

The renderer's own motion fingerprint covers the composited frame - scene,
overlay and captions - so a changing caption keeps the fingerprint changing
while the picture underneath is frozen (seen live 2026-12-19: round-2 video
"Why a Lookup Beats a Calculation", picture unchanged from 0:33 to 1:00
while the narration explained the two gates; the sheet judge named one
sentence only). This module samples the real picture OUTSIDE the caption
band: every 0.5 s on a final MP4, and on the preview's sentence frames, and
flags any stretch with no meaningful change while the narration continues -
longer than 6 s on the final MP4 (the tuned threshold below), longer than 3 s
on the preview's sparse sentence frames, where catching an empty picture still
allows a correction before the render - naming the sentences it covers.

Thresholds were tuned on the existing ready videos (round-1 "Stack with side
tables", two stored renders): a truly frozen picture sits at a mean absolute
pixel difference of 0.0-0.04 (h264 noise on identical source frames), while
normal slow motion measured at least 0.11 (a 300 px box crossing at 4 px/s)
and the ready videos' moving stretches sit at 0.3-1.3. STATIC_CHANGE_THRESHOLD
= 0.05 sits in that gap; see the task NOTES for the measured numbers.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

from studio.production.creative.scene import _run_ffmpeg_sync
from studio.production.creative.schemas import ScreenScript

#: Samples every this many milliseconds on the final MP4 ("about 0.5 s").
STATIC_SAMPLE_INTERVAL_MS = 500
#: The caption band starts at about y=1330 (two 60 px lines bottom-anchored
#: at y=1470 in the 1080x1920 frame; the renderer's own cut report uses the
#: same caption line). Everything at or below this row is left out of the
#: change measure, with a 30 px margin: caption changes are not picture
#: motion. The crop is resolution-independent (preview frames are 540x960).
CAPTION_BAND_TOP_PX = 1300
#: Downscaled size for the change measure (about 1/8 of the cropped frame).
SAMPLE_SCALE = (136, 164)
#: A consecutive-sample pair below this mean absolute pixel difference (0-255
#: scale) counts as "no meaningful change". Frozen pictures measure 0.0-0.04;
#: normal slow motion measures 0.11 and above.
STATIC_CHANGE_THRESHOLD = 0.05
#: A stretch strictly longer than this while the narration continues is flagged
#: on the final MP4 (samples every 0.5 s).
STATIC_STRETCH_MIN_MS = 6000
#: The same check on a preview's sentence frames runs before the render, where
#: catching an empty picture still lets the scene be corrected: preview frames
#: are one per sentence, so a near-identical run spanning more than this is
#: flagged (the live empty picture ran 11.5 s; a 3 s floor catches shorter
#: ones before the final render, while the tuned final threshold stays).
PREVIEW_STATIC_MIN_MS = 3000

_CROP_FILTER = f"crop=iw:floor(ih*{CAPTION_BAND_TOP_PX}/1920):0:0"
_SAMPLE_FILTER = f"{_CROP_FILTER},scale={SAMPLE_SCALE[0]}:{SAMPLE_SCALE[1]}"
_FRAME_BYTES = SAMPLE_SCALE[0] * SAMPLE_SCALE[1] * 3


def _sample_diffs(raw: bytes, frame_count: int) -> list[float]:
    """Mean absolute pixel difference between consecutive downscaled frames."""
    width, height = SAMPLE_SCALE
    frames = np.frombuffer(raw[: frame_count * _FRAME_BYTES], dtype=np.uint8)
    frames = frames.reshape(frame_count, height, width, 3).astype(np.int16)
    return [
        float(np.abs(frames[index] - frames[index - 1]).mean()) for index in range(1, frame_count)
    ]


def sample_static_diffs(video_path: str | Path) -> list[float]:
    """The picture change between consecutive 0.5 s samples outside the caption band."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-i",
            str(video_path),
            "-vf",
            f"fps={1000 // STATIC_SAMPLE_INTERVAL_MS},{_SAMPLE_FILTER}",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=180,
    )
    if proc.returncode != 0 or len(proc.stdout) < _FRAME_BYTES:
        raise RuntimeError(
            "could not sample frames for the static check: "
            + proc.stderr.decode("utf-8", "replace")[:300]
        )
    frame_count = len(proc.stdout) // _FRAME_BYTES
    return _sample_diffs(proc.stdout, frame_count)


def decode_static_sample(path: str | Path) -> np.ndarray:
    """One image (a preview frame PNG) as the same downscaled, caption-free array."""
    raw = _run_ffmpeg_sync(
        ["-i", str(path), "-vf", _SAMPLE_FILTER, "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
        stdout=subprocess.PIPE,
    )
    if len(raw) < _FRAME_BYTES:
        raise RuntimeError(f"could not decode {path} for the static check")
    width, height = SAMPLE_SCALE
    return np.frombuffer(raw[:_FRAME_BYTES], dtype=np.uint8).reshape(height, width, 3)


def _static_sample_runs(
    diffs: list[float], *, threshold: float = STATIC_CHANGE_THRESHOLD
) -> list[tuple[int, int]]:
    """Index ranges (inclusive) of consecutive samples with no meaningful change.

    ``diffs[i]`` is the change between sample ``i`` and ``i + 1``; a run
    ``(first, last)`` means samples ``first..last`` are all equal. A run of
    one pair is not a stretch; only ranges of at least two samples come back.
    """
    runs: list[tuple[int, int]] = []
    first: int | None = None
    for index, diff in enumerate(diffs):
        if diff < threshold:
            if first is None:
                first = index
        else:
            if first is not None:
                runs.append((first, index))
                first = None
    if first is not None:
        runs.append((first, len(diffs)))
    return [(start, end) for start, end in runs if end > start]


def _narration_overlaps(timing: dict[str, Any], start_ms: int, end_ms: int) -> bool:
    """Is any caption cue or spoken line being said during the stretch?"""
    for cue in timing.get("cues") or []:
        if int(cue.get("start_ms", 0)) < end_ms and int(cue.get("end_ms", 0)) > start_ms:
            return True
    for done in (timing.get("line_bounds") or {}).values():
        if (
            isinstance(done, dict)
            and int(done.get("start_ms", 0)) < end_ms
            and int(done.get("end_ms", 0)) > start_ms
        ):
            return True
    return False


def _sentences_overlapping(
    timing: dict[str, Any], screen: ScreenScript | None, start_ms: int, end_ms: int
) -> list[dict[str, str]]:
    """The spoken sentences the stretch covers: lines first, caption text as fallback."""
    bounds = timing.get("line_bounds") or {}
    text_by_id = {str(line.id): str(line.text) for line in (screen.lines if screen else [])}
    sentences: list[dict[str, str]] = []
    for line_id, done in bounds.items():
        if not isinstance(done, dict):
            continue
        text = text_by_id.get(str(line_id), "")
        if not text:
            continue
        if int(done.get("start_ms", 0)) < end_ms and int(done.get("end_ms", 0)) > start_ms:
            sentences.append({"line_id": str(line_id), "text": text})
    if sentences:
        return sentences
    for cue in timing.get("cues") or []:
        text = str(cue.get("text", "")).strip()
        if text and int(cue.get("start_ms", 0)) < end_ms and int(cue.get("end_ms", 0)) > start_ms:
            sentences.append({"line_id": "", "text": text})
    return sentences


def _named_sentences(run: dict[str, Any], limit: int = 4) -> str:
    items = list(run.get("lines") or [])
    parts: list[str] = []
    for item in items[:limit]:
        text = re.sub(r"\s+", " ", str(item.get("text", "")))[:60]
        line_id = str(item.get("line_id", ""))
        parts.append(f'line {line_id} ("{text}")' if line_id else f'the caption ("{text}")')
    if len(items) > limit:
        parts.append(f"and {len(items) - limit} more")
    return ", ".join(parts) or "the narration"


def static_stretch_runs(
    video_path: str | Path,
    duration_ms: int,
    timing: dict[str, Any],
    screen: ScreenScript | None = None,
) -> list[dict[str, Any]]:
    """Stretches longer than 6 s with no picture change while narration continues.

    One entry per stretch, in time order: ``{"start_ms", "end_ms", "lines"}``
    where ``lines`` names the spoken sentences the stretch covers. Without
    timing there is nothing to name and no narration to continue, so the
    answer is empty.
    """
    timing = timing or {}
    if not timing:
        return []
    diffs = sample_static_diffs(video_path)
    if len(diffs) < 2:
        return []
    runs: list[dict[str, Any]] = []
    for first, last in _static_sample_runs(diffs):
        start_ms = first * STATIC_SAMPLE_INTERVAL_MS
        end_ms = min(last * STATIC_SAMPLE_INTERVAL_MS, int(duration_ms))
        if (last - first) * STATIC_SAMPLE_INTERVAL_MS <= STATIC_STRETCH_MIN_MS:
            continue
        if not _narration_overlaps(timing, start_ms, end_ms):
            continue
        runs.append(
            {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "lines": _sentences_overlapping(timing, screen, start_ms, end_ms),
            }
        )
    return runs


def static_stretch_detail(runs: list[dict[str, Any]]) -> str:
    """The final_frames check wording: what never changed, when, and which sentences."""
    parts: list[str] = []
    for run in runs[:3]:
        start_ms, end_ms = int(run["start_ms"]), int(run["end_ms"])
        parts.append(
            f"the picture did not change for {end_ms // 1000 - start_ms // 1000} s "
            f"from {_clock(start_ms)} to {_clock(end_ms)} while these sentences were "
            f"spoken: {_named_sentences(run)}"
        )
    if len(runs) > 3:
        parts.append(f"and {len(runs) - 3} more")
    return "; ".join(parts)


def _clock(ms: int) -> str:
    return f"{ms // 60000}:{(ms // 1000) % 60:02d}"


def _static_fact(run: dict[str, Any]) -> str:
    """One correction fact, like the other measured findings."""
    start_ms, end_ms = int(run["start_ms"]), int(run["end_ms"])
    return (
        f"- the picture did not change from {start_ms // 1000}.{start_ms % 1000:03d} s to "
        f"{end_ms // 1000}.{end_ms % 1000:03d} s ({(end_ms - start_ms) // 1000} s) while the "
        f"narration continued over {_named_sentences(run)}; make the picture show each of "
        "those sentences during its time"
    )


def preview_static_facts(
    preview: dict[str, Any],
    timing: dict[str, Any],
    screen: ScreenScript | None = None,
) -> list[str]:
    """The same check on a preview's sentence frames, as correction facts.

    A preview has no MP4 to sample, so consecutive sentence frames are
    compared instead: a run of near-identical frames spans at least the time
    between its first and last frame. Undecodable frames or a missing preview
    never break the scene method: the answer is just empty.
    """
    frames = [
        (int(frame["at_ms"]), str(frame.get("full_path") or frame.get("path") or ""))
        for frame in (preview or {}).get("preview_frames") or []
        if frame.get("full_path") or frame.get("path")
    ]
    if len(frames) < 2:
        return []
    frames.sort(key=lambda item: item[0])
    timing = timing or {}
    if not timing:
        return []
    try:
        arrays = [(at_ms, decode_static_sample(path)) for at_ms, path in frames]
    except (RuntimeError, OSError, ValueError):
        return []
    diffs = [
        float(np.abs(arrays[index][1] - arrays[index - 1][1]).mean())
        for index in range(1, len(arrays))
    ]
    facts: list[str] = []
    for first, last in _static_sample_runs(diffs):
        start_ms, end_ms = arrays[first][0], arrays[last][0]
        if end_ms - start_ms <= PREVIEW_STATIC_MIN_MS:
            continue
        if not _narration_overlaps(timing, start_ms, end_ms):
            continue
        facts.append(
            _static_fact(
                {
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "lines": _sentences_overlapping(timing, screen, start_ms, end_ms),
                }
            )
        )
    return facts
