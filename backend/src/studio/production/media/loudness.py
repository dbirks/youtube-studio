"""Loudness measurement and normalization with ffmpeg's loudnorm filter.

Loudness is normalized once, before timing (``time()`` calls this right
after padding), so the audio is never changed after alignment. Measurement
uses loudnorm's two-pass JSON report; normalization applies the measured
input facts with ``linear=true`` (a single gain plus true-peak limiting),
which keeps the result deterministic.
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from studio.production.media.ffmedia import (
    FFmpegError,
    run_ffmpeg,
    run_ffmpeg_verbose,
)

#: Target integrated loudness (LUFS) for narration; checks allow ~this.
TARGET_INTEGRATED_LUFS = -16.0
#: True-peak ceiling used when normalizing (dBTP); the check passes at <= -1.
TARGET_TRUE_PEAK_DBTP = -1.5

_NUMBER_RE = re.compile(r'"input_([a-z]+)"\s*:\s*"([-0-9.]+)"')


@dataclass(frozen=True)
class LoudnessFacts:
    integrated_lufs: float | None
    true_peak_dbtp: float | None
    lra_lu: float | None
    threshold_lufs: float | None


async def measure_loudness(path: str | Path) -> LoudnessFacts:
    """Measure a file's integrated loudness and true peak (EBU R128)."""
    cmd = [
        "-hide_banner",
        "-i",
        str(path),
        "-af",
        "loudnorm=I=-24:TP=-2:print_format=json",
        "-f",
        "null",
        "-",
    ]
    stderr = await run_ffmpeg_verbose(cmd)
    values = dict(_NUMBER_RE.findall(stderr))
    if not values:
        raise FFmpegError(f"loudnorm printed no measurements for {path}")

    def _get(key: str) -> float | None:
        raw = values.get(key)
        try:
            return float(raw) if raw is not None else None
        except ValueError:
            return None

    return LoudnessFacts(
        integrated_lufs=_get("i"),
        true_peak_dbtp=_get("tp"),
        lra_lu=_get("lra"),
        threshold_lufs=_get("thresh"),
    )


async def normalize_loudness(
    path: str | Path,
    *,
    target_i: float = TARGET_INTEGRATED_LUFS,
    target_tp: float = TARGET_TRUE_PEAK_DBTP,
) -> LoudnessFacts:
    """Two-pass normalize ``path`` in place (atomic); return post-facts."""
    path = Path(path)
    facts = await measure_loudness(path)
    if facts.integrated_lufs is None or facts.true_peak_dbtp is None:
        raise FFmpegError(f"loudness measurement incomplete for {path}")
    filter_spec = (
        f"loudnorm=I={target_i}:TP={target_tp}:linear=true:offset=0"
        f":measured_I={facts.integrated_lufs}:measured_TP={facts.true_peak_dbtp}"
        f":measured_thresh={facts.threshold_lufs}:measured_LRA={facts.lra_lu}"
    )
    tmp = path.parent / f".tmp-loudnorm-{uuid.uuid4().hex}{path.suffix}"
    try:
        await run_ffmpeg(
            ["-i", str(path), "-af", filter_spec, "-c:a", "pcm_s16le", str(tmp)],
        )
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return await measure_loudness(path)
