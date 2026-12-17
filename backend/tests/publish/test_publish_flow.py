"""End-to-end publish flows against the fake server over real HTTP."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from conftest import TOKEN_MARKER, approve
from studio.publish import (
    Approval,
    ApprovalStale,
    JsonFileStore,
)


@pytest.fixture(autouse=True)
def seeded_playlist(fake, http):
    """The default intent targets playlist pl1; the fake rejects unknown ones."""
    http.post(f"{fake.base_url}/__test/seed", json={"playlists": ["pl1"]})


@pytest.fixture()
def store(tmp_path):
    return JsonFileStore(tmp_path / "ops")


def test_happy_path_uploads_exactly_once(
    fake, state, requests, client, publish_run, file_factory, intent_factory, store
):
    files = file_factory()
    intent = intent_factory(files)
    st = publish_run(
        operation_id="op1", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert st.state == "complete"
    assert st.video_id == "fakevid0001"
    assert not st.privacy_mismatch
    snapshot = state()
    assert snapshot["video_count"] == 1  # exactly one video, always
    assert snapshot["videos"][st.video_id]["privacy"] == "private"
    # Captions uploaded and verified; playlist membership exactly once.
    assert len(snapshot["captions"]) == 1
    assert snapshot["captions"][0]["language"] == "en"
    assert len(snapshot["playlist_items"]) == 1
    # Exactly one 201 for the whole upload.
    assert sum(1 for r in requests() if r["status"] == 201) == 1
    # containsSyntheticMedia is echoed on the write response but never listed.
    items = client.videos_list("status", id=st.video_id)
    assert "containsSyntheticMedia" not in items[0]["status"]
    # The token never appears anywhere the fake recorded or exposed.
    blob = str(requests()) + str(snapshot)
    assert TOKEN_MARKER not in blob


@pytest.mark.parametrize(
    "privacy,expected",
    [("private", "private"), ("unlisted", "unlisted"), ("public", "public")],
)
def test_privacy_is_always_sent(
    fake, state, publish_run, file_factory, intent_factory, store, privacy, expected
):
    files = file_factory()
    intent = intent_factory(files, privacy=privacy)
    st = publish_run(
        operation_id="op1", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert st.state == "complete"
    assert st.video_id
    assert state()["videos"][st.video_id]["privacy"] == expected


def test_scheduled_publish(
    fake, state, publish_run, file_factory, intent_factory, store, future_time
):
    files = file_factory()
    intent = intent_factory(files, privacy="private", publish_at=future_time)
    st = publish_run(
        operation_id="op1", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert st.state == "complete"
    snapshot = state()
    assert snapshot["video_count"] == 1
    assert snapshot["videos"][st.video_id]["publish_at"] == future_time.isoformat()


def test_past_publish_at_is_refused_before_sending(
    fake, state, requests, publish_run, file_factory, intent_factory, store
):
    files = file_factory()
    past = datetime.now(UTC) - timedelta(minutes=5)
    intent = intent_factory(files, privacy="private", publish_at=past)
    with pytest.raises(ValueError, match="future"):
        publish_run(
            operation_id="op1", intent=intent, approval=approve(intent), files=files, store=store
        )
    assert state()["video_count"] == 0
    assert requests() == []  # nothing was sent at all


@pytest.mark.parametrize(
    "change",
    ["render_bytes", "title", "privacy", "playlist", "caption_bytes", "approval_digest"],
)
def test_anything_changed_after_approval_sends_nothing(
    fake, state, requests, publish_run, file_factory, intent_factory, store, change
):
    files = file_factory()
    intent = intent_factory(files)
    approval = approve(intent)
    if change == "render_bytes":
        files.render.write_bytes(files.render.read_bytes() + b"trailing-byte")
    elif change == "title":
        intent = replace(intent, title="A new title nobody approved")
    elif change == "privacy":
        intent = replace(intent, privacy="public")
    elif change == "playlist":
        intent = replace(intent, playlist_ids=("pl2",))
    elif change == "caption_bytes":
        assert files.captions is not None
        files.captions.write_bytes(files.captions.read_bytes() + b"MORE\n")
    elif change == "approval_digest":
        approval = Approval(intent_digest="0" * 64, approved_at=datetime.now(UTC))
    with pytest.raises(ApprovalStale):
        publish_run(operation_id="op1", intent=intent, approval=approval, files=files, store=store)
    assert state()["video_count"] == 0
    assert requests() == []  # zero API requests were made


def test_privacy_mismatch_is_flagged(
    fake, publish_run, file_factory, intent_factory, store, set_faults
):
    files = file_factory()
    intent = intent_factory(files, privacy="private")
    set_faults(privacy_override={"privacy": "public"})
    st = publish_run(
        operation_id="op1", intent=intent, approval=approve(intent), files=files, store=store
    )
    # A privacy difference is needs_attention with both values in the message.
    assert st.state == "needs_attention"
    assert st.privacy_mismatch
    assert st.actual_privacy == "public"
    error = st.error or ""
    assert "private" in error and "public" in error


def test_restart_resumes_from_persisted_state(
    fake, state, publish_run, file_factory, intent_factory, store
):
    files = file_factory()
    intent = intent_factory(files)
    approval = approve(intent)
    st = publish_run(operation_id="op1", intent=intent, approval=approval, files=files, store=store)
    assert st.state == "complete"
    # Running the same operation id again is a no-op on terminal state.
    again = publish_run(
        operation_id="op1", intent=intent, approval=approval, files=files, store=store
    )
    assert again.state == "complete"
    assert state()["video_count"] == 1


def test_caption_409_means_done_after_membership_check(
    fake, state, http, publish_run, file_factory, intent_factory, store
):
    # A video that already has the exact track: insert -> 409 -> membership
    # check confirms it -> captions_done, no duplicate track.
    http.post(
        f"{fake.base_url}/__test/seed",
        json={
            "videos": [{"id": "fakevid0001", "privacy": "private"}],
            "playlists": ["pl1"],
            "captions": [{"videoId": "fakevid0001", "language": "en", "name": "studio-captions"}],
        },
    )
    files = file_factory()
    intent = intent_factory(files)
    store.save(
        "op1",
        {
            "operation_id": "op1",
            "state": "processing",
            "video_id": "fakevid0001",
            "intent_digest": intent.digest(),
        },
    )
    st = publish_run(
        operation_id="op1", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert st.state == "complete"
    snapshot = state()
    assert snapshot["video_count"] == 1
    assert len(snapshot["captions"]) == 1  # no duplicate track created


def test_caption_409_without_membership_fails(
    fake, state, publish_run, file_factory, intent_factory, store, set_faults
):
    files = file_factory()
    intent = intent_factory(files)
    set_faults(duplicate_caption={})  # force 409 even though no track exists
    st = publish_run(
        operation_id="op1", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert st.state == "failed"
    assert "no matching track" in (st.error or "")
    snapshot = state()
    assert snapshot["video_count"] == 1  # the video exists; only the caption step failed


def test_playlist_membership_checked_before_insert(
    fake, state, http, publish_run, file_factory, intent_factory, store
):
    http.post(
        f"{fake.base_url}/__test/seed",
        json={
            "videos": [{"id": "fakevid0001", "privacy": "private"}],
            "playlists": ["pl1"],
            "playlist_memberships": [{"playlistId": "pl1", "videoId": "fakevid0001"}],
        },
    )
    files = file_factory()
    intent = intent_factory(files)
    store.save(
        "op1",
        {
            "operation_id": "op1",
            "state": "processing",
            "video_id": "fakevid0001",
            "intent_digest": intent.digest(),
        },
    )
    st = publish_run(
        operation_id="op1", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert st.state == "complete"
    snapshot = state()
    assert snapshot["video_count"] == 1
    assert len(snapshot["playlist_items"]) == 1  # membership kept, nothing added


def test_unapproved_digest_cannot_run(
    fake, state, requests, publish_run, file_factory, intent_factory, store
):
    files = file_factory()
    intent = intent_factory(files)
    stale = Approval(intent_digest="f" * 64, approved_at=datetime.now(UTC))
    with pytest.raises(ApprovalStale):
        publish_run(operation_id="op1", intent=intent, approval=stale, files=files, store=store)
    assert requests() == []
    assert state()["video_count"] == 0
