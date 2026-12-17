"""Every fault in research doc section 14.7, asserted over real HTTP."""

from __future__ import annotations

import pytest

from conftest import approve
from studio.publish import JsonFileStore, YouTubeAPIError


@pytest.fixture(autouse=True)
def seeded_playlist(fake, http):
    """The default intent targets playlist pl1; the fake rejects unknown ones."""
    http.post(f"{fake.base_url}/__test/seed", json={"playlists": ["pl1"]})


@pytest.fixture()
def store(tmp_path):
    return JsonFileStore(tmp_path / "ops")


def run(publish_run, store, file_factory, intent_factory, **kwargs):
    files = file_factory()
    intent = intent_factory(files)
    return publish_run(
        operation_id="op1",
        intent=intent,
        approval=approve(intent),
        files=files,
        store=store,
        **kwargs,
    )


# --- upload faults -----------------------------------------------------------


def test_drop_mid_chunk_resumes_without_overlap(
    fake, state, requests, publish_run, store, file_factory, intent_factory, set_faults
):
    set_faults(drop_mid_chunk={"after_bytes": 1000, "times": 1})
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "complete"
    assert state()["video_count"] == 1
    log = requests()
    dropped = [
        r for r in log if r["status"] == 0 and (r["content_range"] or "").startswith("bytes ")
    ]
    assert len(dropped) == 1  # the connection was cut mid-body
    status_queries = [r for r in log if (r["content_range"] or "").startswith("bytes */")]
    assert status_queries  # a status query re-anchored the resume
    # The retried chunk started exactly at the server-confirmed position (0).
    chunk_puts = [r for r in log if (r["content_range"] or "").startswith("bytes 0-")]
    assert len(chunk_puts) == 2


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_transient_5xx_backs_off_then_completes(
    fake, state, publish_run, store, file_factory, intent_factory, set_faults, status
):
    set_faults(**{f"http_{status}": {"times": 2}})
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "complete"
    assert state()["video_count"] == 1  # no duplicate video after retries


def test_lost_final_response_resolved_by_status_query(
    fake, state, requests, publish_run, store, file_factory, intent_factory, set_faults
):
    set_faults(lost_final_response={"session": "*"})
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "complete"
    assert st.video_id == "fakevid0001"
    snapshot = state()
    assert snapshot["video_count"] == 1
    # The 201 was replayed to a status query, and only one video was created.
    replayed = [
        r
        for r in requests()
        if r["status"] == 201 and (r["content_range"] or "").startswith("bytes */")
    ]
    assert len(replayed) == 1
    assert sum(1 for r in requests() if r["status"] == 201) == 1


def test_expired_session_mid_upload_restarts_safely(
    fake, state, publish_run, store, file_factory, intent_factory, client
):
    # Simulate a crash after one chunk: persist the state, expire the session,
    # then resume. Nothing had completed, so a new session is safe.
    files = file_factory(render_size=512 * 1024)
    total = files.render.stat().st_size
    session_uri = client.create_upload_session(
        {"snippet": {"title": "t", "categoryId": "27"}, "status": {"privacyStatus": "private"}},
        total,
        "video/mp4",
    )
    client.put_chunk(session_uri, files.render.read_bytes()[: 256 * 1024], 0, total)
    intent = intent_factory(files)
    store.save(
        "op1",
        {
            "operation_id": "op1",
            "state": "uploading",
            # A saved state always carries its intent digest (item 15);
            # a digest-less state would be refused, not adopted.
            "intent_digest": intent.digest(),
            "session_uri": session_uri,
            "received_bytes": 256 * 1024,
            "all_bytes_sent": False,
        },
    )
    # Expire only the session the crashed run was using; a resumed run must
    # start a new one (nothing had completed, so that is safe).
    crashed_session = session_uri.split("upload_id=")[1].split("&")[0]
    fake.faults["expired_session"] = {"session": crashed_session, "after_s": 0}
    st = publish_run(
        operation_id="op1", intent=intent, approval=approve(intent), files=files, store=store
    )
    assert st.state == "complete"
    assert state()["video_count"] == 1  # restarted once, still exactly one video


def test_expired_after_all_bytes_halts_needs_attention(
    fake, state, publish_run, store, file_factory, intent_factory, set_faults
):
    # All bytes sent, final response lost, session now blind: the result is
    # unknown, so the publisher must not upload again by itself.
    set_faults(blind_session={"session": "*"})
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "needs_attention"
    snapshot = state()
    assert snapshot["video_count"] == 1  # the server did complete it
    assert len(snapshot["sessions"]) == 1  # no second session was created
    assert st.session_attempts == 1


def test_repeatedly_expired_sessions_refuse_to_retry(
    fake, state, publish_run, store, file_factory, intent_factory, set_faults
):
    set_faults(expired_session={"session": "*", "after_s": 0})
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "needs_attention"
    snapshot = state()
    assert snapshot["video_count"] == 0
    assert len(snapshot["sessions"]) <= 2  # bounded, no upload storm


# --- quota / platform limits ---------------------------------------------------


def test_quota_exceeded_stops_without_side_effects(
    fake, state, requests, publish_run, store, file_factory, intent_factory, set_faults
):
    set_faults(quota_exceeded={"bucket": "upload"})
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "failed"
    assert "quotaExceeded" in (st.error or "")
    assert state()["video_count"] == 0
    # No retry storm: the call was made once (plus nothing else).
    assert sum(1 for r in requests() if r["path"] == "/upload/youtube/v3/videos") == 1


def test_naturally_exhausted_upload_bucket_fails(
    fake, state, publish_run, store, file_factory, intent_factory
):
    fake.quota_limits["upload"] = 0
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "failed"
    assert "quotaExceeded" in (st.error or "")
    assert state()["video_count"] == 0


