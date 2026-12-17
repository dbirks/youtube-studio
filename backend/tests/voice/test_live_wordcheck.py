"""Live word check and caption timing (marker: live).

Real synthesis, no cached audio: every run synthesizes fresh.

- test_live_6_sentence_start_timing: 10 sentences x 4 Kokoro voices (40
  sentences). Per-segment alignment within known sample ranges + energy-onset
  snapping; recogniser lateness measured per voice and corrected only when
  consistent across all 4. Goal: sentence-start error median < 0.08 s, worst
  < 0.2 s; captions never late, at most 0.15 s early.
- test_live_7_second_opinion: a dropped "not" in real audio must come back
  confirmed -> fail; a clean script must not fail.
"""

from __future__ import annotations

import json
from statistics import median

import pytest

from studio.voice import audio as voice_audio
from studio.voice.align import (
    SegmentSpan,
    align,
    align_segments,
    measure_recogniser_lag,
    project_to_written,
)
from studio.voice.asr import transcribe
from studio.voice.captions import (
    build_cues,
    check_onset_timing,
    enforce_onset_policy,
    validate_cues,
)
from studio.voice.second_opinion import resolve_differences
from studio.voice.tts import ScriptSegment, VoiceProfile, global_written_spans, synthesize
from studio.voice.verify import verify

pytestmark = pytest.mark.live

RATE = 24000
WORD_TIMES_MODEL = "nemotron-3-5-asr-0-6b"
WORD_CHECK_MODEL = "qwen3-asr-1-7b"
VOICES = ["af_heart", "af_bella", "bf_emma", "af_aoede"]  # 4 Kokoro voices

SENTENCES = [
    "Large language models remember a lot of text.",
    "One way to remember is a compact table of weights.",
    "The model reads recent words and predicts the next one.",
    "Attention does not need to recompute old tokens.",
    "Quantization makes the model smaller and faster.",
    "A checkpoint can cover a very long context.",
    "Every position still runs through the same layers.",
    "The cache keeps generation cheap and steady.",
    "We measure speed in tokens per second.",
    "The numbers matter as much as the words.",
]


def _segments() -> list[ScriptSegment]:
    return [ScriptSegment(id=f"sent-{i}", written=text) for i, text in enumerate(SENTENCES)]


async def _measure_voice(client, out_dir, voice: str) -> dict:
    segments = _segments()
    profile = VoiceProfile(model="kokoro-82m", voice=voice)
    result = await synthesize(client, segments, profile, out_dir=out_dir / "timing" / voice)
    spans = [SegmentSpan(seg.id, seg.start_s, seg.end_s) for seg in result.segments]
    pcm = voice_audio.decode_pcm(result.joined_path, RATE)
    onsets = voice_audio.energy_onsets(pcm, RATE)
    # Per-segment speech-start estimates: robust against soft starts that the
    # edge-crossing energy_onsets detector misses.
    estimates = [voice_audio.energy_start_estimate(pcm, RATE, span.start_s) for span in spans]
    snap_onsets = [est for est in estimates if est is not None]
    word_result = await transcribe(
        client, result.joined_path, model=WORD_TIMES_MODEL, word_times=True
    )
    expected_full = " ".join(s.written for s in segments)

    # Baseline: whole-text alignment (the old behaviour), for comparison.
    old = align(expected_full, word_result.words, duration_s=result.duration_s)
    cursor = 0
    old_errors: list[float] = []
    for seg, est in zip(segments, estimates, strict=True):
        count = len(align(seg.written, [], duration_s=0.0).words)
        word = old.words[cursor] if cursor < len(old.words) else None
        if word is not None and est is not None:
            old_errors.append(abs(word.start_s - est))
        cursor += count

    # New: per-segment alignment + onset snapping.
    new = align_segments(
        [(s.written, span) for s, span in zip(segments, spans, strict=True)],
        word_result.words,
        duration_s=result.duration_s,
        onsets=snap_onsets,
    )
    errors: list[float] = []
    missed: list[str] = []
    for seg, est, first_index in zip(segments, estimates, new.first_word_indices, strict=True):
        word = new.words[first_index] if first_index < len(new.words) else None
        if word is None or est is None:
            missed.append(seg.id)
            continue
        errors.append(abs(word.start_s - est))

    lags = measure_recogniser_lag(new, onsets)
    return {
        "voice": voice,
        "audio": str(result.joined_path.resolve()),
        "duration_s": round(result.duration_s, 2),
        "baseline_old_align_errors_s": [round(e, 3) for e in old_errors],
        "baseline_median_s": round(median(old_errors), 3) if old_errors else None,
        "baseline_worst_s": round(max(old_errors), 3) if old_errors else None,
        "snapped_errors_s": [round(e, 3) for e in errors],
        "missed_segments": missed,
        "lags_s": [round(x, 3) for x in lags],
        "lag_median_s": round(median(lags), 3) if lags else None,
        "_alignment": new,
        "_asr_words": word_result.words,
        "_onsets": sorted(set(snap_onsets + onsets)),
        "_result": result,
    }


