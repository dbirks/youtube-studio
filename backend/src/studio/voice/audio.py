"""Audio helpers: ffmpeg decoding, WAV writing, silence detection, energy onsets.

All decoding goes through ffmpeg with an argument list (never a shell) and a
timeout, matching the capture backend's rules. This also copes with malformed
WAV headers: the Phonon server streams WAV with 0xffff size fields, which strict
parsers (including Python's ``wave``) reject, but ffmpeg reads fine.

PCM is represented as 1-D ``numpy.int16`` arrays at a stated sample rate.
"""

from __future__ import annotations

import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

DEFAULT_SAMPLE_RATE = 24000
FFMPEG_TIMEOUT_S = 120


class AudioError(Exception):
    """Decoding, encoding or analysis failure."""


def decode_pcm(path: str | Path, sample_rate: int = DEFAULT_SAMPLE_RATE) -> np.ndarray:
    """Decode any audio file to mono int16 PCM at ``sample_rate`` via ffmpeg."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(path),
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "pipe:1",
    ]
    try:
        # ffmpeg would read the terminal, and the kernel freezes a background job that does.
        result = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=FFMPEG_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioError(f"ffmpeg decode timed out after {FFMPEG_TIMEOUT_S}s") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace")[:300]
        raise AudioError(f"ffmpeg decode failed ({result.returncode}): {detail}")
    return np.frombuffer(result.stdout, dtype="<i2")


def decode_pcm_bytes(data: bytes, sample_rate: int = DEFAULT_SAMPLE_RATE) -> np.ndarray:
    """Decode audio bytes (e.g. an HTTP response body) via ffmpeg stdin."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        "pipe:0",
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "pipe:1",
    ]
    try:
        result = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            cmd, input=data, capture_output=True, timeout=FFMPEG_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioError(f"ffmpeg decode timed out after {FFMPEG_TIMEOUT_S}s") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace")[:300]
        raise AudioError(f"ffmpeg decode failed ({result.returncode}): {detail}")
    return np.frombuffer(result.stdout, dtype="<i2")


def write_wav(path: str | Path, pcm: np.ndarray, sample_rate: int) -> None:
    """Write int16 mono PCM to a standard WAV file (stdlib ``wave``)."""
    pcm = np.asarray(pcm, dtype="<i2")
    if pcm.ndim != 1:
        raise AudioError("write_wav expects 1-D mono PCM")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm.tobytes())


def pcm_duration_s(pcm: np.ndarray, sample_rate: int) -> float:
    return len(pcm) / sample_rate if sample_rate else 0.0


