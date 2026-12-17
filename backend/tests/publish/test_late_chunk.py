"""A chunk of the stopped process that arrives after the new one asked for the position.

Seen on GitHub on 2026-12-17: the app was stopped in the middle of an upload,
the restarted app queried the position, the old chunk landed, and the next
chunk was refused as noncontiguous. The upload then failed for good.
"""

from __future__ import annotations

import pytest

from conftest import approve
from studio.publish import JsonFileStore
from studio.publish.client import YouTubeClient
from studio.publish.errors import YouTubeAPIError

CHUNK = 256 * 1024


@pytest.fixture(autouse=True)
def seeded_playlist(fake, http):
    http.post(f"{fake.base_url}/__test/seed", json={"playlists": ["pl1"]})


@pytest.mark.parametrize("size", [3 * CHUNK + 17, CHUNK], ids=["middle", "whole_file"])
def test_late_chunk_of_the_old_process_does_not_end_the_upload(
    size, fake, state, client, publish_run, file_factory, intent_factory, tmp_path, monkeypatch
):
    files = file_factory(render_size=size)
    intent = intent_factory(files)
    real_query = YouTubeClient.query_upload_status
    landed: list[int] = []

    def query_then_late_chunk(self, session_uri, total):
        status = real_query(self, session_uri, total)
        if not landed:
            landed.append(1)
            client.put_chunk(session_uri, files.render.read_bytes()[:CHUNK], 0, total)
        return status

    monkeypatch.setattr(YouTubeClient, "query_upload_status", query_then_late_chunk)
    result = publish_run(
        operation_id="late",
        intent=intent,
        approval=approve(intent),
        files=files,
        store=JsonFileStore(tmp_path / "ops"),
    )
    assert landed
    assert result.state == "complete", result.error
    assert state()["video_count"] == 1


def test_a_refusal_without_progress_still_ends_the_upload(
    fake, state, publish_run, file_factory, intent_factory, tmp_path, monkeypatch
):
    files = file_factory(render_size=2 * CHUNK)
    intent = intent_factory(files)
    calls: list[int] = []

    def refuse(self, session_uri, data, start, total, **kwargs):
        calls.append(start)
        raise YouTubeAPIError(400, "invalid", "youtube.upload", "refused")

    monkeypatch.setattr(YouTubeClient, "put_chunk", refuse)
    result = publish_run(
        operation_id="refused",
        intent=intent,
        approval=approve(intent),
        files=files,
        store=JsonFileStore(tmp_path / "ops"),
    )
    assert calls == [0]
    assert result.state == "failed"
    assert "chunk upload failed: invalid" in result.error
    assert state()["video_count"] == 0
