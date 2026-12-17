"""Fixtures for publisher tests: fake server, files, intents, operations.

Publishing tests never touch the database, so this conftest overrides the
root capture conftest's autouse database fixtures with no-ops.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_youtube import FakeYouTube  # noqa: E402

from studio.publish import (  # noqa: E402
    Approval,
    PublishIntent,
    PublishOperation,
    YouTubeClient,
    hash_file,
)

#: Distinctive marker appended to the fake token so leak assertions can
#: search captured logs/errors/stdout for it.
TOKEN_MARKER = "fake-token-marker-9f3a"

WEBVTT = (
    b"WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nHello world\n\n"
    b"00:00:02.000 --> 00:00:04.000\nSecond cue\n"
)


# --- override the root conftest's database fixtures (publish needs no DB) ---


@pytest.fixture(scope="session", autouse=True)
def _apply_migrations() -> Any:  # noqa: D103 - override of root conftest fixture
    yield None


@pytest.fixture(autouse=True)
def _clean_tables() -> Any:  # noqa: D103 - override of root conftest fixture
    yield None


# --- fake server / client ----------------------------------------------------


@pytest.fixture()
def fake():
    server = FakeYouTube().start()
    try:
        yield server
    finally:
        server.stop()


def make_token() -> str:
    return f"fake-chan1-youtube,youtube.upload,youtube.force-ssl,{TOKEN_MARKER}"


@pytest.fixture()
def token() -> str:
    return make_token()


@pytest.fixture()
def http(fake):
    import httpx

    with httpx.Client(base_url=fake.base_url, timeout=10.0) as client:
        yield client


def api_client(fake, token: str) -> YouTubeClient:
    return YouTubeClient(fake.base_url, lambda: token)


@pytest.fixture()
def client(fake, token):
    youtube_client = api_client(fake, token)
    try:
        yield youtube_client
    finally:
        youtube_client.close()


# --- files / intents / approvals ---------------------------------------------


@pytest.fixture()
def file_factory(tmp_path):
    def make(render_size: int = 512 * 1024, captions: bool = True, name: str = "case"):
        render = tmp_path / f"{name}-render.mp4"
        block = b"fake-mp4-bytes!"
        render.write_bytes((block * (render_size // len(block) + 1))[:render_size])
        caps: Path | None = None
        if captions:
            caps = tmp_path / f"{name}-captions.vtt"
            caps.write_bytes(WEBVTT)
        return SimpleNamespace(
            render=render,
            captions=caps,
            render_sha=hash_file(render),
            captions_sha=hash_file(caps) if caps else None,
        )

    return make


@pytest.fixture()
def intent_factory(file_factory):
    def make(files, **overrides):
        fields: dict[str, Any] = {
            "revision_id": "rev-0001",
            "render_sha256": files.render_sha,
            "captions_sha256": files.captions_sha,
            "title": "Understanding the publisher",
            "description": "A short explainer.",
            "tags": ["publisher", "youtube"],
            "category_id": "27",
            "language": "en",
            "channel_id": "chan1",
            "privacy": "private",
            "publish_at": None,
            "playlist_ids": ("pl1",),
            "contains_synthetic_media": True,
        }
        fields.update(overrides)
        return PublishIntent(**fields)

    return make


def approve(intent: PublishIntent) -> Approval:
    return Approval(intent_digest=intent.digest(), approved_at=datetime.now(UTC))


@pytest.fixture()
def intent(file_factory, intent_factory):
    """A default in-limits intent built from a fresh render/caption pair."""
    return intent_factory(file_factory())


@pytest.fixture()
def future_time() -> datetime:
    return datetime.now(UTC) + timedelta(hours=2)


# --- operation runner ---------------------------------------------------------


@pytest.fixture()
def publish_run(fake, token):
    """Run one operation to completion against the fake; returns final state.

    The default sleep advances the fake's *virtual* clock, so processing
    timelines and backoff behave deterministically without real waits.
    """

    def run(
        *,
        operation_id: str,
        intent: PublishIntent,
        approval: Approval,
        files,
        store,
        chunk_size: int = 256 * 1024,
        poll_interval_s: float = 5.0,
        sleep=None,
        resume: bool = False,
        **kwargs: Any,
    ):
        import httpx

        if sleep is None:

            def sleep(seconds: float) -> None:
                httpx.post(
                    f"{fake.base_url}/__test/clock/advance",
                    json={"seconds": max(seconds, 1.0)},
                    timeout=10.0,
                )

        youtube_client = api_client(fake, token)
        operation = PublishOperation(
            operation_id=operation_id,
            intent=intent,
            approval=approval,
            render_path=files.render,
            captions_path=files.captions,
            client=youtube_client,
            store=store,
            chunk_size=chunk_size,
            sleep=sleep,
            poll_interval_s=poll_interval_s,
            **kwargs,
        )
        try:
            return operation.resume() if resume else operation.run()
        finally:
            youtube_client.close()

    return run


@pytest.fixture()
def requests(fake):
    def get(since: int = 0):
        import httpx

        response = httpx.get(f"{fake.base_url}/__test/requests", params={"since": since})
        response.raise_for_status()
        all_items = response.json()["requests"]
        # Test-harness calls (state/requests/seed/faults/clock) are not part
        # of the API traffic under test.
        items = [r for r in all_items if not r["path"].startswith("/__test/")]
        return items

    return get


@pytest.fixture()
def state(fake):
    def get():
        import httpx

        response = httpx.get(f"{fake.base_url}/__test/state")
        response.raise_for_status()
        return response.json()

    return get


@pytest.fixture()
def advance(fake):
    def go(seconds: float):
        import httpx

        response = httpx.post(f"{fake.base_url}/__test/clock/advance", json={"seconds": seconds})
        response.raise_for_status()

    return go


@pytest.fixture()
def set_faults(fake):
    def go(**faults):
        import httpx

        response = httpx.post(f"{fake.base_url}/__test/faults", json={"set": faults})
        response.raise_for_status()

    return go