def frame_rms(pcm: np.ndarray, frame_s: float, sample_rate: int) -> np.ndarray:
    """RMS energy per frame; frames are ``frame_s`` seconds long, hop = frame."""
    step = max(1, int(frame_s * sample_rate))
    if len(pcm) == 0:
        return np.zeros(0, dtype=np.float64)
    usable = (len(pcm) // step) * step
    if usable == 0:
        frames = pcm.astype(np.float64) ** 2
        return np.sqrt([frames.mean()])
    frames = pcm[:usable].reshape(-1, step).astype(np.float64)
    return np.sqrt((frames**2).mean(axis=1))


@dataclass(frozen=True)
class SilenceRegion:
    start_s: float
    end_s: float


def find_silences(
    pcm: np.ndarray,
    sample_rate: int,
    *,
    frame_s: float = 0.02,
    min_silence_s: float = 0.25,
    rel_threshold: float = 0.02,
    floor_rms: float = 150.0,
) -> list[SilenceRegion]:
    """Find quiet regions: frame RMS below ``max(rel_threshold * peak, floor_rms)``.

    Adaptive (relative to the recording's peak) with an absolute floor so digital
    silence and room noise both count. Heuristic by design; callers that need
    exact speech/non-speech boundaries should use a dedicated speech detector.
    """
    rms = frame_rms(pcm, frame_s, sample_rate)
    if len(rms) == 0:
        return []
    peak = float(rms.max())
    threshold = max(rel_threshold * peak, floor_rms)
    quiet = rms <= threshold
    regions: list[SilenceRegion] = []
    start: int | None = None
    for index, is_quiet in enumerate(quiet):
        if is_quiet and start is None:
            start = index
        elif not is_quiet and start is not None:
            if (index - start) * frame_s >= min_silence_s:
                regions.append(SilenceRegion(start * frame_s, index * frame_s))
            start = None
    if start is not None and (len(quiet) - start) * frame_s >= min_silence_s:
        regions.append(SilenceRegion(start * frame_s, len(quiet) * frame_s))
    return regions


def split_points_at_silences(
    pcm: np.ndarray,
    sample_rate: int,
    *,
    max_chunk_s: float,
    overlap_s: float,
    **silence_kwargs: float,
) -> list[tuple[float, float]]:
    """Split [0, duration] into chunks of at most ``max_chunk_s`` (+ overlap),
    cut at silence midpoints when one is available near the nominal boundary,
    with ``overlap_s`` of overlap so boundary words survive imperfect silence
    detection. The last chunk always ends at the audio's end (tail kept).

    Returns (start_s, end_s) pairs. When no silence lies within a boundary's
    window, the cut falls back to the nominal boundary (hard cut); the overlap
    then carries the boundary word into the next chunk.
    """
    duration = pcm_duration_s(pcm, sample_rate)
    if duration <= max_chunk_s:
        return [(0.0, duration)]
    silences = find_silences(pcm, sample_rate, **silence_kwargs)  # type: ignore[arg-type]
    midpoints = [(region.start_s + region.end_s) / 2 for region in silences]
    cuts: list[float] = []
    nominal = max_chunk_s
    while nominal < duration - overlap_s:
        window = [m for m in midpoints if nominal - overlap_s <= m <= nominal]
        if window:
            cut = min(window, key=lambda m: abs(m - nominal))
        else:
            cut = nominal
        if cuts and cut - cuts[-1] < 2.0:
            cut = nominal
        cuts.append(cut)
        nominal = cut + max_chunk_s
    bounds = [0.0, *cuts, duration]
    chunks: list[tuple[float, float]] = []
    for index in range(len(bounds) - 1):
        start = bounds[index]
        end = bounds[index + 1]
        if index > 0:
            start = max(0.0, start - overlap_s)
        chunks.append((start, end))
    return chunks


def energy_onsets(pcm: np.ndarray, sample_rate: int, *, frame_s: float = 0.01) -> list[float]:
    """Heuristic onset times: frames where RMS crosses 25% of peak with a rising
    edge (previous frame below half that). Used only for coarse word-start checks,
    not as a forced aligner."""
    rms = frame_rms(pcm, frame_s, sample_rate)
    if len(rms) == 0:
        return []
    threshold = 0.25 * float(rms.max())
    onsets: list[float] = []
    for index in range(1, len(rms)):
        if rms[index] >= threshold and rms[index - 1] < threshold / 2:
            onsets.append(index * frame_s)
    return onsets


def energy_start_estimate(
    pcm: np.ndarray,
    sample_rate: int,
    start_s: float,
    *,
    window_s: float = 0.8,
    frame_s: float = 0.02,
    rel_threshold: float = 0.12,
    floor_rms: float = 200.0,
) -> float | None:
    """First frame at/after ``start_s`` (within ``window_s``) whose RMS exceeds
    ``max(rel_threshold * peak, floor_rms)``.

    More forgiving than :func:`energy_onsets` for soft speech starts: it needs
    any loud frame, not a rising edge across a quiet frame, so it finds the
    beginning of a segment even when the first word starts gently. Still a
    heuristic, not ground truth.
    """
    if len(pcm) == 0:
        return None
    rms = frame_rms(pcm, frame_s, sample_rate)
    if len(rms) == 0:
        return None
    threshold = max(rel_threshold * float(rms.max()), floor_rms)
    first_frame = int(start_s / frame_s)
    last_frame = min(len(rms), int((start_s + window_s) / frame_s) + 1)
    for index in range(max(0, first_frame), last_frame):
        if rms[index] >= threshold:
            return index * frame_s
    return None


def nearest_onset(onsets: list[float], target_s: float, *, window_s: float = 0.4) -> float | None:
    """Closest onset within ``window_s`` of ``target_s``, or None."""
    best: float | None = None
    best_distance = window_s
    for onset in onsets:
        distance = abs(onset - target_s)
        if distance <= best_distance:
            best_distance = distance
            best = onset
    return best


def local_onset_estimate(
    pcm: np.ndarray,
    sample_rate: int,
    target_s: float,
    *,
    window_s: float = 0.45,
    frame_s: float = 0.02,
    back_s: float = 0.25,
) -> float | None:
    """Audible onset of the word that starts near ``target_s``, or None.

    Looks for the first rising edge (a frame reaching a LOCAL peak-relative
    threshold after a quieter frame) in ``[target_s - back_s, target_s +
    window_s]``. The backward tolerance covers the recogniser's per-word
    lateness (up to ~0.25 s) without reaching into the previous word (whose
    onset is normally further back); the threshold is local, so quiet words
    stay detectable (unlike :func:`energy_onsets`, which uses 25% of the
    whole-file peak). With no local edge in the range, returns None: there is
    nothing to be late against. Heuristic, not ground truth.
    """
    rms = frame_rms(pcm, frame_s, sample_rate)
    if len(rms) == 0:
        return None
    lo = max(1, int((target_s - back_s) / frame_s))
    hi = min(len(rms), int((target_s + window_s) / frame_s) + 1)
    if hi <= lo:
        return None
    local_peak = float(rms[lo:hi].max())
    threshold = max(0.18 * local_peak, 150.0)
    for index in range(lo, hi):
        if rms[index] >= threshold and rms[index - 1] < threshold / 2:
            return index * frame_s
    return None
