"""Retake: bounded attempts, best kept, joined audio and timings rebuilt."""

import io
import json
import wave

import httpx
import numpy as np
import pytest

from studio.voice import audio
from studio.voice.client import InferenceClient
from studio.voice.retake import MAX_RETAKES, RetakeVariant, retake_segments
from studio.voice.tts import ScriptSegment, VoiceProfile

RATE = 24000


def _duration_for(text: str) -> float:
    # Deterministic: 0.4 s plus 0.05 s per character (as in test_tts).
    return 0.4 + 0.05 * len(text)


def _tone_wav(duration_s: float, rate: int = RATE) -> bytes:
    samples = int(round(duration_s * rate))
    t = np.arange(samples) / rate
    pcm = (np.sin(2 * np.pi * 440 * t) * 8000).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())
    return buffer.getvalue()


def _clip_duration_s(body: bytes, rate: int = RATE) -> float | None:
    """Duration of the WAV inside a multipart body (stdlib writer: data size
    in the chunk header; 16-bit mono)."""
    wave_at = body.find(b"WAVE")
    if wave_at == -1:
        return None
    riff = body.rfind(b"RIFF", 0, wave_at)
    if riff == -1:
        return None
    data = body.find(b"data", riff)
    if data == -1 or data + 8 > len(body):
        return None
    size = int.from_bytes(body[data + 4 : data + 8], "little")
    return size / (2 * rate)


