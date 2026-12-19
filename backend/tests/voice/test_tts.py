"""TTS synthesis: per-segment WAVs, joined offsets, pauses, span mapping.

Uses an httpx MockTransport that returns deterministic tone WAVs whose
duration depends on the input text, so expected offsets are exact.
"""

import io
import json
import wave

import httpx
import numpy as np
import pytest

from studio.voice import audio
from studio.voice.client import InferenceClient
from studio.voice.glossary import Glossary
from studio.voice.tts import ScriptSegment, VoiceProfile, global_written_spans, synthesize

RATE = 24000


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


def _duration_for(text: str) -> float:
    # Deterministic: 0.4 s plus 0.05 s per character.
    return 0.4 + 0.05 * len(text)


def _fake_client() -> InferenceClient:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        return httpx.Response(200, content=_tone_wav(_duration_for(payload["input"])))

    return InferenceClient(
        "https://example.test/v1", api_key="***", transport=httpx.MockTransport(handler)
    )


async def test_synthesize_offsets_and_pauses(tmp_path):
    glossary = Glossary.from_pairs([("PLE", "P L E")])
    segments = [
        ScriptSegment(id="s1", written="The PLE is small."),
        ScriptSegment(id="s2", written="A n-gram model."),
    ]
    profile = VoiceProfile(model="kokoro-82m", voice="af_heart", pause_s=0.3)
    result = await synthesize(
        _fake_client(), segments, profile, glossary=glossary, out_dir=tmp_path
    )

    spoken = ["The P L E is small.", "A n-gram model."]
    durations = [_duration_for(text) for text in spoken]
    expected_start_0 = 0
    expected_end_0 = int(round(durations[0] * RATE))
    pause = int(round(0.3 * RATE))
    expected_start_1 = expected_end_0 + pause
    expected_end_1 = expected_start_1 + int(round(durations[1] * RATE))

    assert len(result.segments) == 2
    first, second = result.segments
    assert (first.start_sample, first.end_sample) == (expected_start_0, expected_end_0)
    assert (second.start_sample, second.end_sample) == (expected_start_1, expected_end_1)
    assert abs(first.start_s - 0.0) < 1e-9
    assert abs(second.start_s - (durations[0] + 0.3)) < 0.01
    # No trailing pause: total is exactly the end of the last segment.
    total_samples = expected_end_1
    assert abs(result.duration_s - total_samples / RATE) < 1e-6
    # Joined file exists and is the standard WAV our writer produces.
    assert result.joined_path.exists()
    pcm = audio.decode_pcm(result.joined_path, RATE)
    assert len(pcm) == total_samples
    # Per-segment WAVs exist too.
    assert all(path.exists() for path in result.segment_paths)


async def test_no_trailing_pause_and_single_segment(tmp_path):
    segments = [ScriptSegment(id="only", written="Hello there.")]
    profile = VoiceProfile(model="m", voice="v", pause_s=0.3)
    result = await synthesize(_fake_client(), segments, profile, out_dir=tmp_path)
    expected = int(round(_duration_for("Hello there.") * RATE))
    assert result.segments[0].end_sample == expected
    pcm = audio.decode_pcm(result.joined_path, RATE)
    assert len(pcm) == expected


async def test_explicit_spoken_text_skips_glossary(tmp_path):
    glossary = Glossary.from_pairs([("PLE", "P L E")])
    segments = [ScriptSegment(id="s", written="The PLE", spoken="The P L E")]
    profile = VoiceProfile(model="m", voice="v", pause_s=0.0)
    result = await synthesize(
        _fake_client(), segments, profile, glossary=glossary, out_dir=tmp_path
    )
    assert result.segments[0].spoken == "The P L E"
    assert result.segments[0].expansion is None


async def test_global_written_spans_maps_words_to_tokens(tmp_path):
    glossary = Glossary.from_pairs([("PLE", "P L E")])
    segments = [
        ScriptSegment(id="s1", written="The PLE is small."),
        ScriptSegment(id="s2", written="It works."),
    ]
    profile = VoiceProfile(model="m", voice="v", pause_s=0.0)
    result = await synthesize(
        _fake_client(), segments, profile, glossary=glossary, out_dir=tmp_path
    )
    spans = global_written_spans(result)
    written = "The PLE is small. It works.".split()
    assert len(spans) == len(written)
    ple_span = spans[1]
    assert (ple_span.spoken_start, ple_span.spoken_end) == (1, 4)  # P L E -> one "ple"
    # Second segment offsets by segment 1's CANONICAL token count: "The P L E
    # is small." normalizes to the(0) ple(1..3) is(2) small(3) -> 4 tokens, so
    # segment 2's "works." sits at canonical source index 4 + 1 = 5.
    works_span = spans[-1]
    assert works_span.written_surface == "works."
    assert works_span.spoken_start == 4 + 1


async def test_empty_segments_rejected(tmp_path):
    profile = VoiceProfile(model="m", voice="v")
    with pytest.raises(ValueError):
        await synthesize(_fake_client(), [], profile, out_dir=tmp_path)


# --- speed passthrough -------------------------------------------------------------


async def test_speed_is_sent_only_when_not_default(tmp_path):
    payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payloads.append(json.loads(request.content))
        return httpx.Response(
            200, content=_tone_wav(_duration_for(json.loads(request.content)["input"]))
        )

    client = InferenceClient(
        "https://example.test/v1", api_key="***", transport=httpx.MockTransport(handler)
    )
    segments = [ScriptSegment(id="s", written="Hello there.")]
    await synthesize(client, segments, VoiceProfile(model="m", voice="v"), out_dir=tmp_path / "a")
    await synthesize(
        client,
        segments,
        VoiceProfile(model="m", voice="v", speed=1.25),
        out_dir=tmp_path / "b",
    )
    assert "speed" not in payloads[0]
    assert payloads[1]["speed"] == 1.25
