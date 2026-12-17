"""Client guards: no Google host without allow_live; tokens never leak."""

from __future__ import annotations

import pytest

from conftest import TOKEN_MARKER, make_token
from studio.publish import (
    LiveYouTubeDisabled,
    YouTubeAPIError,
    YouTubeClient,
)


@pytest.fixture()
def provider_calls():
    calls = {"count": 0}

    def provider() -> str:
        calls["count"] += 1
        return make_token()

    return calls, provider


def test_base_url_is_required_no_default():
    with pytest.raises(TypeError):
        YouTubeClient(token_provider=make_token)  # type: ignore[call-arg]


@pytest.mark.parametrize(
    "base_url",
    [
        "https://www.googleapis.com",
        "https://youtube.googleapis.com",
        "https://www.youtube.com",
        "http://upload.example.com:8080",
    ],
)
def test_non_loopback_host_raises_live_disabled(base_url):
    with pytest.raises(LiveYouTubeDisabled):
        YouTubeClient(base_url, make_token)


def test_allow_live_permits_construction_but_is_not_used_by_tasks():
    client = YouTubeClient("https://www.googleapis.com", make_token, allow_live=True)
    assert "www.googleapis.com" in repr(client)
    assert TOKEN_MARKER not in repr(client)  # repr never carries credentials
    client.close()


def test_loopback_hosts_accepted():
    for host in ("http://127.0.0.1:9311", "http://localhost:9311"):
        client = YouTubeClient(host, make_token)
        client.close()


def test_repr_never_includes_token(provider_calls):
    calls, provider = provider_calls
    client = YouTubeClient("http://127.0.0.1:9311", provider)
    assert TOKEN_MARKER not in repr(client)
    client.close()


def test_token_fetched_from_callable_per_request(fake, provider_calls):
    calls, provider = provider_calls
    client = YouTubeClient(fake.base_url, provider)
    try:
        # videos.list requires an id filter (research doc §14.5); the empty
        # result is fine — this test is about the token being fetched.
        client.videos_list("snippet", id="fakevid0001")
        assert calls["count"] >= 1
    finally:
        client.close()


def test_error_and_repr_never_contain_token(fake, provider_calls):
    _, provider = provider_calls
    # A malformed token that *contains* the marker: the 401 envelope and any
    # derived error object must not echo it.
    client = YouTubeClient(fake.base_url, lambda: f"garbage-{TOKEN_MARKER}")
    try:
        with pytest.raises(YouTubeAPIError) as excinfo:
            client.videos_list("snippet")
        assert excinfo.value.status_code == 401
        assert excinfo.value.reason == "authError"
        blob = f"{excinfo.value!s} {excinfo.value!r}"
        assert TOKEN_MARKER not in blob
    finally:
        client.close()


def test_request_guard_blocks_non_loopback_urls_without_allow_live():
    client = YouTubeClient("http://127.0.0.1:9311", make_token)
    try:
        # The guard raises before any network I/O happens.
        with pytest.raises(LiveYouTubeDisabled):
            client._request("GET", "https://www.googleapis.com/youtube/v3/videos")  # noqa: SLF001
    finally:
        client.close()


def test_retriable_classification():
    assert YouTubeAPIError(503, "backendError", "global", "").retriable
    assert YouTubeAPIError(500, "internalError", "global", "").retriable
    assert YouTubeAPIError(429, "rateLimitExceeded", "global", "").retriable
    assert not YouTubeAPIError(403, "quotaExceeded", "global", "").retriable
    assert not YouTubeAPIError(400, "badRequest", "global", "").retriable


def test_error_envelope_parsing():
    envelope = {
        "error": {
            "errors": [{"domain": "youtube.quota", "reason": "quotaExceeded", "message": "no"}],
            "code": 403,
            "message": "no",
        }
    }
    error = YouTubeAPIError.from_response(403, envelope)
    assert (error.domain, error.reason, error.status_code) == (
        "youtube.quota",
        "quotaExceeded",
        403,
    )
    assert YouTubeAPIError.from_response(418, None).reason == "unknown"
