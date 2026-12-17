"""Retake: re-synthesize failing segments and rebuild the joined narration.

Given failing segment ids and alternative candidates (a different allowed
spoken spelling, or a different voice speed), each failing segment is
synthesized at most ``MAX_RETAKES`` times in total (the original plus the
alternatives), every attempt is transcribed and scored by ``verify()``, the
best attempt is kept, and the joined audio plus per-segment timings are
rebuilt from the kept pieces. Non-failing segments are reused unchanged
(from a previous ``SynthesisResult``, or synthesized fresh when none is given).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

from studio.voice import audio
from studio.voice.client import InferenceClient
from studio.voice.glossary import Glossary
from studio.voice.tts import (
    ScriptSegment,
    SegmentTiming,
    SynthesisResult,
    VoiceProfile,
    _expand_segment,
    synthesize_text,
)
from studio.voice.verify import verify

#: Hard cap on synthesis attempts per failing segment (original + retakes).
MAX_RETAKES = 3
#: Default model used to score each attempt.
DEFAULT_CHECK_MODEL = "qwen3-asr-1-7b"


@dataclass(frozen=True)
class RetakeVariant:
    """One alternative for a failing segment.

    ``spoken`` overrides the glossary-expanded text (another allowed
    spelling); ``speed`` overrides the profile's speaking rate. ``None``
    keeps the default.
    """

    spoken: str | None = None
    speed: float | None = None


@dataclass
class RetakeAttempt:
    segment_id: str
    spoken: str
    speed: float
    ok: bool
    match_ratio: float
    differences: int
    kept: bool
    wav_path: Path | None = None
    pcm: np.ndarray | None = field(default=None, repr=False)

    def score(self) -> tuple[bool, int, float]:
        return (self.ok, -self.differences, self.match_ratio)


@dataclass
class RetakeResult:
    #: Rebuilt joined narration with correct per-segment timings.
    result: SynthesisResult
    #: Every attempt made for failing segments, in order.
    attempts: list[RetakeAttempt] = field(default_factory=list)
    #: Kept attempt per failing segment id.
    kept: dict[str, RetakeAttempt] = field(default_factory=dict)


async def _score_attempt(
    client: InferenceClient,
    pcm: np.ndarray,
    sample_rate: int,
    expected_spoken: str,
    out_path: Path,
    check_model: str,
) -> tuple[bool, float, int]:
    """Verify one attempt's audio; a failed ASR call scores worst, not fatal."""
    await asyncio.to_thread(audio.write_wav, out_path, pcm, sample_rate)
    try:
        raw = await client.transcriptions(
            model=check_model, file_path=str(out_path), response_format="json"
        )
    except Exception:
        return False, 0.0, 10**6
    heard = str(raw.get("text", "")) if isinstance(raw, dict) else ""
    report = verify(expected_spoken, heard)
    differences = len(report.omitted) + len(report.added) + len(report.substituted)
    return report.ok, report.match_ratio, differences