async def test_live_6_sentence_start_timing(inference_client, out_dir):
    wc_dir = out_dir / "wordcheck"
    wc_dir.mkdir(parents=True, exist_ok=True)
    per_voice = []
    for voice in VOICES:
        per_voice.append(await _measure_voice(inference_client, wc_dir, voice))

    # Recogniser lateness consistency across the 4 voices.
    medians = [v["lag_median_s"] for v in per_voice if v["lag_median_s"] is not None]
    consistent = (
        bool(medians)
        and all(0.0 <= m <= 0.4 for m in medians)
        and (max(medians) - min(medians) <= 0.15)
    )
    correction = 0.0
    if consistent:
        all_lags = [lag for v in per_voice for lag in v["lags_s"]]
        correction = max(0.0, median(all_lags)) if all_lags else 0.0

    # Re-align with the correction and check caption timing.
    caption_late = 0
    caption_too_early = 0
    caption_no_onset = 0
    caption_post_late = 0
    caption_post_early = 0
    corrected_nonfirst_errors: list[float] = []
    for record in per_voice:
        segments = _segments()
        spans = [SegmentSpan(seg.id, seg.start_s, seg.end_s) for seg in record["_result"].segments]
        corrected = align_segments(
            [(s.written, span) for s, span in zip(segments, spans, strict=True)],
            record["_asr_words"],
            duration_s=record["_result"].duration_s,
            onsets=record["_onsets"],
            lag_correction_s=correction,
        )
        firsts = set(corrected.first_word_indices)
        onsets = record["_onsets"]
        for index, word in enumerate(corrected.words):
            if word.matched and index not in firsts:
                onset = voice_audio.nearest_onset(onsets, word.start_s, window_s=0.25)
                if onset is not None:
                    corrected_nonfirst_errors.append(abs(word.start_s - onset))
        spans_out = global_written_spans(record["_result"])
        projected = project_to_written(corrected, spans_out)
        cues = build_cues(projected, audio_end_s=record["_result"].duration_s)
        violations = check_onset_timing(cues, onsets)
        for violation in violations:
            if "late" in violation:
                caption_late += 1
            elif "too early" in violation:
                caption_too_early += 1
            else:
                caption_no_onset += 1
        record["caption_violations_raw"] = violations
        # Policy: pull late cues back to the audible local onset, cap
        # earliness at 0.15 s, then re-check against the SAME references the
        # policy used (computed around the original aligned starts).
        pcm = voice_audio.decode_pcm(record["_result"].joined_path, RATE)
        refs = [voice_audio.local_onset_estimate(pcm, RATE, cue.start_s) for cue in cues]
        policy_cues = enforce_onset_policy(cues, pcm, RATE)
        cue_violations = validate_cues(policy_cues, audio_duration_s=record["_result"].duration_s)
        for pol, ref in zip(policy_cues, refs, strict=True):
            if ref is None:
                continue
            if pol.start_s > ref + 1e-9:
                caption_post_late += 1
            elif ref - pol.start_s > 0.15 + 1e-9:
                caption_post_early += 1
        record["caption_cue_violations_after_policy"] = cue_violations

    all_errors = [e for v in per_voice for e in v["snapped_errors_s"]]
    baseline_errors = [e for v in per_voice for e in v["baseline_old_align_errors_s"]]
    payload = {
        "sentences_per_voice": len(SENTENCES),
        "voices": VOICES,
        "total_sentences_measured": len(all_errors),
        "goal": "median < 0.08 s, worst < 0.2 s (energy onset as proxy truth)",
        "snapped": {
            "median_s": round(median(all_errors), 3) if all_errors else None,
            "worst_s": round(max(all_errors), 3) if all_errors else None,
        },
        "baseline_old_align": {
            "median_s": round(median(baseline_errors), 3) if baseline_errors else None,
            "worst_s": round(max(baseline_errors), 3) if baseline_errors else None,
        },
        "lag_consistent_across_voices": consistent,
        "lag_medians_s": {v["voice"]: v["lag_median_s"] for v in per_voice},
        "lag_correction_s": round(correction, 3),
        "corrected_nonfirst_mean_error_s": (
            round(sum(corrected_nonfirst_errors) / len(corrected_nonfirst_errors), 3)
            if corrected_nonfirst_errors
            else None
        ),
        "captions": {
            "raw_late_violations": caption_late,
            "raw_too_early_violations": caption_too_early,
            "raw_no_onset_violations": caption_no_onset,
            "after_policy_late_violations": caption_post_late,
            "after_policy_too_early_violations": caption_post_early,
            "policy": "at most 0.15 s early, never late (enforce_onset_policy)",
        },
        "per_voice": [
            {k: v for k, v in record.items() if not k.startswith("_")} for record in per_voice
        ],
    }
    (wc_dir / "timing.json").write_text(json.dumps(payload, indent=1))
    print("\ntiming:", json.dumps({k: v for k, v in payload.items() if k != "per_voice"}, indent=1))

    assert len(all_errors) >= 40, "need at least 40 measured sentences"
    assert median(all_errors) < 0.08, f"sentence start median {median(all_errors):.3f}s >= 0.08s"
    assert max(all_errors) < 0.2, f"sentence start worst {max(all_errors):.3f}s >= 0.2s"
    assert caption_post_late == 0, f"captions appeared late after policy: {caption_post_late}"