def test_upload_limit_halts_and_is_distinct_from_quota(
    fake, state, requests, publish_run, store, file_factory, intent_factory, set_faults
):
    set_faults(upload_limit={})
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "failed"
    assert "uploadLimitExceeded" in (st.error or "")
    assert state()["video_count"] == 0
    assert sum(1 for r in requests() if r["path"] == "/upload/youtube/v3/videos") == 1


def test_rate_limit_retries_then_completes(
    fake, state, publish_run, store, file_factory, intent_factory, set_faults
):
    set_faults(rate_limit={"times": 2})
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "complete"
    assert state()["video_count"] == 1


# --- processing faults ---------------------------------------------------------


def test_slow_processing_polls_then_needs_attention_then_recovers(
    fake, state, advance, publish_run, store, file_factory, intent_factory, set_faults
):
    files = file_factory()
    intent = intent_factory(files)
    approval = approve(intent)
    set_faults(slow_processing={})
    st = publish_run(
        operation_id="op1", intent=intent, approval=approval, files=files, store=store, max_polls=2
    )
    assert st.state == "needs_attention"
    assert "poll budget" in (st.error or "")
    assert state()["video_count"] == 1  # uploaded but not processed yet
    # The clock moves on and processing finishes. The poll-budget halt is
    # terminal, so the operator explicitly resumes the operation; resume()
    # re-enters the last unfinished step (processing) without a manual
    # state edit.
    advance(60)
    fake.faults.clear()
    st2 = publish_run(
        operation_id="op1", intent=intent, approval=approval, files=files, store=store, resume=True
    )
    assert st2.state == "complete"
    assert state()["video_count"] == 1


@pytest.mark.parametrize(
    "stage,reason",
    [("uploadStatus", "conversion"), ("processingStatus", "transcodeFailed")],
)
def test_terminal_processing_failure_is_classified(
    fake, state, publish_run, store, file_factory, intent_factory, set_faults, stage, reason
):
    set_faults(fail_processing={"stage": stage, "reason": reason})
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "failed"
    assert reason in (st.error or "")
    assert state()["video_count"] == 1  # uploaded; failed downstream


# --- auth faults ---------------------------------------------------------------


@pytest.mark.parametrize("fault", ["scope_denied", "token_expired"])
def test_auth_faults_surface_without_retry_storm(
    fake, state, requests, publish_run, store, file_factory, intent_factory, set_faults, fault
):
    set_faults(**{fault: {}})
    st = run(publish_run, store, file_factory, intent_factory)
    assert st.state == "failed"
    assert state()["video_count"] == 0
    assert len(requests()) <= 3  # surfaced, not retried indefinitely


# --- update / duplicate faults -------------------------------------------------


def test_conflict_409_envelope_on_update(fake, client, http, state):
    # videos.update conflict semantics are exercised in test_bulk.py; here we
    # prove the fake returns the documented deterministic 409 envelope.
    http.post(f"{fake.base_url}/__test/seed", json={"videos": [{"id": "fakevid0001"}]})
    fake.faults["conflict_409"] = {}
    with pytest.raises(YouTubeAPIError) as excinfo:
        client.videos_update(
            {"id": "fakevid0001", "snippet": {"title": "t", "categoryId": "27"}}, "snippet"
        )
    assert excinfo.value.status_code == 409
    assert excinfo.value.reason == "conflict"


def test_duplicate_caption_insert_is_deterministic_409(fake, client, http, state):
    http.post(f"{fake.base_url}/__test/seed", json={"videos": [{"id": "fakevid0001"}]})
    metadata = {"snippet": {"videoId": "fakevid0001", "language": "en", "name": "t"}}
    client.captions_insert(metadata, b"WEBVTT\n\n00:00 --> 00:01\nhi\n")
    with pytest.raises(YouTubeAPIError) as excinfo:
        client.captions_insert(metadata, b"WEBVTT\n\n00:00 --> 00:01\nhi\n")
    assert excinfo.value.status_code == 409
    assert excinfo.value.reason == "captionExists"
    assert len(state()["captions"]) == 1


def test_duplicate_playlist_item_insert_is_deterministic_409(fake, client, http, state):
    http.post(
        f"{fake.base_url}/__test/seed",
        json={
            "videos": [{"id": "fakevid0001"}],
            "playlists": ["pl1"],
        },
    )
    client.playlist_items_insert("pl1", "fakevid0001")
    with pytest.raises(YouTubeAPIError) as excinfo:
        client.playlist_items_insert("pl1", "fakevid0001")
    assert excinfo.value.status_code == 409
    assert excinfo.value.reason == "videoAlreadyInPlaylist"
    assert len(state()["playlist_items"]) == 1


def test_noncontiguous_range_is_rejected_and_range_header_rules(fake, client, state):
    files_size = 512 * 1024
    session = client.create_upload_session(
        {"snippet": {}, "status": {"privacyStatus": "private"}}, files_size, "video/mp4"
    )
    total = files_size
    # Wrong start position: rejected, and nothing is uploaded. (Chunk sizes
    # must be multiples of 256 KB except the last — research doc §1.6 — so
    # the probe chunk is one full chunk starting at the wrong offset.)
    with pytest.raises(YouTubeAPIError) as excinfo:
        client.put_chunk(session, b"x" * (256 * 1024), 1024, total)
    assert excinfo.value.status_code == 400
    status = client.query_upload_status(session, total)
    assert not status.completed and (status.received_bytes or 0) == 0
    # Correct position after the first chunk works.
    client.put_chunk(session, b"x" * (256 * 1024), 0, total)
    status = client.query_upload_status(session, total)
    assert status.received_bytes == 256 * 1024
