"""Keep unchanged segment audio in a revision; re-record only edited segments.

The previous revision's creative manifest stores each segment WAV
content-addressed (artifact kind ``segment_audio``). An edited script reuses
those exact WAVs for lines whose id, written text, and spoken expansion are
unchanged (no speech request is made for them), synthesizes and word-checks the
changed lines, and joins everything with the same pauses the media pipeline
uses. ``time()`` then aligns the joined audio and derives cues/markers.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import numpy as np

from studio.production.creative.db import copy_artifact_to_workdir
from studio.production.media.atomicio import write_atomic_wav_async
from studio.production.media.narration import (
    DEFAULT_CHECK_MODEL,
    MAX_RETAKE_ATTEMPTS,
    WORD_TIMES_MODEL,
    NarrationResult,
    SegmentNarration,
    SegmentWordCheck,
    _Record,
    _retake,
    _word_check,
)
from studio.production.media.script import Script, ScriptValidationError, validate_script
from studio.voice import audio
from studio.voice.client import InferenceClient
from studio.voice.glossary import Glossary, SpokenExpansion, load_default_glossary
from studio.voice.tts import VoiceProfile, synthesize_text


def _spoken_expansion(segment, glossary: Glossary) -> tuple[str, SpokenExpansion]:
    expansion = glossary.expand(segment.written)
    return expansion.spoken_text, expansion


def _old_record_is_reusable(old: dict, *, segment, spoken: str) -> bool:
    return (
        str(old.get("id")) == segment.id
        and str(old.get("written")) == segment.written
        and str(old.get("spoken")) == spoken
        and old.get("check_status") != "fail"
        and bool(old.get("rel_path"))
    )


def serialize_narration(narration: NarrationResult, script: Script) -> list[dict[str, object]]:
    """Segment records for the manifest (wav paths and check status)."""
    by_id = {segment.id: segment for segment in script.segments}
    rows: list[dict[str, object]] = []
    for segment in narration.segments:
        script_segment = by_id[segment.id]
        rows.append(
            {
                "id": segment.id,
                "written": segment.written,
                "spoken": segment.spoken,
                "wav_path": str(segment.wav_path),
                "check_status": segment.check.status,
                "check_ok": segment.check.ok,
                "heard": segment.check.heard,
                "failures": list(segment.check.failures),
                "pause_after_ms": script_segment.pause_after_ms,
            }
        )
    return rows


async def selective_narrate(
    script: Script,
    client: InferenceClient,
    *,
    glossary: Glossary | None = None,
    out_dir: str | Path,
    old_manifest: dict | None = None,
    media_dir: str | Path | None = None,
    check_model: str = DEFAULT_CHECK_MODEL,
    word_model: str = WORD_TIMES_MODEL,
    max_retakes: int = MAX_RETAKE_ATTEMPTS,
) -> NarrationResult:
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
    old_segments = {
        str(record["id"]): dict(record)
        for record in ((old_manifest or {}).get("segments") or [])
        if isinstance(record, dict) and record.get("id")
    }

    records: list[_Record] = []
    reused: dict[str, dict[str, Any]] = {}
    for segment in script.segments:
        spoken, expansion = _spoken_expansion(segment, glossary)
        old = old_segments.get(segment.id)
        if old is not None and _old_record_is_reusable(old, segment=segment, spoken=spoken):
            resolved = copy_artifact_to_workdir(
                Path(media_dir or ""), str(old["rel_path"]), out / f"segment-{segment.id}.wav"
            )
            pcm = await asyncio.to_thread(audio.decode_pcm, resolved, rate)
            check = SegmentWordCheck(
                id=segment.id,
                status=str(old.get("check_status", "pass")),
                ok=bool(old.get("check_ok", True)),
                heard=str(old.get("heard", "")),
                differences=[],
                second_opinion=None,
                attempts=[],
                failures=[],
            )
            rec = _Record(segment, spoken, expansion, profile)
            rec.pcm = pcm
            rec.wav_path = resolved
            rec.heard = check.heard
            rec.status = check.status
            reused[segment.id] = {"record": rec, "check": check}
            records.append(rec)
            continue

        rec = _Record(segment, spoken, expansion, profile)
        pcm, _elapsed = await synthesize_text(client, spoken, profile)
        rec.pcm = pcm
        rec.wav_path = out / f"segment-{segment.id}.wav"
        await write_atomic_wav_async(rec.wav_path, pcm, rate)
        records.append(rec)

    for rec in records:
        if rec.segment.id in reused:
            continue
        await _word_check(rec, client, glossary, check_model, word_model)
    for rec in records:
        if rec.segment.id in reused:
            continue
        if rec.status == "fail" and max_retakes > 0:
            await _retake(rec, client, out, check_model, max_retakes)

        # _retake may have replaced rec fields; refresh the record view.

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
        if rec.segment.id in reused:
            check = reused[rec.segment.id]["check"]
        else:
            check = rec.check()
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
                check=check,
            )
        )
        cursor = end
        if index < len(records) - 1:
            cursor += max(0, int(round(rec.segment.pause_after_ms / 1000 * rate)))

    statuses = [segment.check.status for segment in segments]
    status = "fail" if "fail" in statuses else ("warn" if "warn" in statuses else "pass")
    failed = [segment.id for segment in segments if segment.check.status == "fail"]
    return NarrationResult(
        joined_path=joined_path,
        sample_rate=rate,
        duration_s=len(joined) / rate,
        segments=segments,
        status=status,
        failed_segment_ids=failed,
    )
