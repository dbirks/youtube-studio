"""Voices service: what the inference server offers, sample synthesis, defaults.

``GET /api/voices`` lists the TTS models the inference server *really* offers
(GET /models, filtered to the studio's speech models) with the voices each
model accepts. The server has no voices-listing endpoint (``GET /audio/voices``
answers 404; measured 2026-12-16, docs/research/2026-12-16-spike-d-voice.md),
so the voice names per model are the reviewed catalog below: the 28 English
Kokoro voices (hexgrad/Kokoro-82M VOICES.md) and the 38 phonon voices
(recovered from 400 error messages). When the endpoint is unreachable or
unconfigured the endpoint answers a clear 503 error state instead of a list.

A sample is one fixed sentence (``SAMPLE_TEXT``) with the pronunciation
glossary applied. It is synthesized once on request, stored content-addressed
under ``media_dir/voice-samples/<digest>.wav`` (the digest covers model,
voice, spoken text and sample version, so two requests at once make one
sample), and then played from storage. The API key comes from LLMC_API_KEY
(or the models section secret); it is never logged, echoed or embedded in
errors.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.config import Settings
from studio.core.models import Setting
from studio.errors import ApiError
from studio.voice import audio
from studio.voice.client import InferenceClient, InferenceError
from studio.voice.glossary import Glossary, GlossaryEntry, load_default_glossary
from studio.voice.tts import VoiceProfile, synthesize_text

#: The one fixed sentence every sample speaks (glossary applied).
SAMPLE_TEXT = "DeepSeek and Qwen both look up n-grams in a table; GQA and FP8 are something else."

#: Bump when SAMPLE_TEXT or the glossary handling changes, so stored samples
#: are not reused across incompatible content.
SAMPLE_VERSION = 1

#: Sample rate for synthesized samples (kokoro-82m observed to emit 24 kHz;
#: phonon WAVs are decoded to the same rate through ffmpeg).
SAMPLE_SAMPLE_RATE = 24000

#: Studio speech models and the voices they accept (reviewed catalog, see
#: module docstring for sources). Order here is the display order.
VOICE_CATALOG: dict[str, tuple[str, ...]] = {
    "kokoro-82m": (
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
    ),
    "phonon-31m": (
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
        "Toby",
        "The Snow Queen",
        "The Thing Under the Stairs",
        "Trevor",
        "Vyrmathrax the Ancient",
        "Zoey",
        "default",
    ),
}

MODEL_NAMES: dict[str, str] = {
    "kokoro-82m": "Kokoro 82M",
    "phonon-31m": "Phonon 31M",
}

#: Plain descriptions for the Kokoro voice prefixes (VOICES.md accents).
_KOKORO_PREFIX_NOTES = {
    "af_": "American English, female",
    "am_": "American English, male",
    "bf_": "British English, female",
    "bm_": "British English, male",
}

#: Development fallback for the endpoint base URL, mirroring
#: studio.director.config._dev_fallback_base_url (local file, never committed).
_MODELS_JSON = Path.home() / ".pi" / "agent" / "models.json"


def _dev_fallback_base_url() -> str | None:
    if not _MODELS_JSON.is_file():
        return None
    try:
        data = json.loads(_MODELS_JSON.read_text(encoding="utf-8"))
        url = data.get("providers", {}).get("collective", {}).get("baseUrl")
        return str(url).rstrip("/") if url else None
    except (OSError, ValueError, AttributeError):
        return None


def _voice_name(model: str, voice: str) -> str:
    """ "Heart" for af_heart: the accent and gender in the prefix are the note."""
    return voice.split("_", 1)[1].capitalize() if model == "kokoro-82m" else voice


def _voice_note(model: str, voice: str) -> str:
    if model == "kokoro-82m":
        for prefix, note in _KOKORO_PREFIX_NOTES.items():
            if voice.startswith(prefix):
                return note
    return ""


async def resolve_endpoint(
    session: AsyncSession, app_settings: Settings
) -> tuple[str | None, str | None]:
    """Resolve (base_url, api_key) with the same precedence as the director.

    models section (DB) -> STUDIO_INFERENCE_BASE_URL / LLMC_API_KEY env ->
    local models.json development fallback. The key is returned as a plain
    string for the client constructor only; callers never log or embed it.
    """
    row = (
        await session.execute(select(Setting).where(Setting.section == "models"))
    ).scalar_one_or_none()
    models_data: dict[str, Any] = dict(row.data or {}) if row is not None else {}
    models_secrets: dict[str, Any] = dict(row.secrets or {}) if row is not None else {}

    base_url = (
        str(models_data.get("inference_base_url") or "").strip()
        or (app_settings.inference_base_url or "").strip()
        or os.environ.get("STUDIO_INFERENCE_BASE_URL", "").strip()
        or (_dev_fallback_base_url() or "")
    )
    if base_url:
        base_url = base_url.rstrip("/")

    api_key: str | None = None
    secret_key = models_secrets.get("inference_api_key")
    if isinstance(secret_key, str) and secret_key.strip():
        api_key = secret_key.strip()
    elif app_settings.inference_api_key is not None:
        api_key = app_settings.inference_api_key.get_secret_value().strip() or None
    if not api_key:
        env_key = os.environ.get("LLMC_API_KEY") or os.environ.get("STUDIO_INFERENCE_API_KEY")
        api_key = env_key.strip() if env_key and env_key.strip() else None
    return base_url or None, api_key


def build_inference_client(
    base_url: str, api_key: str | None, app_settings: Settings, *, fast_fail: bool = False
) -> InferenceClient:
    """Construct the client (separate function so tests can inject a transport).

    ``fast_fail`` builds a no-retry client for quick, clear error states
    (the voice list); sample synthesis keeps the configured retry policy.
    """
    return InferenceClient(
        base_url,
        api_key=api_key,
        timeout_s=app_settings.inference_timeout_s,
        connect_timeout_s=app_settings.inference_connect_timeout_s,
        max_retries=0 if fast_fail else app_settings.inference_max_retries,
    )


def sample_glossary(extra: dict[str, str] | None = None) -> Glossary:
    """Default glossary plus the voices-section glossary overrides."""
    entries = list(load_default_glossary().entries)
    if extra:
        for written, spoken in extra.items():
            if isinstance(written, str) and isinstance(spoken, str):
                if written.strip() and spoken.strip():
                    entries.append(GlossaryEntry(written=written.strip(), spoken=spoken.strip()))
    return Glossary(entries)


async def voices_glossary_overrides(session: AsyncSession) -> dict[str, str]:
    row = (
        await session.execute(select(Setting).where(Setting.section == "voices"))
    ).scalar_one_or_none()
    if row is None:
        return {}
    glossary = (row.data or {}).get("glossary")
    if not isinstance(glossary, dict):
        return {}
    return {str(k): str(v) for k, v in glossary.items() if isinstance(v, str)}


async def _current_default(session: AsyncSession, app_settings: Settings) -> dict[str, str] | None:
    row = (
        await session.execute(select(Setting).where(Setting.section == "voices"))
    ).scalar_one_or_none()
    data: dict[str, Any] = {}
    if row is not None:
        data.update(row.data or {})
    else:
        data.update(
            {"default_model": app_settings.tts_model, "default_voice": app_settings.tts_voice}
        )
    model = str(data.get("default_model") or "")
    voice = str(data.get("default_voice") or "")
    if not model or not voice:
        return None
    return {"model": model, "voice": voice}


async def list_voices(session: AsyncSession, app_settings: Settings) -> dict[str, Any]:
    """Models and voices the inference server really offers, default marked."""
    base_url, api_key = await resolve_endpoint(session, app_settings)
    if not base_url:
        raise ApiError(
            503,
            "inference_unconfigured",
            "The inference endpoint is not configured, so there is no voice list. "
            "Set STUDIO_INFERENCE_BASE_URL (or the base URL in Models and endpoints).",
        )
    client = build_inference_client(base_url, api_key, app_settings, fast_fail=True)
    try:
        models = await client.list_models()
    except InferenceError as exc:
        # Static message: server error text is never echoed (it could carry
        # anything back, and the key must never appear).
        raise ApiError(
            503,
            "inference_unreachable",
            "The inference server could not be reached, so the voice list and "
            "samples are not available right now.",
        ) from exc
    finally:
        await client.aclose()

    offered = {model.id for model in models}
    default = await _current_default(session, app_settings)
    models_out: list[dict[str, Any]] = []
    for model_id, voices in VOICE_CATALOG.items():
        if model_id not in offered:
            continue
        models_out.append(
            {
                "id": model_id,
                "name": MODEL_NAMES.get(model_id, model_id),
                "voices": [
                    {
                        "id": voice,
                        "name": _voice_name(model_id, voice),
                        "note": _voice_note(model_id, voice),
                        "is_default": default is not None
                        and default["model"] == model_id
                        and default["voice"] == voice,
                    }
                    for voice in voices
                ],
            }
        )
    result: dict[str, Any] = {
        "server": {"state": "ok"},
        "sample_text": SAMPLE_TEXT,
        "default": default,
        "models": models_out,
        "note": None,
    }
    if not models_out:
        result["note"] = (
            "The inference server is reachable but offers none of the studio's "
            "speech models (kokoro-82m, phonon-31m)."
        )
    return result


def sample_rel_path(model: str, voice: str, spoken: str) -> str:
    """Content-addressed relative path for one voice's sample."""
    digest = hashlib.sha256(f"{model}\n{voice}\n{spoken}\nv{SAMPLE_VERSION}".encode()).hexdigest()
    return f"voice-samples/{digest}.wav"


