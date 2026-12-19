"""Async HTTP client for the OpenAI-compatible inference endpoint (TTS + ASR).

Base URL comes from settings/env (STUDIO_INFERENCE_BASE_URL); the API key comes from
LLMC_API_KEY. The key is never printed, logged or embedded in exception messages.

Retry policy: bounded exponential backoff with jitter on 429, 5xx and
connection/timeout errors. Other 4xx responses are raised immediately (they will
not fix themselves). ``Retry-After`` is honoured up to a cap.
"""

from __future__ import annotations

import asyncio
import io
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx


class InferenceError(Exception):
    """Base class for inference endpoint failures. Never contains the API key."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class InferenceConnectionError(InferenceError):
    """Could not reach the endpoint (DNS, refused, reset)."""


class InferenceTimeoutError(InferenceError):
    """The endpoint accepted the connection but did not answer in time."""


class InferenceRateLimitedError(InferenceError):
    """HTTP 429; raised only after retries are exhausted."""


class InferenceServerError(InferenceError):
    """HTTP 5xx; raised only after retries are exhausted."""


class InferenceRequestError(InferenceError):
    """HTTP 4xx other than 429: bad request, unknown voice, unknown model, ..."""


class InferenceBadResponseError(InferenceError):
    """A 200 response that is not the expected shape (not JSON, missing fields)."""


@dataclass(frozen=True)
class ModelInfo:
    id: str
    owned_by: str | None = None


def _error_message(response: httpx.Response) -> str:
    """Best-effort extraction of the server's error message (OpenAI error shape)."""
    try:
        body = response.json()
    except ValueError:
        text = response.text[:300]
        return f"HTTP {response.status_code}: {text}" if text else f"HTTP {response.status_code}"
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            return f"HTTP {response.status_code}: {error['message']}"
        if isinstance(error, str) and error:
            return f"HTTP {response.status_code}: {error}"
    return f"HTTP {response.status_code}"


class InferenceClient:
    """Small async client for POST /audio/speech, /audio/transcriptions, GET /models.

    Parameters
    ----------
    base_url:
        OpenAI-compatible base URL, e.g. ``https://host/v1``. No trailing slash needed.
    api_key:
        Bearer token for the endpoint (from LLMC_API_KEY). Sent only as the
        Authorization header; never logged or embedded in errors.
    timeout_s / connect_timeout_s:
        Read and connect timeouts in seconds.
    max_retries:
        Retries after the first attempt on retryable failures (429, 5xx, connection,
        timeout). ``max_retries=0`` disables retrying.
    transport:
        Optional ``httpx.AsyncBaseTransport`` (used by tests to avoid the network).
    """

    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        *,
        timeout_s: float = 300.0,
        connect_timeout_s: float = 10.0,
        max_retries: int = 3,
        backoff_base_s: float = 0.5,
        backoff_max_s: float = 8.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        self._base_url = base_url.rstrip("/")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        timeout = httpx.Timeout(timeout_s, connect=connect_timeout_s)
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers=headers,
            timeout=timeout,
            transport=transport,
        )
        self._max_retries = max_retries
        self._backoff_base_s = backoff_base_s
        self._backoff_max_s = backoff_max_s

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> InferenceClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    # -- retry loop ---------------------------------------------------------------

    def _retryable_exception(self, exc: Exception) -> bool:
        return isinstance(exc, (httpx.ConnectError, httpx.TimeoutException))

    def _retryable_status(self, status: int) -> bool:
        return status == 429 or status >= 500

    def _raise_for_status(self, response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        message = _error_message(response)
        status = response.status_code
        if status == 429:
            raise InferenceRateLimitedError(message, status=status)
        if status >= 500:
            raise InferenceServerError(message, status=status)
        raise InferenceRequestError(message, status=status)

    async def _sleep_backoff(self, attempt: int, retry_after: str | None) -> None:
        if retry_after:
            try:
                delay = min(float(retry_after), self._backoff_max_s)
            except ValueError:
                delay = 0.0
        else:
            delay = min(self._backoff_base_s * (2**attempt), self._backoff_max_s)
        delay += random.uniform(0.0, delay * 0.25)
        await asyncio.sleep(delay)

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.request(method, path, **kwargs)
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                last_error = exc
                if attempt >= self._max_retries:
                    break
                await self._sleep_backoff(attempt, None)
                continue
            if self._retryable_status(response.status_code):
                if attempt >= self._max_retries:
                    self._raise_for_status(response)
                await self._sleep_backoff(attempt, response.headers.get("retry-after"))
                continue
            self._raise_for_status(response)
            return response
        if isinstance(last_error, httpx.TimeoutException):
            raise InferenceTimeoutError(str(last_error) or "timeout") from last_error
        raise InferenceConnectionError("could not reach inference endpoint") from last_error

    # -- endpoints ------------------------------------------------------------------

    async def list_models(self) -> list[ModelInfo]:
        response = await self._request("GET", "/models")
        try:
            body = response.json()
            data = body["data"]
        except (ValueError, KeyError, TypeError) as exc:
            raise InferenceBadResponseError("GET /models: unexpected body") from exc
        models = []
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                models.append(ModelInfo(id=item["id"], owned_by=item.get("owned_by")))
        return models

    async def speech(
        self,
        *,
        model: str,
        voice: str,
        input: str,
        response_format: str = "wav",
        speed: float | None = None,
    ) -> bytes:
        """POST /audio/speech; returns the raw audio bytes.

        ``speed`` (when the model honours it; observed for kokoro-82m on the
        development endpoint) scales the speaking rate.
        """
        payload: dict[str, Any] = {
            "model": model,
            "voice": voice,
            "input": input,
            "response_format": response_format,
        }
        if speed is not None:
            payload["speed"] = speed
        response = await self._request("POST", "/audio/speech", json=payload)
        if not response.content:
            raise InferenceBadResponseError("audio/speech returned an empty body")
        return response.content

    async def transcriptions(
        self,
        *,
        model: str,
        file_path: str,
        response_format: str = "verbose_json",
        word_times: bool = False,
        language: str | None = None,
    ) -> dict[str, Any] | bytes:
        """POST /audio/transcriptions (multipart). Returns parsed JSON for JSON
        response formats, otherwise the raw bytes.

        ``word_times`` asks for word-level timestamps. Only one granularity
        value is sent: httpx 0.29 AsyncClient cannot build a multipart body from
        duplicate fields (list-valued ``data`` raises at send time), and servers
        default to segment times when nothing is asked.
        """
        fields: dict[str, str] = {
            "model": model,
            "response_format": response_format,
        }
        if word_times:
            fields["timestamp_granularities[]"] = "word"
        if language:
            fields["language"] = language
        payload_bytes = await asyncio.to_thread(Path(file_path).read_bytes)
        files = {"file": (Path(file_path).name, io.BytesIO(payload_bytes))}
        response = await self._request("POST", "/audio/transcriptions", data=fields, files=files)
        if response_format in ("json", "verbose_json"):
            try:
                return response.json()
            except ValueError as exc:
                raise InferenceBadResponseError("transcriptions returned a non-JSON body") from exc
        return response.content
