"""Text-to-speech: one WAV per approved segment, joined with short pauses.

Each script segment is synthesized separately (so a bad segment can be
regenerated without touching its neighbours), decoded to PCM at the profile's
sample rate, and concatenated with a short pause between segments. The result
reports the sample offset of every segment in the joined audio.

Written and spoken text are separate fields: ``ScriptSegment.spoken`` overrides
the written text, otherwise the glossary expands the written text
(written ``PLE`` -> spoken ``P L E``). The expansion keeps a written-word ->
spoken-token span map for captions and alignment.

Note: joins are plain concatenation with silence; no loudness matching or
crossfading is applied yet (observed limitation, see research notes).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from studio.voice import audio
from studio.voice.client import InferenceClient
from studio.voice.glossary import (
    Glossary,
    SpokenExpansion,
    WrittenSpan,
    canonical_token_coverage,
)
from studio.voice.textnorm import normalize


@dataclass(frozen=True)
class VoiceProfile:
    model: str
    voice: str
    sample_rate: int = audio.DEFAULT_SAMPLE_RATE
    #: Silence inserted between segments (seconds).
    pause_s: float = 0.3
    #: Speaking rate sent to the endpoint (observed honoured by kokoro-82m).
    speed: float = 1.0


@dataclass(frozen=True)
class ScriptSegment:
    id: str
    written: str
    #: Explicit spoken text; when None the glossary expands ``written``.
    spoken: str | None = None


@dataclass(frozen=True)
class SegmentTiming:
    id: str
    written: str
    spoken: str
    #: Sample range of the segment's speech in the joined audio (end exclusive,
    #: trailing pause not included).
    start_sample: int
    end_sample: int
    start_s: float
    end_s: float
    #: Wall-clock seconds the endpoint took for this segment.
    generated_s: float
    #: Written -> spoken mapping for this segment.
    expansion: SpokenExpansion | None = None


@dataclass
class SynthesisResult:
    joined_path: Path
    segment_paths: list[Path]
    sample_rate: int
    duration_s: float
    segments: list[SegmentTiming] = field(default_factory=list)
    pause_s: float = 0.0


def _expand_segment(
    segment: ScriptSegment, glossary: Glossary | None
) -> tuple[str, SpokenExpansion | None]:
    if segment.spoken is not None:
        return segment.spoken, None
    if glossary is None:
        return segment.written, None
    expansion = glossary.expand(segment.written)
    return expansion.spoken_text, expansion


async def synthesize_text(
    client: InferenceClient,
    text: str,
    profile: VoiceProfile,
) -> tuple[np.ndarray, float]:
    """Synthesize one text; returns (int16 mono PCM, generation seconds)."""
    started = time.perf_counter()
    wav_bytes = await client.speech(
        model=profile.model,
        voice=profile.voice,
        input=text,
        response_format="wav",
        speed=profile.speed if profile.speed != 1.0 else None,
    )
    elapsed = time.perf_counter() - started
    pcm = await asyncio.to_thread(audio.decode_pcm_bytes, wav_bytes, profile.sample_rate)
    if len(pcm) == 0:
        raise audio.AudioError("TTS returned no audio samples")
    return pcm, elapsed


async def synthesize(
    client: InferenceClient,
    segments: list[ScriptSegment],
    profile: VoiceProfile,
    *,
    glossary: Glossary | None = None,
    out_dir: str | Path,
) -> SynthesisResult:
    """Synthesize every segment and join them with pauses between segments."""
    if not segments:
        raise ValueError("no segments to synthesize")
    out = Path(out_dir)
    await asyncio.to_thread(out.mkdir, parents=True, exist_ok=True)

    joined_parts: list[np.ndarray] = []
    segment_paths: list[Path] = []
    timings: list[SegmentTiming] = []
    pause_samples = max(0, int(round(profile.pause_s * profile.sample_rate)))

    for segment in segments:
        spoken, expansion = _expand_segment(segment, glossary)
        pcm, generated_s = await synthesize_text(client, spoken, profile)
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
                generated_s=generated_s,
                expansion=expansion,
            )
        )
        if segment is not segments[-1]:
            joined_parts.append(np.zeros(pause_samples, dtype="<i2"))

    joined = np.concatenate(joined_parts) if joined_parts else np.zeros(0, dtype="<i2")
    joined_path = out / "narration.wav"
    await asyncio.to_thread(audio.write_wav, joined_path, joined, profile.sample_rate)
    return SynthesisResult(
        joined_path=joined_path,
        segment_paths=segment_paths,
        sample_rate=profile.sample_rate,
        duration_s=len(joined) / profile.sample_rate,
        segments=timings,
        pause_s=profile.pause_s,
    )


def global_written_spans(result: SynthesisResult) -> list[WrittenSpan]:
    """Map every written word of the whole narration to global spoken-token indices.

    Global spoken indices are canonical-token indices (``normalize``'s space,
    the aligner's ``source_indices`` space): each segment is offset by the
    cumulative count of its canonical tokens, and a segment with an expansion
    already carries canonical spans. For a segment without an expansion, the
    spoken tokens map 1:1 to written tokens by surface; each takes its
    canonical coverage (punctuation-only tokens are silent and get a
    zero-width range).
    """
    spans: list[WrittenSpan] = []
    offset = 0
    for segment in result.segments:
        tokens = normalize(segment.spoken)
        if segment.expansion is None:
            coverage = canonical_token_coverage(segment.spoken)
            spoken_tokens = segment.spoken.split()
            for local_index, token in enumerate(spoken_tokens):
                start, end = (
                    coverage[local_index]
                    if local_index < len(coverage)
                    else (len(tokens), len(tokens))
                )
                spans.append(WrittenSpan(local_index, token, offset + start, offset + end))
            offset += len(tokens)
            continue
        for span in segment.expansion.spans:
            spans.append(
                WrittenSpan(
                    written_index=span.written_index,
                    written_surface=span.written_surface,
                    spoken_start=offset + span.spoken_start,
                    spoken_end=offset + span.spoken_end,
                    matched_entry=span.matched_entry,
                )
            )
        offset += len(tokens)
    return spans
