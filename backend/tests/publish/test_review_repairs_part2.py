"""Regression tests for review items 6, 8 and 13 (publisher repairs, part 2).

Each test states behaviour the publisher must have after the part-2 repairs:
single-handle hashing/uploading, post-upload resilience, session-URI host
allowlist.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from conftest import approve
from studio.publish import (
    JsonFileStore,
    LiveYouTubeDisabled,
    PublishError,
    PublishOperation,
    YouTubeClient,
)


@pytest.fixture()
def store(tmp_path):
    return JsonFileStore(tmp_path / "ops")


def test_deleted_render_and_passed_publish_at_do_not_fail_remaining_steps(
    fake, state, http, publish_run, store, file_factory, intent_factory
):
    """Item 8: once the video id is known, the caption and playlist steps do
    not depend on the local render file or on the schedule still being ahead.
    """
    http.post(f"{fake.base_url}/__test/seed", json={"playlists": ["pl1"]})
    past = datetime.now(UTC) - timedelta(hours=1)
    files = file_factory()
    intent = intent_factory(files, privacy="private", publish_at=past)
    http.post(
        f"{fake.base_url}/__test/seed",
        json={
            "videos": [{"id": "fakevid0001", "privacy": "private", "publish_at": past.isoformat()}]
        },
    )
    # A crash after the upload finished: the video exists, the render is gone
    # and the approved schedule has passed.
    files.render.unlink()
    store.save(
        "op",
        {
            "operation_id": "op",
            "state": "processing",
            "video_id": "fakevid0001",
            "intent_digest": intent.digest(),
        },
    )
    st = publish_run(
        operation_id="op", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert st.state == "complete", (st.state, st.error)
    snapshot = state()
    assert len(snapshot["captions"]) == 1  # captions still uploaded
    assert len(snapshot["playlist_items"]) == 1  # playlist step still ran


def test_caption_swapped_after_the_hash_check_is_not_uploaded(
    monkeypatch, state, publish_run, store, file_factory, intent_factory
):
    """Item 6 for captions: hash and send from one handle; a swap after the
    approval check must not be uploaded."""
    files = file_factory()
    intent = intent_factory(files)
    real_verify = PublishOperation._verify

    def verify(self, st, *, fresh):
        real_verify(self, st, fresh=fresh)
        assert files.captions is not None
        files.captions.write_bytes(b"WEBVTT\n\nswapped-after-approval\n")

    monkeypatch.setattr(PublishOperation, "_verify", verify)
    with pytest.raises(PublishError):
        publish_run(
            operation_id="op", intent=intent, approval=approve(intent), files=files, store=store
        )
    assert len(state()["captions"]) == 0  # the swapped bytes never landed


def test_live_session_uri_host_must_be_loopback_or_the_base_url_host():
    """Item 13: even with allow_live, a session URI on another host is
    refused before the token provider is called."""
    calls = {"count": 0}

    def provider() -> str:
        calls["count"] += 1
        return "fake-chan1-youtube"

    client = YouTubeClient("https://www.googleapis.com", provider, allow_live=True)
    try:
        with pytest.raises(LiveYouTubeDisabled):
            client._request("PUT", "https://evil.example/upload")  # noqa: SLF001
        assert calls["count"] == 0  # refused before the token was fetched
    finally:
        client.close()
