"""Client tests: retry policy, error types, endpoint shapes (no network)."""

import httpx
import pytest

from studio.voice.client import (
    InferenceBadResponseError,
    InferenceClient,
    InferenceConnectionError,
    InferenceRateLimitedError,
    InferenceRequestError,
    InferenceServerError,
)

#: Fixture token for MockTransport tests (not a real credential).
TEST_TOKEN = "test-token-123"


def _client(handler, **kwargs) -> InferenceClient:
    return InferenceClient(
        "https://example.test/v1",
        api_key=TEST_TOKEN,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


async def test_speech_returns_audio_bytes():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/audio/speech"
        assert request.headers["authorization"] == f"Bearer {TEST_TOKEN}"
        return httpx.Response(200, content=b"RIFF....WAVE")

    async with _client(handler) as client:
        audio = await client.speech(model="m", voice="v", input="hi")
    assert audio == b"RIFF....WAVE"


async def test_retries_429_then_succeeds():
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] < 3:
            return httpx.Response(429, json={"error": {"message": "slow down"}})
        return httpx.Response(200, content=b"ok")

    async with _client(handler, backoff_base_s=0.0) as client:
        audio = await client.speech(model="m", voice="v", input="hi")
    assert audio == b"ok"
    assert attempts["count"] == 3


async def test_gives_up_after_max_retries_on_5xx():
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        return httpx.Response(503, json={"error": {"message": "unavailable"}})

    async with _client(handler, max_retries=2, backoff_base_s=0.0) as client:
        with pytest.raises(InferenceServerError):
            await client.speech(model="m", voice="v", input="hi")
    assert attempts["count"] == 3  # first attempt + 2 retries


async def test_429_exhausted_raises_rate_limited():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "busy"}})

    async with _client(handler, max_retries=1, backoff_base_s=0.0) as client:
        with pytest.raises(InferenceRateLimitedError):
            await client.speech(model="m", voice="v", input="hi")


async def test_4xx_is_not_retried():
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        return httpx.Response(400, json={"error": {"message": "unknown voice 'x'"}})

    async with _client(handler, backoff_base_s=0.0) as client:
        with pytest.raises(InferenceRequestError) as exc_info:
            await client.speech(model="m", voice="x", input="hi")
    assert attempts["count"] == 1
    assert "unknown voice" in str(exc_info.value)


async def test_connection_error_is_retried_then_raised():
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        raise httpx.ConnectError("refused")

    async with _client(handler, max_retries=2, backoff_base_s=0.0) as client:
        with pytest.raises(InferenceConnectionError):
            await client.speech(model="m", voice="v", input="hi")
    assert attempts["count"] == 3


async def test_error_messages_never_contain_the_key():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": {"message": "boom"}})

    async with _client(handler, max_retries=0) as client:
        with pytest.raises(InferenceServerError) as exc_info:
            await client.speech(model="m", voice="v", input="hi")
    assert TEST_TOKEN not in str(exc_info.value)


async def test_list_models_parses_ids():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        return httpx.Response(200, json={"data": [{"id": "kokoro-82m"}, {"id": "x"}]})

    async with _client(handler) as client:
        models = await client.list_models()
    assert [m.id for m in models] == ["kokoro-82m", "x"]


async def test_list_models_bad_shape_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": True})

    async with _client(handler) as client:
        with pytest.raises(InferenceBadResponseError):
            await client.list_models()


async def test_transcriptions_sends_multipart_with_granularities(tmp_path):
    audio_file = tmp_path / "note.wav"
    audio_file.write_bytes(b"RIFFfake")
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/audio/transcriptions"
        body = request.content.decode("utf-8", "replace")
        seen["body"] = body
        return httpx.Response(200, json={"text": "hello", "words": [], "segments": []})

    async with _client(handler) as client:
        raw = await client.transcriptions(
            model="qwen3-asr-1-7b",
            file_path=str(audio_file),
            response_format="verbose_json",
            word_times=True,
        )
    assert raw["text"] == "hello"
    assert "timestamp_granularities[]" in seen["body"]
    assert "RIFFfake" in seen["body"]
