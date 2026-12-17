"""Failures found in review. Each test states the behaviour the publisher must have."""

from __future__ import annotations

import threading
import time
from dataclasses import replace

import httpx
import pytest

from conftest import api_client, approve
from studio.publish import (
    ClaimConflict,
    JsonFileStore,
    PublishError,
    PublishOperation,
    YouTubeAPIError,
    YouTubeClient,
)
from studio.publish import bulk as bulk_module


class MemoryStore:
    """Behaves like a database row: no file races to hide a concurrency bug.

    Task 5/C: PublishOperation refuses stores without claim/lease at
    construction, so this double implements them the simplest way possible
    (dicts + monotonic expiry). The tests below still prove exactly what
    they proved before: two runners on one operation upload once, and one
    approval uploads once even under two operation ids.
    """

    def __init__(self):
        self.rows = {}
        self._claims: dict[str, str] = {}
        self._leases: dict[str, tuple[str, float]] = {}

    def load(self, key):
        return dict(self.rows[key]) if key in self.rows else None

    def save(self, key, value):
        self.rows[key] = dict(value)

    def claim(
        self,
        intent_digest: str,
        operation_id: str,
        *,
        fresh: bool = False,
        video_id: str | None = None,
        completed: bool = False,
        channel_id: str | None = None,
        render_sha256: str | None = None,
        allow_duplicate_render: bool = False,
    ):
        held = self._claims.get(intent_digest)
        if held is not None and held != operation_id:
            raise ClaimConflict(
                f"intent digest {intent_digest[:12]}… is already claimed by "
                f"operation {held!r}; one approval is one upload"
            )
        self._claims[intent_digest] = operation_id
        return {"operation_id": operation_id, "video_id": video_id, "completed": completed}

    def acquire_lease(self, operation_id: str, holder: str, ttl_s: float = 30.0) -> bool:
        current = self._leases.get(operation_id)
        now = time.monotonic()
        if current is not None and current[0] != holder and current[1] > now:
            return False
        self._leases[operation_id] = (holder, now + ttl_s)
        return True

    def renew_lease(self, operation_id: str, holder: str, ttl_s: float = 30.0) -> bool:
        current = self._leases.get(operation_id)
        now = time.monotonic()
        if current is None or current[0] != holder or current[1] <= now:
            return False
        self._leases[operation_id] = (holder, now + ttl_s)
        return True

    def release_lease(self, operation_id: str, holder: str) -> None:
        current = self._leases.get(operation_id)
        if current is not None and current[0] == holder:
            del self._leases[operation_id]


@pytest.fixture()
def store(tmp_path):
    return JsonFileStore(tmp_path / "ops")


