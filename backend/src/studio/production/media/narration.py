"""narrate(): synthesize the script, word-check it, re-check differences with
a second recogniser, retake failing segments, and rebuild the joined WAV.

Pipeline per segment:

1. glossary-expand the written text -> spoken text;
2. synthesize with the voice profile (one WAV per segment);
3. join segments with each segment's ``pause_after_ms`` -> ``narration.wav``;
4. word check: transcribe the segment with the accurate recogniser and
   ``verify()`` it against the spoken text;
5. every difference gets a second opinion (the other recogniser re-listens
   to the region); confirmed or unrescued-fatal differences make the segment
   fail;
6. failing segments are retaken: at most ``max_retakes`` further synthesis
   attempts, each scored by ``verify()``, stopping at the first pass; the
   best attempt (fewest differences, then the original on ties) is kept;
7. a failure that remains is returned as a failed check with the words the
   recogniser heard - never hidden.

Every file write is atomic (temp + rename), so a crash mid-pipeline leaves
no partial artifact and a rerun reproduces the same files.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from studio.production.media.atomicio import write_atomic_wav_async
from studio.production.media.script import Script, ScriptValidationError, validate_script
from studio.voice import audio
from studio.voice.asr import AsrWord, parse_transcription
from studio.voice.client import InferenceClient
from studio.voice.glossary import Glossary, SpokenExpansion, load_default_glossary
from studio.voice.second_opinion import (
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_WARN,
    SecondOpinion,
    other_recogniser,
    resolve_differences,
)
from studio.voice.tts import VoiceProfile, synthesize_text
from studio.voice.verify import VerificationReport, WordDiff, is_fatal, verify

#: Accurate recogniser used for the word check.
DEFAULT_CHECK_MODEL = "qwen3-asr-1-7b"
#: Word-times recogniser (needed to locate differences for the second opinion).
WORD_TIMES_MODEL = "nemotron-3-5-asr-0-6b"
#: Maximum retake attempts per failing segment (beyond the original take).
MAX_RETAKE_ATTEMPTS = 3


@dataclass(frozen=True)
class RetakeAttempt:
    """One synthesis attempt for a failing segment (index 1 = first retake)."""

    index: int
    spoken: str
    ok: bool
    differences: int
    match_ratio: float
    heard: str
    kept: bool
    wav_path: Path | None


@dataclass(frozen=True)
class SegmentWordCheck:
    """Word-check outcome for one segment."""

    id: str
    #: pass | warn | fail (warn = differences reviewed as benign, e.g. heard_as)
    status: str
    ok: bool
    #: Words the recogniser heard for the kept audio.
    heard: str
    differences: list[WordDiff]
    second_opinion: SecondOpinion | None
    attempts: list[RetakeAttempt]
    #: Plain sentences describing a failure (empty when not failing).
    failures: list[str]


@dataclass(frozen=True)
class SegmentNarration:
    id: str
    written: str
    spoken: str
    expansion: SpokenExpansion | None
    wav_path: Path
    start_sample: int
    end_sample: int
    start_s: float
    end_s: float
    pause_after_ms: int
    check: SegmentWordCheck


@dataclass(frozen=True)
class NarrationResult:
    joined_path: Path
    sample_rate: int
    duration_s: float
    segments: list[SegmentNarration]
    #: pass | warn | fail over all segments.
    status: str
    failed_segment_ids: list[str]


class _Record:
    """Mutable working record for one segment during narration."""

    def __init__(
        self, segment, spoken: str, expansion: SpokenExpansion | None, profile: VoiceProfile
    ) -> None:
        self.segment = segment
        self.spoken = spoken
        self.expansion = expansion
        self.profile = profile
        self.pcm: np.ndarray | None = None
        self.wav_path: Path | None = None
        self.heard = ""
        self.report: VerificationReport | None = None
        self.opinion: SecondOpinion | None = None
        self.attempts: list[RetakeAttempt] = []
        self.status = STATUS_PASS

    @property
    def differences(self) -> list[WordDiff]:
        if self.report is None:
            return []
        return self.report.omitted + self.report.added + self.report.substituted

    def check(self) -> SegmentWordCheck:
        failures: list[str] = []
        if self.status == STATUS_FAIL:
            failures.append(
                f"segment '{self.segment.id}': the recogniser heard {self.heard!r} "
                "instead of the script"
            )
            failures.extend(diff.describe() for diff in self.differences)
            if self.attempts:
                failures.append(
                    f"after {len(self.attempts)} retake attempt(s) the segment "
                    "still does not match the script"
                )
        return SegmentWordCheck(
            id=self.segment.id,
            status=self.status,
            ok=bool(self.report is not None and self.report.ok),
            heard=self.heard,
            differences=self.differences,
            second_opinion=self.opinion,
            attempts=self.attempts,
            failures=failures,
        )


async def _transcribe_text(client: InferenceClient, wav_path: Path, model: str) -> str:
    raw = await client.transcriptions(model=model, file_path=str(wav_path), response_format="json")
    return str(raw.get("text", "")) if isinstance(raw, dict) else ""


async def _transcribe_words(client: InferenceClient, wav_path: Path, model: str) -> list[AsrWord]:
    raw = await client.transcriptions(
        model=model,
        file_path=str(wav_path),
        response_format="verbose_json",
        word_times=True,
    )
    if not isinstance(raw, dict):
        return []
    return parse_transcription(raw, model).words


def _expand(segment, glossary: Glossary | None) -> tuple[str, SpokenExpansion | None]:
    if glossary is None:
        return segment.written, None
    expansion = glossary.expand(segment.written)
    return expansion.spoken_text, expansion


async def _word_check(
    rec: _Record,
    client: InferenceClient,
    glossary: Glossary | None,
    check_model: str,
    word_model: str,
) -> None:
    """Verify one segment; re-check every difference with the second recogniser."""
    assert rec.wav_path is not None
    rec.heard = await _transcribe_text(client, rec.wav_path, check_model)
    rec.report = verify(rec.spoken, rec.heard)
    if rec.report.ok:
        rec.status = STATUS_PASS
        return
    diffs = rec.differences
    try:
        second_model = other_recogniser(check_model)
    except ValueError:
        second_model = None
    if second_model is None:
        # No configured pair: differences stay unreviewed; fatal ones fail.
        rec.status = STATUS_FAIL if any(is_fatal(diff) for diff in diffs) else STATUS_WARN
        return
    words = await _transcribe_words(client, rec.wav_path, word_model)
    rec.opinion = await resolve_differences(
        client,
        rec.wav_path,
        rec.spoken,
        rec.report,
        first_model=check_model,
        second_model=second_model,
        timing_words=words or None,
        glossary=glossary,
    )
    rec.status = (
        rec.opinion.status
        if rec.opinion.status in (STATUS_WARN, STATUS_FAIL)
        else (STATUS_FAIL if any(is_fatal(diff) for diff in diffs) else STATUS_WARN)
    )


async def _retake(
    rec: _Record,
    client: InferenceClient,
    out_dir: Path,
    check_model: str,
    max_retakes: int,
) -> None:
    """Re-synthesize a failing segment; keep the best attempt, stop on a pass."""
    assert rec.wav_path is not None and rec.report is not None
    original = RetakeAttempt(
        index=0,
        spoken=rec.spoken,
        ok=rec.report.ok,
        differences=_diff_count(rec.report),
        match_ratio=round(rec.report.match_ratio, 4),
        heard=rec.heard,
        kept=False,
        wav_path=rec.wav_path,
    )
    rec.attempts.append(original)
    best_score = (original.ok, -original.differences, original.match_ratio)
    best_pcm, best_heard, best_report = rec.pcm, rec.heard, rec.report
    best_attempt: RetakeAttempt | None = original
    for attempt_index in range(1, max_retakes + 1):
        text, profile = _retake_delivery(rec.spoken, rec.profile, attempt_index)
        pcm, _elapsed = await synthesize_text(client, text, profile)
        wav_path = out_dir / f"segment-{rec.segment.id}-retake-{attempt_index}.wav"
        await write_atomic_wav_async(wav_path, pcm, rec.profile.sample_rate)
        heard = await _transcribe_text(client, wav_path, check_model)
        report = verify(rec.spoken, heard)
        attempt = RetakeAttempt(
            index=attempt_index,
            spoken=rec.spoken,
            ok=report.ok,
            differences=_diff_count(report),
            match_ratio=round(report.match_ratio, 4),
            heard=heard,
            kept=False,
            wav_path=wav_path,
        )
        rec.attempts.append(attempt)
        score = (attempt.ok, -attempt.differences, attempt.match_ratio)
        if score > best_score:
            best_score, best_pcm, best_heard, best_report = score, pcm, heard, report
            best_attempt = attempt
        if report.ok:
            break  # a passing take ends the retakes for this segment
    rec.attempts = [
        dataclasses.replace(attempt, kept=attempt is best_attempt) for attempt in rec.attempts
    ]
    rec.pcm, rec.heard, rec.report = best_pcm, best_heard, best_report
    rec.status = STATUS_PASS if (best_report is not None and best_report.ok) else STATUS_FAIL


#: How each retake is said differently: the same words, so the script and captions stay as they are.
#: The voice gives the same sound for the same text, so a retake of the identical text is wasted.
_RETAKE_DELIVERIES = ((0.9, False), (1.0, True), (0.85, True))


def _retake_delivery(
    spoken: str, profile: VoiceProfile, attempt_index: int
) -> tuple[str, VoiceProfile]:
    """Attempt 1 slower, 2 with a short pause before each name, 3 slower with pauses.

    Seen on 2026-12-17: "Doesn't Engram's" was run together into "Doesn't Graham's" four times.
    """
    speed, pauses = _RETAKE_DELIVERIES[(attempt_index - 1) % len(_RETAKE_DELIVERIES)]
    text = re.sub(r"(?<=[a-z'’]) (?=[A-Z])", ", ", spoken) if pauses else spoken
    return text, dataclasses.replace(profile, speed=profile.speed * speed)


def _diff_count(report: VerificationReport) -> int:
    return len(report.omitted) + len(report.added) + len(report.substituted)


async def _assemble(records: list[_Record], out: Path, rate: int) -> NarrationResult:
    """Join the segment PCM with the script pauses and build the result."""
    joined_parts: list[np.ndarray] = []
    for index, rec in enumerate(records):
        assert rec.pcm is not None
        joined_parts.append(rec.pcm)
        if index < len(records) - 1:
            pause = max(0, int(round(rec.segment.pause_after_ms / 1000 * rate)))
            joined_parts.append(np.zeros(pause, dtype="<i2"))
    joined = np.concatenate(joined_parts) if joined_parts else np.zeros(0, dtype="<i2")
    joined_path = out / "narration.wav"
    await write_atomic_wav_async(joined_path, joined, rate)

    segments: list[SegmentNarration] = []
    cursor = 0
    for index, rec in enumerate(records):
        assert rec.pcm is not None and rec.wav_path is not None
        start = cursor
        end = cursor + len(rec.pcm)
        segments.append(
            SegmentNarration(
                id=rec.segment.id,
                written=rec.segment.written,
                spoken=rec.spoken,
                expansion=rec.expansion,
                wav_path=rec.wav_path,
                start_sample=start,
                end_sample=end,
                start_s=start / rate,
                end_s=end / rate,
                pause_after_ms=rec.segment.pause_after_ms,
                check=rec.check(),
            )
        )
        cursor = end
        if index < len(records) - 1:
            cursor += max(0, int(round(rec.segment.pause_after_ms / 1000 * rate)))

    statuses = [rec.status for rec in records]
    status = (
        STATUS_FAIL
        if STATUS_FAIL in statuses
        else (STATUS_WARN if STATUS_WARN in statuses else STATUS_PASS)
    )
    failed = [rec.segment.id for rec in records if rec.status == STATUS_FAIL]
    return NarrationResult(
        joined_path=joined_path,
        sample_rate=rate,
        duration_s=len(joined) / rate,
        segments=segments,
        status=status,
        failed_segment_ids=failed,
    )


async def narrate(
    script: Script,
    client: InferenceClient,
    *,
    glossary: Glossary | None = None,
    out_dir: str | Path,
    check_model: str = DEFAULT_CHECK_MODEL,
    word_model: str = WORD_TIMES_MODEL,
    max_retakes: int = MAX_RETAKE_ATTEMPTS,
) -> NarrationResult:
    """Synthesize, verify, re-check and retake; return the joined narration."""
    errors = validate_script(script)
    if errors:
        raise ScriptValidationError(errors)
    glossary = glossary if glossary is not None else load_default_glossary()
    profile = VoiceProfile(
        model=script.voice.model,
        voice=script.voice.voice,
        sample_rate=script.voice.sample_rate,
        speed=script.voice.speed,
    )
    out = Path(out_dir)
    await asyncio.to_thread(out.mkdir, parents=True, exist_ok=True)
    rate = profile.sample_rate

    records: list[_Record] = []
    for segment in script.segments:
        spoken, expansion = _expand(segment, glossary)
        rec = _Record(segment, spoken, expansion, profile)
        pcm, _elapsed = await synthesize_text(client, spoken, profile)
        rec.pcm = pcm
        rec.wav_path = out / f"segment-{segment.id}.wav"
        await write_atomic_wav_async(rec.wav_path, pcm, rate)
        records.append(rec)

    for rec in records:
        await _word_check(rec, client, glossary, check_model, word_model)
    for rec in records:
        if rec.status == STATUS_FAIL and max_retakes > 0:
            await _retake(rec, client, out, check_model, max_retakes)

    return await _assemble(records, out, rate)


async def renarrate_reworded(
    script: Script,
    previous: NarrationResult,
    client: InferenceClient,
    *,
    glossary: Glossary | None = None,
    out_dir: str | Path,
    check_model: str = DEFAULT_CHECK_MODEL,
    word_model: str = WORD_TIMES_MODEL,
    max_retakes: int = MAX_RETAKE_ATTEMPTS,
) -> NarrationResult:
    """Re-record only the segments whose written text changed since ``previous``.

    After a failed narration, the failing sentences are reworded (once) and
    their new text is synthesized, word-checked and retaken exactly like
    ``narrate`` does. Every segment whose written text is unchanged keeps its
    exact previous audio and check result - no speech request is made for it -
    and the joined WAV is rebuilt with the same pauses. A segment that is
    still failing keeps its failure, so the caller can fail the video.
    """
    errors = validate_script(script)
    if errors:
        raise ScriptValidationError(errors)
    glossary = glossary if glossary is not None else load_default_glossary()
    profile = VoiceProfile(
        model=script.voice.model,
        voice=script.voice.voice,
        sample_rate=script.voice.sample_rate,
        speed=script.voice.speed,
    )
    rate = profile.sample_rate
    out = Path(out_dir)
    await asyncio.to_thread(out.mkdir, parents=True, exist_ok=True)
    previous_by_id = {segment.id: segment for segment in previous.segments}

    records: list[_Record] = []
    changed: list[_Record] = []
    for segment in script.segments:
        spoken, expansion = _expand(segment, glossary)
        old = previous_by_id.get(segment.id)
        if old is not None and old.written == segment.written:
            # Unchanged sentence: keep the exact previous take and its check.
            pcm = await asyncio.to_thread(audio.decode_pcm, old.wav_path, rate)
            rec = _Record(segment, spoken, expansion, profile)
            rec.pcm = pcm
            rec.wav_path = old.wav_path
            rec.heard = old.check.heard
            rec.status = old.check.status
            records.append(rec)
            continue
        rec = _Record(segment, spoken, expansion, profile)
        pcm, _elapsed = await synthesize_text(client, spoken, profile)
        rec.pcm = pcm
        rec.wav_path = out / f"segment-{segment.id}.wav"
        await write_atomic_wav_async(rec.wav_path, pcm, rate)
        records.append(rec)
        changed.append(rec)

    for rec in changed:
        await _word_check(rec, client, glossary, check_model, word_model)
    for rec in changed:
        if rec.status == STATUS_FAIL and max_retakes > 0:
            await _retake(rec, client, out, check_model, max_retakes)

    return await _assemble(records, out, rate)