# One lock per sample path so two requests at once synthesize once.
_SAMPLE_LOCKS: dict[str, asyncio.Lock] = {}
_SAMPLE_LOCKS_GUARD = asyncio.Lock()


def _write_wav_atomic(dest: Path, pcm, sample_rate: int) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=".tmp-sample-", suffix=".wav")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.close()
        audio.write_wav(tmp_path, pcm, sample_rate)
        os.replace(tmp_path, dest)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


async def ensure_sample(
    client: InferenceClient,
    media_dir: Path,
    model: str,
    voice: str,
    glossary: Glossary,
) -> tuple[Path, bool]:
    """Return (sample path, newly created). Synthesizes once, even concurrently."""
    spoken = glossary.expand(SAMPLE_TEXT).spoken_text
    rel_path = sample_rel_path(model, voice, spoken)
    dest = media_dir / rel_path
    if dest.is_file():
        return dest, False
    async with _SAMPLE_LOCKS_GUARD:
        lock = _SAMPLE_LOCKS.setdefault(rel_path, asyncio.Lock())
    async with lock:
        if dest.is_file():
            return dest, False
        profile = VoiceProfile(
            model=model, voice=voice, sample_rate=SAMPLE_SAMPLE_RATE, pause_s=0.0
        )
        pcm, _generated_s = await synthesize_text(client, spoken, profile)
        await asyncio.to_thread(dest.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(_write_wav_atomic, dest, pcm, SAMPLE_SAMPLE_RATE)
        return dest, True


async def make_default(
    session: AsyncSession, app_settings: Settings, model: str, voice: str
) -> dict[str, Any]:
    """Make a listed voice the default, through the existing voices setting."""
    voices = VOICE_CATALOG.get(model)
    if voices is None or voice not in voices:
        raise ApiError(
            422,
            "unknown_voice",
            f"{model}/{voice} is not one of the studio's voices; "
            "only a voice from the list can be the default.",
        )
    from studio.core.services import settings as settings_service

    return await settings_service.put_setting(
        session,
        app_settings,
        "voices",
        {"data": {"default_model": model, "default_voice": voice}},
    )
