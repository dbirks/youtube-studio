"""Record reads: GET /api/messages/{id}/transcripts and /api/captures/{id}/events."""

import json
import uuid

from sqlalchemy import text


async def _create_capture(session) -> uuid.UUID:
    capture_id = uuid.uuid4()
    await session.execute(
        text(
            "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
            "last_activity_at) VALUES (:id, :client_id, 'note', 'finalized', 'audio/webm', "
            "now(), now())"
        ),
        {"id": capture_id, "client_id": uuid.uuid4()},
    )
    await session.commit()
    return capture_id


async def _create_message(session, capture_id: uuid.UUID | None) -> uuid.UUID:
    message_id = uuid.uuid4()
    await session.execute(
        text(
            "INSERT INTO message (id, role, text, capture_id, transcription_state, created_at) "
            "VALUES (:id, 'owner', '', :cid, 'done', now())"
        ),
        {"id": message_id, "cid": capture_id},
    )
    await session.commit()
    return message_id


async def _create_transcript(
    session, *, capture_id, message_id, variant: str, state: str, text_value: str
) -> None:
    await session.execute(
        text(
            "INSERT INTO transcript (id, capture_id, message_id, variant, state, text, "
            "updated_at) VALUES (:id, :cid, :mid, :variant, :state, :text, now())"
        ),
        {
            "id": uuid.uuid4(),
            "cid": capture_id,
            "mid": message_id,
            "variant": variant,
            "state": state,
            "text": text_value,
        },
    )
    await session.commit()


async def _add_event(session, capture_id, seq: int, at_ms: int, type_: str) -> None:
    await session.execute(
        text(
            "INSERT INTO capture_event (id, capture_id, client_seq, at_ms, type, payload) "
            "VALUES (:id, :cid, :seq, :at_ms, :type, :payload)"
        ),
        {
            "id": uuid.uuid4(),
            "cid": capture_id,
            "seq": seq,
            "at_ms": at_ms,
            "type": type_,
            "payload": json.dumps({"note": f"event {seq}"}),
        },
    )
    await session.commit()


async def test_transcripts_returns_finished_steps_only(db_session, core_client):
    capture_id = await _create_capture(db_session)
    message_id = await _create_message(db_session, capture_id)
    await _create_transcript(
        db_session,
        capture_id=capture_id,
        message_id=message_id,
        variant="raw",
        state="done",
        text_value="raw words as spoken",
    )
    await _create_transcript(
        db_session,
        capture_id=capture_id,
        message_id=message_id,
        variant="cleaned",
        state="done",
        text_value="cleaned text",
    )
    # Interpretation is still running: not finished, so null.
    await _create_transcript(
        db_session,
        capture_id=capture_id,
        message_id=message_id,
        variant="interpretation",
        state="running",
        text_value="partial interpretation",
    )
    res = await core_client.get(f"/api/messages/{message_id}/transcripts")
    assert res.status_code == 200
    assert res.json() == {
        "raw": "raw words as spoken",
        "cleaned": "cleaned text",
        "interpretation": None,
        "corrections": None,
    }


async def test_transcripts_null_for_failed_and_pending_steps(db_session, core_client):
    capture_id = await _create_capture(db_session)
    message_id = await _create_message(db_session, capture_id)
    await _create_transcript(
        db_session,
        capture_id=capture_id,
        message_id=message_id,
        variant="raw",
        state="failed",
        text_value="",
    )
    res = await core_client.get(f"/api/messages/{message_id}/transcripts")
    assert res.status_code == 200
    assert res.json() == {
        "raw": None,
        "cleaned": None,
        "interpretation": None,
        "corrections": None,
    }


async def test_transcripts_for_typed_message_are_all_null(db_session, core_client):
    message_id = await _create_message(db_session, None)
    res = await core_client.get(f"/api/messages/{message_id}/transcripts")
    assert res.status_code == 200
    assert res.json() == {
        "raw": None,
        "cleaned": None,
        "interpretation": None,
        "corrections": None,
    }


async def test_transcripts_unknown_message_is_404(core_client):
    res = await core_client.get(f"/api/messages/{uuid.uuid4()}/transcripts")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "not_found"


async def test_transcripts_bad_id_is_422(core_client):
    res = await core_client.get("/api/messages/not-a-uuid/transcripts")
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "validation_error"


async def test_capture_events_returned_in_recording_order(db_session, core_client):
    capture_id = await _create_capture(db_session)
    # Insert out of order; the endpoint must return them by client_seq.
    await _add_event(db_session, capture_id, 2, 2000, "marker")
    await _add_event(db_session, capture_id, 0, 0, "recording_started")
    await _add_event(db_session, capture_id, 1, 1000, "marker")
    res = await core_client.get(f"/api/captures/{capture_id}/events")
    assert res.status_code == 200
    body = res.json()
    assert [event["client_seq"] for event in body["events"]] == [0, 1, 2]
    first = body["events"][0]
    assert first["type"] == "recording_started"
    assert first["at_ms"] == 0
    assert first["payload"] == {"note": "event 0"}
    assert "created_at" in first


async def test_capture_events_empty_list(db_session, core_client):
    capture_id = await _create_capture(db_session)
    res = await core_client.get(f"/api/captures/{capture_id}/events")
    assert res.status_code == 200
    assert res.json() == {"events": []}


async def test_capture_events_unknown_capture_is_404(core_client):
    res = await core_client.get(f"/api/captures/{uuid.uuid4()}/events")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "not_found"
