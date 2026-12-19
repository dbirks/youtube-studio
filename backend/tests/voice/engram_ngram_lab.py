"""Engram vs n-gram spoken-form lab (live; ``uv run python tests/voice/engram_ngram_lab.py``).

Round-2 video "Why a Lookup Beats a Calculation" named both terms in one
sentence and qwen3-asr heard "En-gram" as "n-gram" twice: the two terms are
near-homophones. This lab measures which spoken spellings the pipeline can
tell apart, the way ``glossary_lab.py`` does but on one voice (kokoro-82m
``af_heart``) and with the cross-confusion counted: every candidate is
synthesized in four single-term sentences and each wav is transcribed by BOTH
recognisers, so each candidate gets 8 runs (4 sentences x 2 models), at most
one call in flight.

A run is "ok" when the candidate's canonical tokens (``textnorm.normalize``)
all appear in the heard transcript. A run is "confused" when the OTHER term's
canonical token appears instead: Engram candidates are watched for the heard
``ngram``, n-gram candidates for the heard ``engram``. The chosen pair is the
one with the most runs ok and the fewest cross-confusions.

The Kokoro/misaki inline-phoneme syntax (``[Engram](/ˈɛnɡɹæm/)``) is NOT
tested here: a probe on 2026-12-19 showed the endpoint reads it literally
(both ASRs transcribed "slash stress open ... letter 261 turned R A E M
slash"), so it is not a usable spoken form on this endpoint.

Results land in ``backend/out/voice/engram-ngram-lab.json``; the table goes
into docs/research/2026-12-19-engram-vs-ngram-speech.md. No cached audio is
reused: every run synthesizes fresh.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from studio.voice import audio  # noqa: E402
from studio.voice.asr import transcribe  # noqa: E402
from studio.voice.client import InferenceClient  # noqa: E402
from studio.voice.textnorm import normalize  # noqa: E402
from studio.voice.tts import VoiceProfile, synthesize_text  # noqa: E402

OUT = Path(__file__).resolve().parents[2] / "out" / "voice"
VOICE = "af_heart"
TTS_MODEL = "kokoro-82m"
ASR_MODELS = ("qwen3-asr-1-7b", "nemotron-3-5-asr-0-6b")
MODELS_JSON = Path.home() / ".pi" / "agent" / "models.json"

#: Candidate spoken spellings per term (task list of 2026-12-19).
CANDIDATES: dict[str, list[str]] = {
    "Engram": ["Engram", "En-gram", "EN gram", "Enn-gram", "engram memory"],
    "n-gram": ["n gram", "N-gram", "en-gram"],
}

#: Four single-term sentences per term; "{t}" is the candidate spelling.
SENTENCES: dict[str, list[str]] = {
    "Engram": [
        "The {t} stores patterns at every layer.",
        "The {t} recalls what the model has already read.",
        "We compared the {t} with a plain lookup.",
        "The {t} keeps its keys close to the tokens.",
    ],
    "n-gram": [
        "The {t} counts recent words.",
        "The {t} table maps phrases to rows.",
        "We measured the {t} against a lookup.",
        "A {t} model is small and fast.",
    ],
}


def _base_url() -> str:
    env = os.environ.get("STUDIO_INFERENCE_BASE_URL")
    if env:
        return env.rstrip("/")
    data = json.loads(MODELS_JSON.read_text())
    return data["providers"]["collective"]["baseUrl"].rstrip("/")


def _canonicals(text: str) -> set[str]:
    return {token.canonical for token in normalize(text)}


def _wanted(candidate: str) -> set[str]:
    return _canonicals(candidate)


def _heard_engram(text: str) -> bool:
    return "engram" in _canonicals(text)


def _heard_ngram(text: str) -> bool:
    heard = _canonicals(text)
    return bool(heard & {"ngram", "ngrams"})


async def _run_candidate(client: InferenceClient, term: str, candidate: str) -> dict:
    """8 runs per candidate: 4 fresh syntheses x 2 recognisers, one call at a time."""
    safe = candidate.replace(" ", "_").replace("/", "-")
    profile = VoiceProfile(model=TTS_MODEL, voice=VOICE)
    per_run: list[dict] = []
    for index, sentence in enumerate(SENTENCES[term]):
        text = sentence.replace("{t}", candidate)
        pcm, generated_s = await synthesize_text(client, text, profile)
        wav = OUT / "engram-lab" / safe / f"sentence-{index}.wav"
        await asyncio.to_thread(wav.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(audio.write_wav, wav, pcm, profile.sample_rate)
        for model in ASR_MODELS:
            result = await transcribe(client, str(wav), model=model)
            heard = result.text or ""
            wanted = _wanted(candidate)
            per_run.append(
                {
                    "sentence": text,
                    "model": model,
                    "heard": heard,
                    "generated_s": round(generated_s, 2),
                    "ok": bool(wanted) and wanted <= _canonicals(heard),
                    "heard_engram": _heard_engram(heard),
                    "heard_ngram": _heard_ngram(heard),
                }
            )
            print(f"  {term} | {candidate!r} | {model}: {heard!r}", flush=True)
    ok = sum(1 for run in per_run if run["ok"])
    if term == "Engram":
        confused = sum(1 for run in per_run if run["heard_ngram"] and not run["ok"])
    else:
        confused = sum(1 for run in per_run if run["heard_engram"] and not run["ok"])
    return {
        "runs_ok": ok,
        "runs_total": len(per_run),
        "cross_confused": confused,
        "runs": per_run,
    }


async def main() -> int:
    if not os.environ.get("LLMC_API_KEY"):
        print("LLMC_API_KEY not set; cannot run the lab")
        return 1
    client = InferenceClient(
        _base_url(), api_key=os.environ["LLMC_API_KEY"], timeout_s=300.0, max_retries=2
    )
    results: dict[str, dict] = {}
    async with client:
        for term, candidates in CANDIDATES.items():
            results[term] = {"candidates": {}}
            for candidate in candidates:
                payload = await _run_candidate(client, term, candidate)
                results[term]["candidates"][candidate] = payload
                summary = payload
                print(
                    f"{term} | {candidate!r}: ok {summary['runs_ok']}/{summary['runs_total']}, "
                    f"cross-confused {summary['cross_confused']}",
                    flush=True,
                )

    for term, payload in results.items():
        # Most runs ok; then fewest cross-confusions; then the earlier candidate.
        best = max(
            payload["candidates"].items(),
            key=lambda item: (
                item[1]["runs_ok"],
                -item[1]["cross_confused"],
                -CANDIDATES[term].index(item[0]),
            ),
        )
        payload["chosen"] = best[0]
        print(f"== {term}: chosen {best[0]!r}")

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "engram-ngram-lab.json").write_text(json.dumps(results, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