async def retake_segments(
    client: InferenceClient,
    segments: list[ScriptSegment],
    profile: VoiceProfile,
    *,
    failing_ids: list[str],
    variants: dict[str, list[RetakeVariant]],
    glossary: Glossary | None = None,
    out_dir: str | Path,
    previous: SynthesisResult | None = None,
    max_attempts: int = MAX_RETAKES,
    check_model: str = DEFAULT_CHECK_MODEL,
) -> RetakeResult:
    """Retake the failing segments and rebuild the joined narration.

    ``variants[id]`` lists alternative candidates for segment ``id``; the
    original synthesis counts as the first attempt, so at most ``max_attempts``
    attempts are made per failing segment. Scoring: fewer word-check
    differences wins; ties keep the earlier attempt (the original is preferred
    unless an alternative is strictly better).
    """
    failing = set(failing_ids)
    unknown = failing - {segment.id for segment in segments}
    if unknown:
        raise ValueError(f"failing segment ids not in the script: {sorted(unknown)}")
    max_attempts = max(1, min(max_attempts, MAX_RETAKES))
    out = Path(out_dir)
    await asyncio.to_thread(out.mkdir, parents=True, exist_ok=True)

    attempts: list[RetakeAttempt] = []
    kept_pcm: dict[str, np.ndarray] = {}
    kept_attempt: dict[str, RetakeAttempt] = {}

    for segment in segments:
        spoken, expansion = _expand_segment(segment, glossary)
        if segment.id not in failing:
            if previous is not None:
                index = next(i for i, seg in enumerate(previous.segments) if seg.id == segment.id)
                pcm = await asyncio.to_thread(
                    audio.decode_pcm, previous.segment_paths[index], profile.sample_rate
                )
            else:
                pcm, _elapsed = await synthesize_text(client, spoken, profile)
            kept_pcm[segment.id] = pcm
            continue

        candidates: list[RetakeVariant] = [RetakeVariant()]
        candidates.extend(variants.get(segment.id, [])[: max(0, max_attempts - 1)])
        best: RetakeAttempt | None = None
        for attempt_index, variant in enumerate(candidates):
            variant_spoken = variant.spoken if variant.spoken is not None else spoken
            variant_speed = variant.speed if variant.speed is not None else profile.speed
            variant_profile = replace(profile, speed=variant_speed)
            pcm, _elapsed = await synthesize_text(client, variant_spoken, variant_profile)
            wav_path = out / f"segment-{segment.id}-attempt-{attempt_index}.wav"
            ok, match_ratio, differences = await _score_attempt(
                client, pcm, profile.sample_rate, spoken, wav_path, check_model
            )
            attempt = RetakeAttempt(
                segment_id=segment.id,
                spoken=variant_spoken,
                speed=variant_speed,
                ok=ok,
                match_ratio=round(match_ratio, 4),
                differences=differences,
                kept=False,
                wav_path=wav_path,
                pcm=pcm,
            )
            attempts.append(attempt)
            if best is None or attempt.score() > best.score():
                best = attempt
        assert best is not None
        # Keep the full attempt history for the report; mark only the best kept.
        for attempt in attempts:
            if attempt.segment_id == segment.id:
                attempt.kept = attempt is best
        kept_pcm[segment.id] = best.pcm if best.pcm is not None else np.zeros(0, dtype="<i2")
        kept_attempt[segment.id] = best

    # Rebuild the joined audio and timings from the kept pieces.
    pause_samples = max(0, int(round(profile.pause_s * profile.sample_rate)))
    joined_parts: list[np.ndarray] = []
    segment_paths: list[Path] = []
    timings: list[SegmentTiming] = []
    for segment in segments:
        pcm = kept_pcm[segment.id]
        spoken, expansion = _expand_segment(segment, glossary)
        segment_path = out / f"segment-{segment.id}.wav"
        await asyncio.to_thread(audio.write_wav, segment_path, pcm, profile.sample_rate)
        segment_paths.append(segment_path)
        start_sample = sum(len(part) for part in joined_parts)
        joined_parts.append(pcm)
        end_sample = start_sample + len(pcm)
        timings.append(
            SegmentTiming(
                id=segment.id,
                written=segment.written,
                spoken=spoken,
                start_sample=start_sample,
                end_sample=end_sample,
                start_s=start_sample / profile.sample_rate,
                end_s=end_sample / profile.sample_rate,
                generated_s=0.0,
                expansion=expansion,
            )
        )
        if segment is not segments[-1]:
            joined_parts.append(np.zeros(pause_samples, dtype="<i2"))

    joined = np.concatenate(joined_parts) if joined_parts else np.zeros(0, dtype="<i2")
    joined_path = out / "narration.wav"
    await asyncio.to_thread(audio.write_wav, joined_path, joined, profile.sample_rate)
    result = SynthesisResult(
        joined_path=joined_path,
        segment_paths=segment_paths,
        sample_rate=profile.sample_rate,
        duration_s=len(joined) / profile.sample_rate,
        segments=timings,
        pause_s=profile.pause_s,
    )
    return RetakeResult(result=result, attempts=attempts, kept=kept_attempt)
