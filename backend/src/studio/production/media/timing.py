"""time(): word times, caption cues, scene bounds and marker times.

Takes the joined narration from :func:`~studio.production.media.narration.narrate`,
adds 300 ms of silence before the first word and 900 ms after the last,
normalizes loudness once (before any timing is computed, so the audio is
never changed after alignment), then aligns the approved script words to the
recogniser's word times and derives everything the renderer and the Revision
need from it:

- word times (written words, in ms);
- caption cues (calm phrase cues from the written text, onset-checked);
- scene start/end: scenes are contiguous, cover the whole video, and change
  in the pause before their first segment (the midpoint of the gap);
- marker times: a marker is the start of its phrase as spoken, in ms.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from studio.production.media.atomicio import write_atomic_wav_async
from studio.production.media.loudness import normalize_loudness
from studio.production.media.narration import WORD_TIMES_MODEL, NarrationResult, SegmentNarration
from studio.production.media.script import (
    CueRow,
    Script,
    ScriptValidationError,
    phrase_positions,
    validate_script,
    words_of,
)
from studio.voice import audio
from studio.voice.align import (
    AlignmentReport,
    SegmentSpan,
    TimedWrittenWord,
    align_segments,
    project_to_written,
)
from studio.voice.asr import transcribe
from studio.voice.captions import (
    MAX_WORDS_PER_CUE,
    MIN_CUE_DURATION_S,
    MIN_WORDS_PER_CUE,
    Cue,
    _wrap,
    build_cues,
    enforce_onset_policy,
    validate_cues,
)
from studio.voice.client import InferenceClient
from studio.voice.glossary import WrittenSpan, canonical_token_coverage
from studio.voice.textnorm import normalize

#: Silence added before the first word (task requirement).
LEAD_SILENCE_MS = 300
#: Silence added after the last word (task requirement).
TRAIL_SILENCE_MS = 900


@dataclass(frozen=True)
class TimedWord:
    """One written (approved-script) word with times in ms."""

    segment_id: str
    index: int  # global written-word index across the script
    surface: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class TimedScene:
    id: str
    title: str
    showing: str
    simplifies: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class TimingResult:
    duration_ms: int
    #: Padded, loudness-normalized WAV - the audio the renderer must receive.
    narration_path: Path
    sample_rate: int
    words: list[TimedWord]
    cues: list[Cue]
    scenes: list[TimedScene]
    #: Marker name -> time in ms (start of the phrase as spoken).
    markers: dict[str, int]
    #: Caption rule violations (empty means the cue track is valid).
    caption_violations: list[str]
    alignment: AlignmentReport | None = None


def cue_rows_for(cues: list[Cue]) -> list[CueRow]:
    """Revision cue rows: display lines joined with newlines (SRT convention)."""
    return [
        CueRow(
            start_ms=round(cue.start_s * 1000),
            end_ms=round(cue.end_s * 1000),
            text="\n".join(cue.lines),
        )
        for cue in cues
    ]


def global_written_spans(segments: list[SegmentNarration]) -> list[WrittenSpan]:
    """Written-word -> spoken-token spans across all narration segments.

    The global spoken index is in the CANONICAL token space (``normalize``'
    output, the aligner's ``source_indices`` space): each segment is offset by
    the cumulative count of canonical tokens, matching how
    :func:`~studio.voice.align.align_segments` offsets its per-segment source
    indices, and within a segment every span is canonical too (expansion spans
    are canonicalized by the glossary; the no-expansion branch maps each
    written surface token to its canonical coverage). So every written span
    finds a word in the alignment, even when normalization drops
    punctuation-only tokens or merges surface tokens.
    """
    spans: list[WrittenSpan] = []
    offset = 0
    for segment in segments:
        tokens = normalize(segment.spoken)
        if segment.expansion is None:
            # No glossary match: written and spoken tokens are 1:1 by surface;
            # canonicalize each surface token's position so the spans live in
            # the aligner's token space.
            coverage = canonical_token_coverage(segment.spoken)
            for local_index, token in enumerate(words_of(segment.written)):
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


def scene_bounds(
    script: Script, narration: NarrationResult, lead_s: float, duration_s: float
) -> list[TimedScene]:
    """Contiguous scene bounds covering [0, duration]; changes in the pause."""
    spans = {
        segment.id: (segment.start_s + lead_s, segment.end_s + lead_s)
        for segment in narration.segments
    }
    first_segment_of: dict[str, str] = {}
    for segment in script.segments:
        first_segment_of.setdefault(segment.scene_id, segment.id)
    index_of = {segment.id: index for index, segment in enumerate(script.segments)}
    starts: list[float] = []
    for scene in script.scenes:
        first = first_segment_of[scene.id]
        index = index_of[first]
        if index == 0:
            starts.append(0.0)
            continue
        previous_end = spans[script.segments[index - 1].id][1]
        first_start = spans[first][0]
        starts.append((previous_end + first_start) / 2)
    scenes: list[TimedScene] = []
    for position, scene in enumerate(script.scenes):
        end = starts[position + 1] if position + 1 < len(starts) else duration_s
        scenes.append(
            TimedScene(
                id=scene.id,
                title=scene.title,
                showing=scene.showing,
                simplifies=scene.simplifies,
                start_ms=round(starts[position] * 1000),
                end_ms=round(end * 1000),
            )
        )
    return scenes


def marker_times(script: Script, words: list[TimedWord]) -> dict[str, int]:
    """Marker name -> ms: the start of its phrase as spoken."""
    segment_offset: dict[str, int] = {}
    offset = 0
    for segment in script.segments:
        segment_offset[segment.id] = offset
        offset += len(words_of(segment.written))
    by_index = {word.index: word for word in words}
    markers: dict[str, int] = {}
    for marker in script.markers:
        segment = next(s for s in script.segments if s.id == marker.segment_id)
        positions = phrase_positions(segment.written, marker.phrase)
        occurrence = marker.occurrence or 1
        if not positions or not 1 <= occurrence <= len(positions):
            raise ScriptValidationError(
                [
                    f"marker '{marker.name}': the phrase '{marker.phrase}' does not occur "
                    f"in segment '{marker.segment_id}' as given"
                ]
            )
        position = positions[occurrence - 1]
        word = by_index[segment_offset[marker.segment_id] + position]
        markers[marker.name] = word.start_ms
    return markers


def recut_short_cues(
    words: list[TimedWrittenWord],
    cues: list[Cue],
    *,
    min_duration_s: float = MIN_CUE_DURATION_S,
    max_words: int = MAX_WORDS_PER_CUE,
    min_words: int = MIN_WORDS_PER_CUE,
) -> list[Cue]:
    """Fix cues shorter than the minimum by re-cutting at word boundaries.

    ``build_cues`` plus ``enforce_onset_policy`` can leave a short cue that
    neither merging nor their own extension repairs: with dense real word
    times the next cue's snapped start can sit inside the silence gap a short
    cue would need to extend into (observed live: "from the model", 0.64 s).
    Each short cue here first extends into the following silence (up to the
    next word's start, pushing the next cue's start past it), then trades the
    next word in while the word budget and the neighbour's minimum allow.
    """
    # Contiguous word ranges, one per cue (merged cues span both).
    ranges: list[tuple[int, int]] = []
    cursor = 0
    for cue in cues:
        count = len(cue.text.split())
        ranges.append((cursor, cursor + count))
        cursor += count

    result: list[Cue] = []
    pushed = 0.0  # earliest allowed start for the next cue
    for index, (start, end) in enumerate(ranges):
        cue = cues[index]
        start_s = max(cue.start_s, pushed)
        end_s = max(words[end - 1].end_s, cue.end_s)
        # Extend into the following silence gap while too short.
        while end_s - start_s < min_duration_s and end < len(words):
            next_start = words[end].start_s
            if next_start <= end_s:
                break
            end_s = next_start
        # Still short with no usable gap: trade the next word in.
        while end_s - start_s < min_duration_s and end < len(words):
            new_word_count = end - start + 1
            neighbour_keeps = (
                index + 1 >= len(ranges) or ranges[index + 1][1] - (end + 1) >= min_words
            )
            if new_word_count > max_words or not neighbour_keeps:
                break
            end += 1
            end_s = max(end_s, words[end - 1].end_s)
        if index + 1 < len(ranges):
            ranges[index + 1] = (end, ranges[index + 1][1])
        pushed = end_s
        text = " ".join(word.surface for word in words[start:end])
        result.append(
            Cue(
                index=cue.index,
                start_s=start_s,
                end_s=max(end_s, start_s),
                lines=tuple(_wrap(text, 32)),
                warnings=cue.warnings,
            )
        )
    return result


def caption_timing_warning(caption_violations: list[str]) -> dict[str, str]:
    """The "caption_timing" extra check for cues that are still short.

    A short caption is style, not integrity (ADR 0007): :func:`build_cues`
    merges what it can within a sentence and extends into silence,
    :func:`recut_short_cues` re-cuts the rest at word boundaries. Whatever
    still measures short is reported as a warning with this check's shape
    ({code, label, status, detail}); it never fails the video.
    """
    short = [violation for violation in caption_violations if "duration" in violation]
    if not short:
        return {
            "code": "caption_timing",
            "label": "Caption timing",
            "status": "pass",
            "detail": f"every cue lasts at least {MIN_CUE_DURATION_S:g} seconds",
        }
    return {
        "code": "caption_timing",
        "label": "Caption timing",
        "status": "warn",
        "detail": f"{len(short)} cue(s) still short after repair: " + "; ".join(short[:8]),
    }


async def time(  # noqa: A001 - the task names this stage "time"
    script: Script,
    narration: NarrationResult,
    *,
    client: InferenceClient | None = None,
    word_model: str = WORD_TIMES_MODEL,
    asr_words: list | None = None,
    out_path: str | Path | None = None,
) -> TimingResult:
    """Pad, normalize, align and derive word times, cues, scenes and markers."""
    errors = validate_script(script)
    if errors:
        raise ScriptValidationError(errors)
    rate = narration.sample_rate
    lead = int(round(LEAD_SILENCE_MS / 1000 * rate))
    trail = int(round(TRAIL_SILENCE_MS / 1000 * rate))
    pcm = await asyncio.to_thread(audio.decode_pcm, narration.joined_path, rate)
    padded = np.concatenate([np.zeros(lead, dtype="<i2"), pcm, np.zeros(trail, dtype="<i2")])
    timed_path = (
        Path(out_path)
        if out_path is not None
        else narration.joined_path.parent / "narration-timed.wav"
    )
    await write_atomic_wav_async(timed_path, padded, rate)
    # Normalize loudness once, before timing: the audio is never changed after
    # alignment, so every time computed here stays true for the final audio.
    await normalize_loudness(timed_path)
    pcm = await asyncio.to_thread(audio.decode_pcm, timed_path, rate)
    duration_s = len(pcm) / rate
    lead_s = lead / rate

    if asr_words is None:
        if client is None:
            raise ValueError(
                "time() needs an inference client (or explicit asr_words) to get word times"
            )
        result = await transcribe(client, timed_path, model=word_model, word_times=True)
        asr_words = result.words

    spans = global_written_spans(narration.segments)
    expected_segments = [
        (segment.spoken, SegmentSpan(segment.id, segment.start_s + lead_s, segment.end_s + lead_s))
        for segment in narration.segments
    ]
    onsets = audio.energy_onsets(pcm, rate)
    alignment = align_segments(expected_segments, asr_words, duration_s=duration_s, onsets=onsets)
    timed_written = project_to_written(alignment, spans)
    if len(timed_written) != len(spans):
        raise ScriptValidationError(
            [
                f"alignment produced {len(timed_written)} written words but the script "
                f"has {len(spans)}; the glossary and the narration disagree"
            ]
        )

    words: list[TimedWord] = []
    for written_index, timed in enumerate(timed_written):
        segment_id = _segment_for_index(script, written_index)
        words.append(
            TimedWord(
                segment_id=segment_id,
                index=written_index,
                surface=timed.surface,
                start_ms=round(timed.start_s * 1000),
                end_ms=round(timed.end_s * 1000),
            )
        )

    cues = enforce_onset_policy(build_cues(timed_written, audio_end_s=duration_s), pcm, rate)
    violations = validate_cues(cues, audio_duration_s=duration_s)
    if any("duration" in violation for violation in violations):
        cues = recut_short_cues(timed_written, cues)
        violations = validate_cues(cues, audio_duration_s=duration_s)
    scenes = scene_bounds(script, narration, lead_s, duration_s)
    markers = marker_times(script, words)
    return TimingResult(
        duration_ms=int(round(duration_s * 1000)),
        narration_path=timed_path,
        sample_rate=rate,
        words=words,
        cues=cues,
        scenes=scenes,
        markers=markers,
        caption_violations=violations,
        alignment=alignment,
    )


def _segment_for_index(script: Script, written_index: int) -> str:
    offset = 0
    for segment in script.segments:
        count = len(words_of(segment.written))
        if written_index < offset + count:
            return segment.id
        offset += count
    raise ScriptValidationError(
        [f"written word {written_index} is past the end of the script's segments"]
    )