async def test_live_7_second_opinion(inference_client, out_dir):
    wc_dir = out_dir / "wordcheck"
    wc_dir.mkdir(parents=True, exist_ok=True)
    profile = VoiceProfile(model="kokoro-82m", voice="af_heart")
    payload: dict = {}

    # Scenario A: clean script, nothing dropped -> must not fail.
    clean_expected = "The model stores keys in a small table."
    clean = await synthesize(
        inference_client,
        [ScriptSegment(id="clean", written=clean_expected)],
        profile,
        out_dir=wc_dir / "second-clean",
    )
    clean_text = await _asr_text(inference_client, clean.joined_path, WORD_CHECK_MODEL)
    clean_report = verify(clean_expected, clean_text)
    clean_opinion = await resolve_differences(
        inference_client,
        clean.joined_path,
        clean_expected,
        clean_report,
        first_model=WORD_CHECK_MODEL,
    )
    payload["clean"] = {
        "asr_text": clean_text,
        "diffs": [
            d.describe()
            for d in clean_report.omitted + clean_report.added + clean_report.substituted
        ],
        "status": clean_opinion.status,
    }
    assert clean_opinion.status != "fail", payload["clean"]

    # Scenario B: real dropped "not" in the audio -> confirmed -> fail.
    expected_spoken = "Attention does not need to recompute old tokens."
    spoken_without_not = "Attention does need to recompute old tokens."
    dropped = await synthesize(
        inference_client,
        [ScriptSegment(id="dropped", written=spoken_without_not)],
        profile,
        out_dir=wc_dir / "second-dropped-not",
    )
    dropped_text = await _asr_text(inference_client, dropped.joined_path, WORD_CHECK_MODEL)
    dropped_report = verify(expected_spoken, dropped_text)
    timing = await transcribe(
        inference_client, dropped.joined_path, model=WORD_TIMES_MODEL, word_times=True
    )
    opinion = await resolve_differences(
        inference_client,
        dropped.joined_path,
        expected_spoken,
        dropped_report,
        first_model=WORD_CHECK_MODEL,
        timing_words=timing.words,
    )
    payload["dropped_not"] = {
        "expected": expected_spoken,
        "spoken": spoken_without_not,
        "asr_text": dropped_text,
        "verify_ok": dropped_report.ok,
        "opinion": opinion.to_dict(),
    }
    (wc_dir / "second-opinion.json").write_text(json.dumps(payload, indent=1))
    print("\nsecond opinion:", json.dumps(payload, indent=1))

    assert not dropped_report.ok, "the dropped 'not' must be caught by verify"
    assert any(d.expected_canonical == "not" for d in dropped_report.omitted)
    assert opinion.status == "fail", "a confirmed dropped negation must fail"
    assert all(d.status == "confirmed" for d in opinion.differences if d.fatal)


async def _asr_text(client, path, model: str) -> str:
    raw = await client.transcriptions(model=model, file_path=str(path), response_format="json")
    return str(raw.get("text", "")) if isinstance(raw, dict) else ""
