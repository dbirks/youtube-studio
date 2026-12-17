"""Glossary spelling lab (live; run with ``uv run python tests/voice/glossary_lab.py``).

For every default-glossary term, several candidate spoken spellings are
synthesized in 3 sentences x 4 Kokoro voices and transcribed by BOTH
recognisers (qwen3-asr-1-7b and nemotron-3-5-asr-0-6b). A run "hears" the
term when the candidate's canonical token appears in the heard transcript.
The chosen spelling maximises runs heard; ties prefer the spelling the
accurate recogniser (qwen) hears more, then the earlier candidate.

Results land in ``backend/out/voice/glossary-lab.json``; the summary table
goes into docs/research/2026-12-16-spike-d-voice.md. No cached audio is
reused: every run synthesizes fresh.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from studio.voice.client import InferenceClient  # noqa: E402
from studio.voice.glossary import load_default_glossary  # noqa: E402
from studio.voice.textnorm import normalize  # noqa: E402
from studio.voice.tts import ScriptSegment, VoiceProfile, synthesize  # noqa: E402

OUT = Path(__file__).resolve().parents[2] / "out" / "voice"
VOICES = ["af_heart", "af_bella", "bf_emma", "af_aoede"]  # 4 Kokoro voices
MODELS_JSON = Path.home() / ".pi" / "agent" / "models.json"

#: Candidate spoken spellings per written term (order = tie-break preference).
CANDIDATES: dict[str, list[str]] = {
    "Engram": ["En-gram", "Engram", "En gram"],
    "PLE": ["P L E", "PLE"],
    "KV": ["K V", "KV"],
    "FP8": ["F P eight", "FP8"],
    "INT4": ["I N T four", "INT4"],
    "MoE": ["M O E", "MoE", "Moe"],
    "GPU": ["G P U", "GPU"],
    "CPU": ["C P U", "CPU"],
    "SSD": ["S S D", "SSD"],
    "RAM": ["R A M", "ram", "Ram"],
    "API": ["A P I", "API"],
    "LLM": ["L L M", "LLM"],
    "TTS": ["T T S", "TTS"],
    "GB": ["gigabytes", "G B"],
    "KB": ["kilobytes", "K B"],
    "MB": ["megabytes", "M B"],
    "Qwen": ["Qwen", "Kwen", "Q WEN"],  # "Q WEN" added after the first run (see notes)
    "DeepSeek": ["DeepSeek", "Deep Seek"],
    "n-gram": ["n-gram", "n gram", "N gram"],
}

#: Three sentences per term; "{t}" is replaced by the candidate spelling.
SENTENCES: dict[str, list[str]] = {
    "Engram": [
        "The {t} stores patterns at every layer.",
        "We compared the {t} with a plain predictive model.",
        "The {t} recalls patterns quickly.",
    ],
    "PLE": [
        "The {t} weights are compact.",
        "We loaded the {t} table at runtime.",
        "The {t} stores knowledge the network needs.",
    ],
    "KV": [
        "The model keeps a {t} cache.",
        "Attention reuses the {t} across tokens.",
        "A large {t} saves compute.",
    ],
    "FP8": [
        "The {t} checkpoint keeps most of the quality.",
        "We quantized the weights to {t}.",
        "The {t} format is smaller.",
    ],
    "INT4": [
        "The {t} weights are smaller still.",
        "We tried {t} quantization.",
        "The {t} model fits on one device.",
    ],
    "MoE": [
        "The {t} routes tokens to experts.",
        "We trained a {t} model.",
        "The {t} design activates two experts.",
    ],
    "GPU": [
        "The {t} runs the forward pass.",
        "We measured tokens per second on the {t}.",
        "The {t} memory limits the batch size.",
    ],
    "CPU": [
        "The {t} handles the preprocessing.",
        "We offloaded the work to the {t}.",
        "The {t} is slower but cheaper.",
    ],
    "SSD": [
        "The checkpoint lives on an {t}.",
        "We load the weights from the {t}.",
        "The {t} read speed matters here.",
    ],
    "RAM": [
        "The weights fit in {t}.",
        "We offloaded the cache to {t}.",
        "The {t} capacity limits the context.",
    ],
    "API": [
        "The {t} returns the embedding.",
        "We called the {t} twice.",
        "The {t} rate limit applies here.",
    ],
    "LLM": [
        "The {t} predicts the next token.",
        "We fine tuned the {t}.",
        "The {t} context is large.",
    ],
    "TTS": [
        "The {t} system reads the script.",
        "We checked the {t} output.",
        "The {t} voice is calm.",
    ],
    "GB": [
        "The checkpoint is 4 {t}.",
        "The cache uses 2.5 {t}.",
        "Each shard is 8 {t}.",
    ],
    "KB": [
        "Each vector is a few {t}.",
        "The metadata is 128 {t}.",
        "The index is small, under 1 {t}.",
    ],
    "MB": [
        "The tokenizer is 2 {t}.",
        "Each layer adds 5 {t}.",
        "The config file is 12 {t}.",
    ],
    "Qwen": [
        "We benchmarked {t} and another model.",
        "The {t} tokenizer is efficient.",
        "We compared {t} with a rival model.",
    ],
    "DeepSeek": [
        "We benchmarked {t} and another model.",
        "The {t} model is efficient.",
        "We compared {t} with a rival model.",
    ],
    "n-gram": [
        "The {t} model predicts the next word.",
        "We compared the {t} with the Engram idea.",
        "A {t} counts recent words.",
    ],
}


def _base_url() -> str:
    env = os.environ.get("STUDIO_INFERENCE_BASE_URL")
    if env:
        return env.rstrip("/")
    data = json.loads(MODELS_JSON.read_text())
    return data["providers"]["collective"]["baseUrl"].rstrip("/")


def _heard_canonicals(text: str) -> set[str]:
    return {token.canonical for token in normalize(text)}


def _wanted_canonical(candidate: str) -> set[str]:
    return {token.canonical for token in normalize(candidate)}


async def _transcribe_text(client: InferenceClient, path: Path, model: str) -> str:
    raw = await client.transcriptions(model=model, file_path=str(path), response_format="json")
    return str(raw.get("text", "")) if isinstance(raw, dict) else ""


async def main() -> int:
    if not os.environ.get("LLMC_API_KEY"):
        print("LLMC_API_KEY not set; cannot run the lab")
        return 1
    client = InferenceClient(
        _base_url(), api_key=os.environ["LLMC_API_KEY"], timeout_s=300.0, max_retries=2
    )
    default = load_default_glossary()
    default_spoken = {entry.written: entry.spoken for entry in default.entries}
    results: dict[str, dict] = {}
    for term, candidates in CANDIDATES.items():
        results[term] = {"candidates": {}}
        for candidate in candidates:
            per_run: list[dict] = []
            for voice in VOICES:
                text = " ".join(s.replace("{t}", candidate) for s in SENTENCES[term])
                profile = VoiceProfile(model="kokoro-82m", voice=voice)
                result = await synthesize(
                    client,
                    [ScriptSegment(id="lab", written=text)],
                    profile,
                    out_dir=OUT / "glossary-lab" / _safe(voice) / _safe(candidate),
                )
                for model in ("qwen3-asr-1-7b", "nemotron-3-5-asr-0-6b"):
                    heard = await _transcribe_text(client, result.joined_path, model)
                    wanted = _wanted_canonical(candidate)
                    per_run.append(
                        {
                            "voice": voice,
                            "model": model,
                            "heard": heard,
                            "heard_ok": bool(wanted) and wanted <= _heard_canonicals(heard),
                        }
                    )
            runs_ok = sum(1 for run in per_run if run["heard_ok"])
            both_ok = sum(
                1
                for voice in VOICES
                if all(run["heard_ok"] for run in per_run if run["voice"] == voice)
            )
            qwen_ok = sum(
                1 for run in per_run if run["model"] == "qwen3-asr-1-7b" and run["heard_ok"]
            )
            results[term]["candidates"][candidate] = {
                "runs_ok": runs_ok,
                "runs_total": len(per_run),
                "voices_both_ok": both_ok,
                "qwen_ok": qwen_ok,
                "runs": per_run,
            }
            print(
                f"{term} | {candidate!r}: runs {runs_ok}/8, "
                f"both-ok voices {both_ok}/4, qwen {qwen_ok}/4"
            )

    # Choose: most runs heard; tie -> qwen heard more; tie -> earlier candidate.
    for term, payload in results.items():
        best = max(
            payload["candidates"].items(),
            key=lambda item: (
                item[1]["runs_ok"],
                item[1]["qwen_ok"],
                -CANDIDATES[term].index(item[0]),
            ),
        )
        payload["chosen"] = best[0]
        payload["default_spoken"] = default_spoken.get(term)
        print(f"== {term}: chosen {best[0]!r} (default {default_spoken.get(term)!r})")

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "glossary-lab.json").write_text(json.dumps(results, indent=1))
    await client.aclose()
    return 0


def _safe(name: str) -> str:
    return name.replace(" ", "_").replace("/", "-")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
