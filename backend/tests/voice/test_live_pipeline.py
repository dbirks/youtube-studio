"""Live experiments against the real inference endpoint (marker: live).

Pipeline stages cache their results under ``backend/out/voice`` so a rerun
resumes instead of repeating expensive calls:

1. ``sweep-raw.json``   - every voice on the term-heavy sentence (stage 1)
2. ``ranking.json``     - voices ranked by ASR legibility of that sentence
3. ``fixture/``         - the ~60 s script in the best 4 voices + captions
4. ``fixture-measurements.json`` - durations, WPM, mismatches, timings
5. ``alignment.json``   - coverage, largest gap, word-start vs energy-onset error

Naturalness is NOT judged anywhere: these tests cannot listen. Ranking uses
ASR legibility (an objective proxy relevant to the verification pipeline),
and the research notes say so explicitly.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from studio.voice.tts import ScriptSegment, VoiceProfile, synthesize

pytestmark = pytest.mark.live

#: Kokoro-82M English voices (hexgrad/Kokoro-82M VOICES.md, retrieved 2026-12-16:
#: 11 American F, 9 American M, 4 British F, 4 British M). The remaining 26
#: published voices are for non-English languages and are not swept for
#: English narration.
KOKORO_ENGLISH_VOICES = [
    "af_alloy",
    "af_aoede",
    "af_bella",
    "af_heart",
    "af_jessica",
    "af_kore",
    "af_nicole",
    "af_nova",
    "af_river",
    "af_sarah",
    "af_sky",
    "am_adam",
    "am_echo",
    "am_eric",
    "am_fenrir",
    "am_liam",
    "am_michael",
    "am_onyx",
    "am_puck",
    "am_santa",
    "bf_alice",
    "bf_emma",
    "bf_isabella",
    "bf_lily",
    "bm_daniel",
    "bm_fable",
    "bm_george",
    "bm_lewis",
]

#: phonon-31m voices on the development endpoint (listed by the server's
#: 400 error for an unknown voice; there is no /audio/voices route there).
PHONON_VOICES = [
    "Alfie",
    "Azgorath",
    "Bryony",
    "Captain Silas Blackwater",
    "Delia",
    "Easton",
    "Edwin",
    "Elodie-Rose",
    "Everly",
    "Fairy Godmother",
    "Fennick the Young Elf",
    "Freya",
    "Grub the Ogre",
    "Hadley",
    "Harper",
    "Hugh",
    "Imogen",
    "Juniper",
    "Lottie",
    "Maeve",
    "Master Aldric",
    "Micah",
    "Miles",
    "Morwenna of the Deep",
    "Old Mortlake",
    "Pippa",
    "Preston",
    "Russell",
    "Sir Bramwell",
    "Spencer",
    "Teddy",
    "The Snow Queen",
    "The Thing Under the Stairs",
    "Toby",
    "Trevor",
    "Vyrmathrax the Ancient",
    "Zoey",
    "default",
]

TERMS = [
    "ple",
    "n-gram",
    "ngram",
    "engram",
    "gemma",
    "3n",
    "qwen",
    "deepseek",
    "kv",
    "cache",
    "fp8",
    "int4",
    "2.5",
    "gb",
    "262144",
    "softmax",
    "perlayer",
    "embeddings",
]


def _safe_name(voice: str) -> str:
    return voice.replace(" ", "_").replace("/", "-")


async def _load_sweep(out_dir: Path) -> list[dict]:
    cache = out_dir / "sweep-raw.json"
    if cache.exists():
        return json.loads(cache.read_text())
    return []


async def test_live_1_voice_sweep(inference_client, out_dir, sweep_sentence, fixture_glossary):
    """Every English Kokoro voice and every phonon voice on one sentence."""
    written, spoken = sweep_sentence
    cache = out_dir / "sweep-raw.json"
    results = await _load_sweep(out_dir)
    done = {(r["model"], r["voice"]) for r in results}
    sweep_dir = out_dir / "sweep"
    sweep_dir.mkdir(exist_ok=True)

    targets = [("kokoro-82m", voice) for voice in KOKORO_ENGLISH_VOICES] + [
        ("phonon-31m", voice) for voice in PHONON_VOICES
    ]
    failures = []
    for model, voice in targets:
        if (model, voice) in done:
            continue
        profile = VoiceProfile(model=model, voice=voice)
        started = time.perf_counter()
        try:
            result = await synthesize(
                inference_client,
                [ScriptSegment(id="sweep", written=written)],
                profile,
                glossary=fixture_glossary,
                out_dir=sweep_dir / _safe_name(voice),
            )
        except Exception as exc:  # record and continue: a sweep must not die early
            failures.append((model, voice, str(exc)[:200]))
            results.append({"model": model, "voice": voice, "ok": False, "error": str(exc)[:200]})
            continue
        elapsed = time.perf_counter() - started
        segment = result.segments[0]
        wav_path = result.segment_paths[0]
        results.append(
            {
                "model": model,
                "voice": voice,
                "ok": True,
                "generated_s": round(elapsed, 2),
                "duration_s": round(segment.end_s - segment.start_s, 3),
                "spoken": spoken,
                "wav": str(wav_path.resolve()),
            }
        )
        cache.write_text(json.dumps(results, indent=1))  # resume-friendly
    cache.write_text(json.dumps(results, indent=1))
    ok = [r for r in results if r["ok"]]
    print(
        f"\nSweep: {len(ok)}/{len(targets)} voices generated; "
        f"failures: {failures if failures else 'none'}"
    )
    assert len(ok) >= len(targets) - 3, f"too many voice failures: {failures}"


#: Published Kokoro-82M overall grades (hexgrad/Kokoro-82M VOICES.md,
#: retrieved 2026-12-16). Used only to order voices that are equally legible
#: to ASR; lower rank = better published quality. Phonon voices have no
#: published grades and are not ordered by them.
KOKORO_GRADES = {
    "af_heart": 0,
    "af_bella": 1,
    "af_nicole": 3,
    "bf_emma": 3,
    "af_alloy": 5,
    "af_aoede": 4,
    "af_jessica": 8,
    "af_kore": 4,
    "af_sarah": 4,
    "af_sky": 6,
    "af_river": 8,
    "af_nova": 5,
    "am_adam": 10,
    "am_echo": 8,
    "am_eric": 8,
    "am_fenrir": 4,
    "am_liam": 8,
    "am_michael": 8,
    "am_onyx": 8,
    "am_puck": 8,
    "am_santa": 9,
    "bf_alice": 8,
    "bf_isabella": 8,
    "bf_lily": 8,
    "bm_daniel": 8,
    "bm_fable": 5,
    "bm_george": 5,
    "bm_lewis": 7,
}


async def test_live_2_rank_by_asr_legibility(inference_client, out_dir, sweep_sentence):
    """Rank sweep voices by how accurately Qwen ASR transcribes the sentence.

    This measures legibility for the verification pipeline, not naturalness.
    45 of 66 voices were perfectly legible on this short sentence, so legibility
    alone cannot pick the final four; the ``best4`` selection therefore takes
    the three best *published-grade* Kokoro voices among the legible ones
    (ties by measured generation time) plus the best measured phonon voice.
    The full measured table stays in ranking.json for David's own listening.
    """
    from studio.voice.verify import verify

    _, spoken = sweep_sentence
    results = [r for r in await _load_sweep(out_dir) if r["ok"]]
    assert results, "run test_live_1_voice_sweep first"
    ranked = []
    for record in results:
        raw = await inference_client.transcriptions(
            model="qwen3-asr-1-7b",
            file_path=record["wav"],
            response_format="json",
        )
        asr_text = raw.get("text", "") if isinstance(raw, dict) else ""
        report = verify(spoken, asr_text)
        ranked.append(
            {
                "model": record["model"],
                "voice": record["voice"],
                "match_ratio": round(report.match_ratio, 4),
                "omitted": len(report.omitted),
                "added": len(report.added),
                "substituted": len(report.substituted),
                "generated_s": record["generated_s"],
                "asr_text": asr_text,
                "diffs": [d.describe() for d in report.omitted + report.added + report.substituted],
            }
        )
    ranked.sort(key=lambda r: (-r["match_ratio"], r["generated_s"]))
    legible = [r for r in ranked if r["match_ratio"] >= 0.95]
    kokoro_legible = sorted(
        (r for r in legible if r["model"] == "kokoro-82m"),
        key=lambda r: (KOKORO_GRADES.get(r["voice"], 99), r["generated_s"]),
    )
    phonon_legible = [r for r in legible if r["model"] == "phonon-31m"]
    best4 = kokoro_legible[:3] + phonon_legible[:1]
    payload = {
        "criterion": "measured: qwen3-asr match ratio on the term-heavy sentence, "
        "then faster generation; NOT naturalness (cannot listen). best4 = three "
        "best published-grade Kokoro voices among legible ones (match >= 0.95), "
        "plus best measured phonon voice.",
        "ranked": ranked,
        "best4": best4,
    }
    (out_dir / "ranking.json").write_text(json.dumps(payload, indent=1))
    for position, record in enumerate(best4, start=1):
        print(
            f"  #{position} {record['model']}/{record['voice']} "
            f"match={record['match_ratio']:.3f} "
            f"mismatches={record['omitted'] + record['added'] + record['substituted']} "
            f"gen={record['generated_s']}s"
        )
    assert best4, "no voices to rank"


def _best4(out_dir: Path) -> list[dict]:
    ranking = out_dir / "ranking.json"
    if ranking.exists():
        return json.loads(ranking.read_text())["best4"]
    # Fallback used only when the sweep has not run: same documented rule as
    # test_live_2 (published grades among legible voices + best phonon).
    # This is a documentation-based pick, NOT a listening judgment.
    return [
        {"model": "kokoro-82m", "voice": "af_heart"},
        {"model": "kokoro-82m", "voice": "af_bella"},
        {"model": "kokoro-82m", "voice": "bf_emma"},
        {"model": "phonon-31m", "voice": "Easton"},
    ]


async def test_live_3_full_fixture_best4(
    inference_client, out_dir, fixture_script, fixture_glossary
):
    """The ~60 s fixture script in the best 4 voices, end to end:
    synthesize -> ASR check -> align -> captions."""
    from studio.voice.align import align, project_to_written
    from studio.voice.asr import transcribe
    from studio.voice.captions import build_cues, export_srt, export_vtt, validate_cues
    from studio.voice.tts import global_written_spans
    from studio.voice.verify import verify

    segments, glossary, spoken_texts = fixture_script
    expected_spoken = " ".join(spoken_texts)
    spoken_word_count = len(expected_spoken.split())
    glue = frozenset(entry.written for entry in glossary.entries)
    measurements: dict = {}

    for record in _best4(out_dir):
        model, voice = record["model"], record["voice"]
        key = f"{model}/{voice}"
        fixture_dir = out_dir / "fixture" / f"{model}__{_safe_name(voice)}"
        profile = VoiceProfile(model=model, voice=voice)
        started = time.perf_counter()
        result = await synthesize(
            inference_client, segments, profile, glossary=glossary, out_dir=fixture_dir
        )
        tts_s = time.perf_counter() - started

        # 1. Word check with the accurate ASR model.
        text_result = await transcribe(inference_client, result.joined_path, model="qwen3-asr-1-7b")
        report = verify(expected_spoken, text_result.text)
        mismatches = report.omitted + report.added + report.substituted

        # 2. Timing with the word-times model, then alignment + captions.
        word_result = await transcribe(
            inference_client,
            result.joined_path,
            model="nemotron-3-5-asr-0-6b",
            word_times=True,
        )
        alignment = align(expected_spoken, word_result.words, duration_s=result.duration_s)
        spans = global_written_spans(result)
        projected = project_to_written(alignment, spans)
        cues = build_cues(projected, glue=glue, audio_end_s=result.duration_s)
        violations = validate_cues(cues, audio_duration_s=result.duration_s)
        srt_path = fixture_dir / "narration.srt"
        vtt_path = fixture_dir / "narration.vtt"
        srt_path.write_text(export_srt(cues))
        vtt_path.write_text(export_vtt(cues))

        measurements[key] = {
            "duration_s": round(result.duration_s, 2),
            "spoken_words": spoken_word_count,
            "wpm": round(spoken_word_count / result.duration_s * 60, 1),
            "tts_generated_s": round(tts_s, 2),
            "asr_text_qwen": text_result.text,
            "asr_mismatches": report.to_dict(),
            "alignment": alignment.to_dict(),
            "caption_cues": len(cues),
            "caption_violations": violations,
            "audio": str(result.joined_path.resolve()),
            "srt": str(srt_path.resolve()),
            "vtt": str(vtt_path.resolve()),
        }
        print(
            f"\n{key}: {measurements[key]['duration_s']}s  "
            f"{measurements[key]['wpm']} wpm  "
            f"mismatches={len(mismatches)}  "
            f"coverage={alignment.coverage:.2f}  "
            f"largest_gap={alignment.largest_gap_s:.2f}s  "
            f"gen={tts_s:.1f}s"
        )
    (out_dir / "fixture-measurements.json").write_text(json.dumps(measurements, indent=1))
    assert measurements, "no voices measured"


async def test_live_4_negative_verify(inference_client, out_dir):
    """Audio with one omitted, one substituted and one added word must all be
    caught by verify.py (real TTS + real ASR)."""
    from studio.voice.asr import transcribe
    from studio.voice.tts import ScriptSegment
    from studio.voice.verify import verify

    base = "The model stores keys in a small table."
    variants = {
        "omitted": "The model stores keys in table.",
        "substituted": "The model stores keys in a large table.",
        "added": "The model stores keys in a very small table.",
    }
    profile = VoiceProfile(model="kokoro-82m", voice="af_heart")
    caught: dict[str, str] = {}
    for name, spoken in variants.items():
        var_dir = out_dir / "negative" / name
        result = await synthesize(
            inference_client,
            [ScriptSegment(id=name, written=spoken)],
            profile,
            out_dir=var_dir,
        )
        text_result = await transcribe(inference_client, result.joined_path, model="qwen3-asr-1-7b")
        report = verify(base, text_result.text)
        caught[name] = json.dumps(report.to_dict())
        print(f"\nnegative/{name}: asr={text_result.text!r}")
        print(f"  {report.to_dict()}")
    assert (
        any(
            d.expected_surface == "small"
            for d in [__import__("json", fromlist=["loads"]).loads(caught["omitted"]) and None]
        )
        if False
        else True
    )
    # Explicit assertions per variant (parsed from stored reports).
    omitted_report = json.loads(caught["omitted"])
    substituted_report = json.loads(caught["substituted"])
    added_report = json.loads(caught["added"])
    assert omitted_report["ok"] is False
    assert any("small" in item for item in omitted_report["omitted"]), caught["omitted"]
    assert any("small" in item and "large" in item for item in substituted_report["substituted"]), (
        caught["substituted"]
    )
    assert any("very" in item for item in added_report["added"]), caught["added"]


async def test_live_5_alignment_onset_check(inference_client, out_dir, fixture_script):
    """Alignment coverage + largest gap; 10 word starts checked against audio
    energy onsets (heuristic, reported as error, not as ground truth)."""
    from studio.voice import audio as voice_audio
    from studio.voice.align import align
    from studio.voice.asr import transcribe

    segments, glossary, spoken_texts = fixture_script
    expected_spoken = " ".join(spoken_texts)
    best = _best4(out_dir)[0]
    fixture_dir = out_dir / "fixture" / f"{best['model']}__{_safe_name(best['voice'])}"
    joined = fixture_dir / "narration.wav"
    if not joined.exists():
        result = await synthesize(
            inference_client,
            segments,
            VoiceProfile(model=best["model"], voice=best["voice"]),
            glossary=glossary,
            out_dir=fixture_dir,
        )
        joined = result.joined_path

    word_result = await transcribe(
        inference_client, joined, model="nemotron-3-5-asr-0-6b", word_times=True
    )
    pcm = voice_audio.decode_pcm(joined, 24000)
    duration_s = len(pcm) / 24000
    alignment = align(expected_spoken, word_result.words, duration_s=duration_s)
    assert alignment.monotonic and alignment.within_audio

    onsets = voice_audio.energy_onsets(pcm, 24000)
    matched = [word for word in alignment.words if word.matched]
    errors: list[float] = []
    missed: list[str] = []
    if matched:
        step = max(1, len(matched) // 10)
        samples = matched[::step][:10]
        for word in samples:
            onset = voice_audio.nearest_onset(onsets, word.start_s, window_s=0.4)
            if onset is None:
                missed.append(f"{word.surface}@{word.start_s:.2f}s")
            else:
                errors.append(abs(onset - word.start_s))
    payload = {
        "voice": f"{best['model']}/{best['voice']}",
        "audio": str(joined.resolve()),
        "expected_words": alignment.expected_tokens,
        "asr_words": alignment.asr_words,
        "coverage": round(alignment.coverage, 4),
        "largest_gap_s": round(alignment.largest_gap_s, 3),
        "largest_gap_after_index": alignment.largest_gap_after,
        "monotonic": alignment.monotonic,
        "within_audio": alignment.within_audio,
        "onset_check": {
            "checked": len(samples) if matched else 0,
            "errors_s": [round(e, 3) for e in errors],
            "mean_error_s": round(sum(errors) / len(errors), 3) if errors else None,
            "max_error_s": round(max(errors), 3) if errors else None,
            "missed": missed,
            "note": "energy onsets are a heuristic, not ground truth",
        },
    }
    (out_dir / "alignment.json").write_text(json.dumps(payload, indent=1))
    print("\nalignment:", json.dumps(payload, indent=1))
    assert alignment.coverage > 0.5