def _fake_client(spoken_to_asr: dict[str, str]) -> InferenceClient:
    """Speech returns a tone whose duration encodes the input text; the
    transcriptions endpoint decodes the uploaded clip, finds which known text
    it matches, and returns that text's ASR verdict."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/audio/speech"):
            payload = json.loads(request.content)
            return httpx.Response(200, content=_tone_wav(_duration_for(payload["input"])))
        body = request.content
        duration = _clip_duration_s(body)
        if duration is None:
            return httpx.Response(400, json={"error": {"message": "no audio"}})
        for text, asr_text in spoken_to_asr.items():
            if abs(duration - _duration_for(text)) < 0.05:
                return httpx.Response(200, json={"text": asr_text})
        return httpx.Response(400, json={"error": {"message": "unknown clip"}})

    return InferenceClient(
        "https://example.test/v1", api_key="***", transport=httpx.MockTransport(handler)
    )


SEGMENTS = [
    ScriptSegment(id="s1", written="The model is small."),
    ScriptSegment(id="s2", written="It does not move."),
    ScriptSegment(id="s3", written="A n-gram model."),
]


async def test_best_attempt_is_kept_and_joined_audio_rebuilt(tmp_path):
    # s2 is spoken wrong originally ("It does move."); an alternative spoken
    # text is right. The retake must keep the alternative and rebuild offsets.
    original_spoken = "It does move."
    variant_spoken = "It does not move."
    client = _fake_client(
        {
            "The model is small.": "The model is small.",
            original_spoken: "It does move.",
            variant_spoken: "It does not move.",
            "A n-gram model.": "A n-gram model.",
        }
    )
    result = await retake_segments(
        client,
        SEGMENTS,
        VoiceProfile(model="kokoro-82m", voice="af_heart", pause_s=0.3),
        failing_ids=["s2"],
        variants={"s2": [RetakeVariant(spoken=variant_spoken)]},
        out_dir=tmp_path / "retake",
        check_model="qwen3-asr-1-7b",
    )
    assert len(result.attempts) == 2  # original + one alternative
    kept = result.kept["s2"]
    assert kept.spoken == variant_spoken
    assert kept.ok is True
    # Rebuilt timings: s2's samples equal the variant's duration.
    segment = result.result.segments[1]
    assert segment.id == "s2"
    expected_samples = int(round(_duration_for(variant_spoken) * RATE))
    assert segment.end_sample - segment.start_sample == expected_samples
    pcm = audio.decode_pcm(result.result.joined_path, RATE)
    total = sum(
        int(round(_duration_for(t) * RATE))
        for t in ("The model is small.", variant_spoken, "A n-gram model.")
    ) + 2 * int(round(0.3 * RATE))
    assert len(pcm) == total
    assert result.result.duration_s == pytest.approx(total / RATE, abs=1e-6)
    # Kept per-segment WAV exists and matches the kept attempt.
    assert result.result.segment_paths[1].exists()


async def test_attempts_are_bounded_by_max_retakes(tmp_path):
    client = _fake_client({s.written: s.written for s in SEGMENTS})
    result = await retake_segments(
        client,
        SEGMENTS,
        VoiceProfile(model="m", voice="v", pause_s=0.0),
        failing_ids=["s2"],
        variants={
            "s2": [
                RetakeVariant(spoken="alt one text"),
                RetakeVariant(spoken="alt two text"),
                RetakeVariant(spoken="alt three text"),  # over the cap: ignored
            ]
        },
        out_dir=tmp_path / "retake2",
    )
    assert len(result.attempts) == MAX_RETAKES
    assert len(result.kept) == 1
    # Non-failing segments were synthesized (no previous result given).
    assert len(result.result.segments) == 3


async def test_original_preferred_on_tie(tmp_path):
    spoken = "It does not move."
    client = _fake_client({s.written: s.written for s in SEGMENTS})
    result = await retake_segments(
        client,
        SEGMENTS,
        VoiceProfile(model="m", voice="v", pause_s=0.0),
        failing_ids=["s2"],
        variants={"s2": [RetakeVariant(spoken="It does not move.")]},  # same result
        out_dir=tmp_path / "retake3",
    )
    assert result.kept["s2"].spoken == spoken  # original kept on ties
    assert all(not a.kept for a in result.attempts if a is not result.kept["s2"])


async def test_speed_variant_reaches_the_endpoint(tmp_path):
    seen_speeds: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/audio/speech"):
            payload = json.loads(request.content)
            seen_speeds.append(payload.get("speed"))
            return httpx.Response(200, content=_tone_wav(_duration_for(payload["input"])))
        return httpx.Response(200, json={"text": "It does not move."})

    client = InferenceClient(
        "https://example.test/v1", api_key="***", transport=httpx.MockTransport(handler)
    )
    await retake_segments(
        client,
        SEGMENTS,
        VoiceProfile(model="m", voice="v", pause_s=0.0),
        failing_ids=["s2"],
        variants={"s2": [RetakeVariant(speed=1.25)]},
        out_dir=tmp_path / "retake4",
    )
    assert 1.25 in seen_speeds  # the speed variant was synthesized
    assert None in seen_speeds  # the original attempt sent no speed


async def test_unknown_failing_id_rejected(tmp_path):
    client = _fake_client({})
    with pytest.raises(ValueError, match="not in the script"):
        await retake_segments(
            client,
            SEGMENTS,
            VoiceProfile(model="m", voice="v"),
            failing_ids=["nope"],
            variants={},
            out_dir=tmp_path / "retake5",
        )


async def test_previous_result_reused_for_passing_segments(tmp_path):
    from studio.voice.tts import synthesize

    spoken_map = {
        "The model is small.": "The model is small.",
        "It does not move.": "It does not move.",
        "A n-gram model.": "A n-gram model.",
    }
    client = _fake_client(spoken_map)
    previous = await synthesize(
        client,
        SEGMENTS,
        VoiceProfile(model="m", voice="v", pause_s=0.3),
        out_dir=tmp_path / "orig",
    )
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/audio/speech"):
            payload = json.loads(request.content)
            seen.append(payload["input"])
            return httpx.Response(200, content=_tone_wav(_duration_for(payload["input"])))
        return httpx.Response(200, json={"text": "It does not move."})

    client2 = InferenceClient(
        "https://example.test/v1", api_key="***", transport=httpx.MockTransport(handler)
    )
    result = await retake_segments(
        client2,
        SEGMENTS,
        VoiceProfile(model="m", voice="v", pause_s=0.3),
        failing_ids=["s2"],
        variants={},
        out_dir=tmp_path / "retake6",
        previous=previous,
    )
    # Only the failing segment was synthesized again.
    assert seen == ["It does not move."]
    assert len(result.result.segments) == 3
