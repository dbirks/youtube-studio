"""Voices endpoint tests: list, samples, default; plus one live test.

Offline tests inject a fake inference transport through
``voices_service.build_inference_client``; the live test (marker ``live``)
makes real samples of the documented best four voices, checks each with the
recogniser, and stores them under ``backend/out/voice/samples/``.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import wave
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from studio.config import Settings
from studio.core.models import Setting
from studio.core.services import voices as voices_service
from studio.voice.client import InferenceClient
from studio.voice.glossary import load_default_glossary
from studio.voice.tts import VoiceProfile, synthesize_text

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
MODELS_JSON = Path.home() / ".pi" / "agent" / "models.json"

FAKE_KEY = "fake-key-never-leaks"


def _wav_bytes(seconds: float = 0.4, rate: int = 24000) -> bytes:
    """A small valid mono WAV (decode goes through ffmpeg, like production)."""
    buffer = io.BytesIO()
    frames = int(rate * seconds)
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * frames)
    return buffer.getvalue()


def _fake_client(handler) -> InferenceClient:
    return InferenceClient(
        "http://fake/v1", api_key=FAKE_KEY, transport=httpx.MockTransport(handler)
    )


def _models_handler(models: list[str], calls: list[dict[str, Any]]):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": m, "owned_by": "x"} for m in models]})
        calls.append({"path": request.url.path})
        return httpx.Response(404, json={"error": {"message": "no"}})

    return handler


def _speech_handler(calls: list[dict[str, Any]], body: bytes | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        return httpx.Response(200, content=body if body is not None else _wav_bytes())

    return handler


async def _seed_setting(session: AsyncSession, section: str, data: dict[str, Any]) -> None:
    session.add(Setting(section=section, data=data, secrets={}, updated_at=None))
    await session.flush()


@pytest.fixture
def offline(monkeypatch, core_settings: Settings):
    """Patch the client factory so every endpoint call uses a fake transport."""
    box: dict[str, Any] = {"handler": None, "clients": []}

    def factory(base_url, api_key, app_settings, *, fast_fail=False):
        client = _fake_client(box["handler"])
        box["clients"].append(client)
        return client

    monkeypatch.setattr(voices_service, "build_inference_client", factory)
    monkeypatch.setattr(voices_service, "_dev_fallback_base_url", lambda: None)
    monkeypatch.delenv("STUDIO_INFERENCE_BASE_URL", raising=False)
    monkeypatch.delenv("LLMC_API_KEY", raising=False)
    monkeypatch.delenv("STUDIO_INFERENCE_API_KEY", raising=False)
    return box


# ---------------------------------------------------------------- list -----


async def test_list_voices_marks_default_and_filters_to_tts_models(
    core_client, core_settings, db_session, offline
):
    await _seed_setting(db_session, "models", {"inference_base_url": "http://fake/v1"})
    await _seed_setting(
        db_session,
        "voices",
        {"default_model": "kokoro-82m", "default_voice": "af_heart"},
    )
    await db_session.commit()
    offline["handler"] = _models_handler(
        ["kokoro-82m", "phonon-31m", "qwen3-asr-1-7b", "some-chat-model"], []
    )

    response = await core_client.get("/api/voices")
    assert response.status_code == 200
    body = response.json()
    assert [m["id"] for m in body["models"]] == ["kokoro-82m", "phonon-31m"]
    assert body["sample_text"] == voices_service.SAMPLE_TEXT
    assert body["default"] == {"model": "kokoro-82m", "voice": "af_heart"}
    kokoro = body["models"][0]
    assert kokoro["name"] == "Kokoro 82M"
    default_voice = [v for v in kokoro["voices"] if v["is_default"]]
    assert [v["id"] for v in default_voice] == ["af_heart"]
    names = {v["id"]: v["name"] for m in body["models"] for v in m["voices"]}
    assert (names["af_heart"], names["Easton"]) == ("Heart", "Easton")
    # The API key never reaches the browser.
    assert FAKE_KEY not in response.text


async def test_list_voices_unreachable_is_a_clear_error(
    core_client, core_settings, db_session, offline
):
    await _seed_setting(db_session, "models", {"inference_base_url": "http://fake/v1"})
    await db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    offline["handler"] = handler
    response = await core_client.get("/api/voices")
    assert response.status_code == 503
    body = response.json()["error"]
    assert body["code"] == "inference_unreachable"
    assert FAKE_KEY not in response.text


async def test_list_voices_unconfigured_is_a_clear_error(core_client, offline):
    response = await core_client.get("/api/voices")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "inference_unconfigured"


async def test_list_voices_no_tts_models_notes_it(core_client, db_session, offline):
    await _seed_setting(db_session, "models", {"inference_base_url": "http://fake/v1"})
    await db_session.commit()
    offline["handler"] = _models_handler(["qwen3-asr-1-7b"], [])
    response = await core_client.get("/api/voices")
    assert response.status_code == 200
    body = response.json()
    assert body["models"] == []
    assert body["note"] is not None


# -------------------------------------------------------------- sample -----


async def test_sample_made_once_content_addressed_and_glossarized(
    core_client, core_settings, db_session, offline
):
    await _seed_setting(db_session, "models", {"inference_base_url": "http://fake/v1"})
    await db_session.commit()
    calls: list[dict[str, Any]] = []
    offline["handler"] = _speech_handler(calls)

    query = {"model": "kokoro-82m", "voice": "af_heart"}
    # Two requests at once must make one sample.
    first, second = await asyncio.gather(
        core_client.get("/api/voices/sample", params=query),
        core_client.get("/api/voices/sample", params=query),
    )
    assert first.status_code == second.status_code == 200
    assert first.headers["content-type"] == "audio/wav"
    assert len(calls) == 1, "two concurrent requests synthesized twice"

    # Stored content-addressed under the media dir.
    spoken = load_default_glossary().expand(voices_service.SAMPLE_TEXT).spoken_text
    rel = voices_service.sample_rel_path("kokoro-82m", "af_heart", spoken)
    stored = core_settings.media_dir / rel
    assert stored.is_file()
    assert rel.startswith("voice-samples/")

    # The glossary was applied to the fixed sentence.
    assert calls[0]["input"] == spoken
    assert "F P eight" in calls[0]["input"]
    assert calls[0]["model"] == "kokoro-82m"
    assert calls[0]["voice"] == "af_heart"

    # A later request plays from storage: no second synthesis.
    third = await core_client.get("/api/voices/sample", params=query)
    assert third.status_code == 200
    assert len(calls) == 1


async def test_sample_unknown_voice_is_rejected(core_client, db_session, offline):
    await _seed_setting(db_session, "models", {"inference_base_url": "http://fake/v1"})
    await db_session.commit()
    calls: list[dict[str, Any]] = []
    offline["handler"] = _speech_handler(calls)
    response = await core_client.get(
        "/api/voices/sample", params={"model": "kokoro-82m", "voice": "nope"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_voice"
    assert calls == []


async def test_sample_server_error_is_plain(core_client, db_session, offline):
    await _seed_setting(db_session, "models", {"inference_base_url": "http://fake/v1"})
    await db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "boom"}})

    offline["handler"] = handler
    response = await core_client.get(
        "/api/voices/sample", params={"model": "phonon-31m", "voice": "Easton"}
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "inference_unreachable"
    assert FAKE_KEY not in response.text


# -------------------------------------------------------------- default -----


async def test_make_default_goes_through_the_voices_setting(core_client, db_session, offline):
    await _seed_setting(db_session, "models", {"inference_base_url": "http://fake/v1"})
    await _seed_setting(
        db_session,
        "voices",
        {"default_model": "kokoro-82m", "default_voice": "af_heart"},
    )
    await db_session.commit()
    offline["handler"] = _models_handler(["kokoro-82m", "phonon-31m"], [])

    response = await core_client.post(
        "/api/voices/default", json={"model": "phonon-31m", "voice": "Easton"}
    )
    assert response.status_code == 200
    assert response.json()["data"]["default_voice"] == "Easton"

    listing = (await core_client.get("/api/voices")).json()
    assert listing["default"] == {"model": "phonon-31m", "voice": "Easton"}
    easton = [
        v
        for m in listing["models"]
        if m["id"] == "phonon-31m"
        for v in m["voices"]
        if v["is_default"]
    ]
    assert [v["id"] for v in easton] == ["Easton"]


async def test_make_default_rejects_unlisted_voices(core_client, db_session, offline):
    await _seed_setting(
        db_session,
        "voices",
        {"default_model": "kokoro-82m", "default_voice": "af_heart"},
    )
    await db_session.commit()
    offline["handler"] = _models_handler(["kokoro-82m"], [])

    response = await core_client.post(
        "/api/voices/default", json={"model": "kokoro-82m", "voice": "not-a-voice"}
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_voice"

    setting = (await core_client.get("/api/settings/voices")).json()
    assert setting["data"]["default_voice"] == "af_heart"


# ---------------------------------------------------------------- live -----


def _live_base_url() -> str | None:
    base_url = os.environ.get("STUDIO_INFERENCE_BASE_URL")
    if base_url:
        return base_url.rstrip("/")
    if MODELS_JSON.exists():
        try:
            data = json.loads(MODELS_JSON.read_text())
            url = data.get("providers", {}).get("collective", {}).get("baseUrl")
            if url:
                return url.rstrip("/")
        except (ValueError, KeyError, AttributeError):
            pass
    return None


@pytest.mark.live
async def test_live_voice_samples_recognised():
    """Real samples of the documented best four, each checked by the ASR.

    Saved under ``backend/out/voice/samples/`` (gitignored) with a
    measurements JSON next to them.
    """
    base_url = _live_base_url()
    if not base_url:
        pytest.skip("no STUDIO_INFERENCE_BASE_URL (and no local models.json fallback)")
    api_key = os.environ.get("LLMC_API_KEY")
    if not api_key:
        pytest.skip("LLMC_API_KEY not set; cannot call the live endpoint")

    from studio.voice import audio as voice_audio
    from studio.voice.asr import transcribe
    from studio.voice.verify import verify

    cases = [
        ("kokoro-82m", "af_heart"),
        ("kokoro-82m", "af_bella"),
        ("kokoro-82m", "bf_emma"),
        ("phonon-31m", "Easton"),
    ]
    out_dir = BACKEND_DIR / "out" / "voice" / "samples"
    out_dir.mkdir(parents=True, exist_ok=True)
    glossary = load_default_glossary()
    spoken = glossary.expand(voices_service.SAMPLE_TEXT).spoken_text

    measurements: dict[str, Any] = {}
    async with InferenceClient(
        base_url,
        api_key=api_key,
        timeout_s=300.0,
        connect_timeout_s=15.0,
        max_retries=2,
    ) as client:
        for model, voice in cases:
            path = out_dir / f"{model}__{voice.replace(' ', '_')}.wav"
            created = False
            if not path.is_file():
                profile = VoiceProfile(model=model, voice=voice, sample_rate=24000, pause_s=0.0)
                pcm, _generated_s = await synthesize_text(client, spoken, profile)
                await asyncio.to_thread(voice_audio.write_wav, path, pcm, 24000)
                created = True
            result = await transcribe(client, path, model="qwen3-asr-1-7b")
            report = verify(spoken, result.text)
            measurements[f"{model}/{voice}"] = {
                "path": str(path),
                "created_this_run": created,
                "heard": result.text,
                "match_ratio": round(report.match_ratio, 4),
                "ok": report.ok,
                "differences": report.to_dict()["omitted"]
                + report.to_dict()["added"]
                + report.to_dict()["substituted"],
            }

    (out_dir / "measurements.json").write_text(json.dumps(measurements, indent=2) + "\n")
    for name, entry in measurements.items():
        assert entry["match_ratio"] >= 0.8, f"{name} misread the sample: {entry}"