def test_network_loss_after_last_byte_is_never_reported_as_plain_failure(
    monkeypatch, state, publish_run, store, file_factory, intent_factory
):
    """The video exists, so "failed" would invite a second upload."""
    files = file_factory()
    intent = intent_factory(files)
    real = YouTubeClient.put_chunk
    down = {"on": False}

    def put(self, uri, data, start, total):
        if down["on"]:
            raise httpx.ConnectError("down")
        result = real(self, uri, data, start, total)
        if start + len(data) == total:
            down["on"] = True
            raise httpx.ReadError("response lost")
        return result

    real_query = YouTubeClient.query_upload_status

    def query(self, uri, total):
        if down["on"]:
            raise httpx.ConnectError("down")
        return real_query(self, uri, total)

    monkeypatch.setattr(YouTubeClient, "put_chunk", put)
    monkeypatch.setattr(YouTubeClient, "query_upload_status", query)
    result = publish_run(
        operation_id="op", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert state()["video_count"] == 1
    assert result.state == "needs_attention", (result.state, result.error)


def test_resume_refuses_a_different_intent(
    monkeypatch, state, publish_run, store, file_factory, intent_factory
):
    files = file_factory()
    first = intent_factory(files, privacy="public", title="Old title")
    second = replace(first, privacy="private", title="New title")
    real = YouTubeClient.put_chunk

    def crash(self, *args):
        raise KeyboardInterrupt

    monkeypatch.setattr(YouTubeClient, "put_chunk", crash)
    with pytest.raises(KeyboardInterrupt):
        publish_run(
            operation_id="op", intent=first, approval=approve(first), files=files, store=store
        )
    monkeypatch.setattr(YouTubeClient, "put_chunk", real)
    with pytest.raises(PublishError):
        publish_run(
            operation_id="op", intent=second, approval=approve(second), files=files, store=store
        )
    assert state()["video_count"] == 0


def test_wrong_channel_sends_nothing(state, publish_run, store, file_factory, intent_factory):
    files = file_factory()
    intent = intent_factory(files, channel_id="some-other-channel")
    with pytest.raises(PublishError):
        publish_run(
            operation_id="op", intent=intent, approval=approve(intent), files=files, store=store
        )
    assert state()["video_count"] == 0


def test_file_swapped_after_the_hash_check_is_not_uploaded(
    monkeypatch, state, publish_run, store, file_factory, intent_factory
):
    files = file_factory()
    intent = intent_factory(files)
    real = YouTubeClient.create_upload_session

    def swap(self, *args, **kwargs):
        return real(self, *args, **kwargs)

    real_verify = PublishOperation._verify

    def verify(self, st, *, fresh):
        real_verify(self, st, fresh=fresh)
        files.render.write_bytes(b"x" * files.render.stat().st_size)

    monkeypatch.setattr(YouTubeClient, "create_upload_session", swap)
    monkeypatch.setattr(PublishOperation, "_verify", verify)
    try:
        publish_run(
            operation_id="op", intent=intent, approval=approve(intent), files=files, store=store
        )
    except PublishError:
        pass
    assert state()["video_count"] == 0


def test_two_runners_for_one_operation_upload_once(
    fake, token, state, file_factory, intent_factory
):
    store = MemoryStore()
    files = file_factory()
    intent = intent_factory(files)
    gate = threading.Barrier(2, timeout=5)

    class Gated(YouTubeClient):
        def create_upload_session(self, *args, **kwargs):
            try:
                gate.wait()
            except threading.BrokenBarrierError:
                pass
            return super().create_upload_session(*args, **kwargs)

    def go():
        op = PublishOperation(
            operation_id="op",
            intent=intent,
            approval=approve(intent),
            render_path=files.render,
            captions_path=files.captions,
            client=Gated(fake.base_url, lambda: token),
            store=store,
            sleep=lambda s: None,
            max_polls=1,
        )
        try:
            op.run()
        except Exception:
            pass

    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert state()["video_count"] == 1


def test_one_approval_uploads_once_even_under_two_operation_ids(
    state, publish_run, store, file_factory, intent_factory
):
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    for operation_id in ("first", "second"):
        try:
            publish_run(
                operation_id=operation_id,
                intent=intent,
                approval=approve(intent),
                files=files,
                store=store,
            )
        except PublishError:
            pass
    assert state()["video_count"] == 1


def test_privacy_mismatch_needs_attention(
    publish_run, store, file_factory, intent_factory, monkeypatch
):
    files = file_factory()
    intent = intent_factory(files, playlist_ids=())
    real = YouTubeClient.videos_list

    def listed(self, parts, **params):
        items = real(self, parts, **params)
        for item in items:
            if "status" in item:
                item["status"]["privacyStatus"] = "public"
        return items

    monkeypatch.setattr(YouTubeClient, "videos_list", listed)
    result = publish_run(
        operation_id="op", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert result.state == "needs_attention"


def test_bulk_network_error_reports_that_video_and_continues(fake, token, monkeypatch):
    client = api_client(fake, token)
    video = {"snippet": {"title": "t", "description": "d", "tags": ["a"], "categoryId": "27"}}
    plan = bulk_module.prepare([{"id": "a", **video}, {"id": "b", **video}], "append", "!")
    monkeypatch.setattr(
        client,
        "videos_list",
        lambda parts, id: (
            (_ for _ in ()).throw(httpx.ConnectError("down")) if id == "a" else [video]
        ),
    )
    monkeypatch.setattr(client, "videos_update", lambda body, parts: {})
    report = bulk_module.apply(plan, plan.digest(), client)
    assert [r.outcome for r in report.results] == ["failed", "ok"]


def test_bulk_prepare_rejects_results_over_youtube_limits():
    """Item 11: prepare() refuses a plan whose result exceeds the limits,
    before the owner approves something that could only 400 at apply time."""
    video = {
        "id": "a",
        "snippet": {
            "title": "t",
            "description": "d" * 5000,  # append pushes it to 5001
            "tags": ["a"],
            "categoryId": "27",
        },
    }
    with pytest.raises(ValueError, match="description"):
        bulk_module.prepare([video], "append", "!")
    long_tags = {"id": "a", "snippet": {"title": "t", "description": "d", "categoryId": "27"}}
    long_tags["snippet"]["tags"] = ["x" * 60] * 9  # 9*60 + 8 commas > 500
    with pytest.raises(ValueError, match="tags"):
        bulk_module.prepare([long_tags], "replace", "d")


def test_chunk_failures_with_working_status_queries_are_bounded(
    monkeypatch, state, publish_run, store, file_factory, intent_factory, requests
):
    """Item 14: a successful status query must not reset the give-up counter,
    or chunk uploads that keep failing while status queries work loop forever.
    """
    files = file_factory()
    intent = intent_factory(files)

    def put(self, uri, data, start, total):
        raise YouTubeAPIError(500, "internalError", "global", "backend failure")

    monkeypatch.setattr(YouTubeClient, "put_chunk", put)
    result = publish_run(
        operation_id="op",
        intent=intent,
        approval=approve(intent),
        files=files,
        store=store,
        max_retries=3,
    )
    assert result.state == "failed"  # nothing was sent: no video may exist
    assert state()["video_count"] == 0
    queries = [r for r in requests() if (r["content_range"] or "").startswith("bytes */")]
    assert len(queries) <= 10  # bounded rounds, not an endless loop


def test_stalled_final_chunk_with_possible_last_byte_is_needs_attention(
    monkeypatch, state, publish_run, store, file_factory, intent_factory
):
    """Item 14: giving up after the last byte may have been sent is
    needs_attention, never a plain failure that invites a second upload."""
    files = file_factory()  # 512 KiB: two chunks; the second is the last
    total = files.render.stat().st_size
    intent = intent_factory(files, playlist_ids=())
    real = YouTubeClient.put_chunk

    def put(self, uri, data, start, end_total):
        if start == total - 256 * 1024:
            raise YouTubeAPIError(500, "internalError", "global", "backend failure")
        return real(self, uri, data, start, end_total)

    monkeypatch.setattr(YouTubeClient, "put_chunk", put)
    result = publish_run(
        operation_id="op",
        intent=intent,
        approval=approve(intent),
        files=files,
        store=store,
        max_retries=3,
    )
    assert result.state == "needs_attention"
    assert state()["video_count"] == 0


def test_saved_state_without_intent_digest_is_refused(
    state, publish_run, store, file_factory, intent_factory
):
    """Item 15: a saved state with no intent digest is refused, not adopted;
    no such states exist in production."""
    files = file_factory()
    intent = intent_factory(files)
    store.save("op", {"operation_id": "op", "state": "uploading", "received_bytes": 0})
    with pytest.raises(PublishError):
        publish_run(
            operation_id="op", intent=intent, approval=approve(intent), files=files, store=store
        )
    with pytest.raises(PublishError):
        publish_run(
            operation_id="op",
            intent=intent,
            approval=approve(intent),
            files=files,
            store=store,
            resume=True,
        )
    assert state()["video_count"] == 0


def test_auth_failure_mid_upload_then_resume_yields_one_video(
    monkeypatch, state, publish_run, store, file_factory, intent_factory
):
    """Item 16 (part 1 item 2): an auth failure in the middle of an upload
    halts without a video; resume() continues the same session and ends
    with exactly one video."""
    files = file_factory(render_size=768 * 1024)  # three chunks
    intent = intent_factory(files, playlist_ids=())
    real = YouTubeClient.put_chunk
    calls = {"n": 0}

    def put(self, uri, data, start, total):
        calls["n"] += 1
        if calls["n"] == 2:  # the middle chunk fails with 401
            raise YouTubeAPIError(401, "authError", "global", "token expired")
        return real(self, uri, data, start, total)

    monkeypatch.setattr(YouTubeClient, "put_chunk", put)
    first = publish_run(
        operation_id="op", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert first.state == "failed"  # mid-upload, so no video may exist
    assert state()["video_count"] == 0
    second = publish_run(
        operation_id="op",
        intent=intent,
        approval=approve(intent),
        files=files,
        store=store,
        resume=True,
    )
    assert second.state == "complete", (second.state, second.error)
    assert second.video_id
    assert state()["video_count"] == 1


def test_playlist_membership_reads_past_the_first_page(
    fake, http, state, publish_run, store, file_factory, intent_factory
):
    """Item 9: the fake paginates at YouTube's default page size (5), and the
    membership check uses the videoId filter and reads every page: a video
    that is already a member beyond the first page is found, not re-inserted."""
    http.post(
        f"{fake.base_url}/__test/seed",
        json={
            "playlists": ["pl1"],
            "videos": [{"id": "fakevid0001", "privacy": "private"}],
            "playlist_memberships": [
                {"playlistId": "pl1", "videoId": f"filler{i}"} for i in range(5)
            ]
            + [{"playlistId": "pl1", "videoId": "fakevid0001"}],
        },
    )
    files = file_factory()
    intent = intent_factory(files)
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
    assert len(snapshot["playlist_items"]) == 6  # 5 fillers + the member: no insert
    assert len(snapshot["captions"]) == 1


def test_captions_list_reads_every_page(fake, client, http, state):
    """Item 9: captions.list paginates too; the client must walk all pages."""
    http.post(
        f"{fake.base_url}/__test/seed",
        json={
            "videos": [{"id": "fakevid0001"}],
            "captions": [
                {"videoId": "fakevid0001", "language": "en", "name": f"track{i}"} for i in range(7)
            ],
        },
    )
    tracks = client.captions_list("fakevid0001")
    assert len(tracks) == 7
    log = http.get(f"{fake.base_url}/__test/requests").json()["requests"]
    paged = [r for r in log if r["path"] == "/youtube/v3/captions"]
    assert any(r["query"].get("pageToken") for r in paged)  # a second page was read


def test_bulk_retry_recognises_an_edit_that_already_landed(fake, token, monkeypatch):
    client = api_client(fake, token)
    before = {"title": "t", "description": "d", "tags": ["a"], "categoryId": "27"}
    live = {"snippet": dict(before)}
    plan = bulk_module.prepare([{"id": "a", "snippet": before}], "append", "!")

    def update(body, parts):
        live["snippet"] = body["snippet"]
        raise httpx.ReadError("response lost")

    monkeypatch.setattr(client, "videos_list", lambda parts, id: [live])
    monkeypatch.setattr(client, "videos_update", update)
    report = bulk_module.apply(plan, plan.digest(), client)
    again = bulk_module.retry_failures(report, plan, plan.digest(), client)
    assert [r.outcome for r in again.results] == ["ok"]
