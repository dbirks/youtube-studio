"""GET /api/messages ordering: the conversation reads oldest to newest.

Usage review found the director's answer shown ABOVE the owner's note even
though message.created_at was right (owner 17:55:05, director 17:56:28). The
service orders by created_at; this file pins that contract, including the
slow-transcription case: a note whose row is written when the capture is
claimed, stays empty for the 90 s of transcription, and is filled in afterwards
must still sit where its capture time puts it — before a director reply that
was inserted later but carries a later created_at.
"""

import uuid
from datetime import UTC, datetime

from studio.core.models import Message, Project

# The observed timeline: the note recorded at 17:55:05, the director's reply
# at 17:56:28 — 90 s of transcription in between.
T_OWNER = datetime(2026, 12, 17, 17, 55, 5, tzinfo=UTC)
T_DIRECTOR = datetime(2026, 12, 17, 17, 56, 28, tzinfo=UTC)


async def _seed_project(session, title: str = "Order probe") -> Project:
    project = Project(
        slug=f"order-{uuid.uuid4().hex[:8]}", title=title, goal="Keep the conversation in order"
    )
    session.add(project)
    await session.flush()
    return project


async def test_a_note_that_takes_ninety_seconds_to_transcribe_keeps_its_place(
    core_client, db_session
):
    project = await _seed_project(db_session)
    await db_session.commit()

    # The director's reply row is written first (a worker can write rows in
    # any order), carrying the later created_at of 17:56:28.
    director_msg = Message(
        project_id=project.id,
        role="director",
        text="Filed into two places; research started.",
        created_at=T_DIRECTOR,
    )
    db_session.add(director_msg)
    await db_session.flush()

    # The owner's note row is written afterwards with the capture's own time
    # (17:55:05), empty and pending: transcription has not finished yet.
    owner_msg = Message(
        project_id=project.id,
        role="owner",
        text="",
        transcription_state="pending",
        transcription_progress=0.0,
        created_at=T_OWNER,
    )
    db_session.add(owner_msg)
    await db_session.commit()

    # Mid-transcription the conversation already orders by capture time.
    body = (await core_client.get("/api/messages?limit=10")).json()
    roles = [message["role"] for message in body["messages"]]
    assert roles == ["owner", "director"], "the note stays before the reply that came after it"
    assert body["messages"][0]["transcription"]["state"] == "pending"

    # 90 s later the transcript lands on the owner row; the order must not move.
    owner_msg.text = "Why the cache never shrinks, and how vLLM pages it."
    owner_msg.transcription_state = "done"
    owner_msg.transcription_progress = 1.0
    await db_session.commit()

    body = (await core_client.get("/api/messages?limit=10")).json()
    assert [message["role"] for message in body["messages"]] == ["owner", "director"]
    assert body["messages"][0]["text"] == "Why the cache never shrinks, and how vLLM pages it."
    assert body["messages"][0]["created_at"] == "2026-12-17T17:55:05.000Z"
    assert body["messages"][1]["created_at"] == "2026-12-17T17:56:28.000Z"

    # Pagination walks the same order: one page at a time, oldest last.
    page = (await core_client.get("/api/messages?limit=1")).json()
    assert [message["role"] for message in page["messages"]] == ["director"]
    assert page["has_more"] is True
    older = (await core_client.get(f"/api/messages?limit=1&before={director_msg.id}")).json()
    assert [message["role"] for message in older["messages"]] == ["owner"]
    assert older["has_more"] is False


async def test_rows_with_equal_created_at_keep_a_stable_order(core_client, db_session):
    """The id tiebreak keeps paging stable when times collide (same second)."""
    project = await _seed_project(db_session)
    await db_session.commit()

    first = Message(project_id=project.id, role="owner", text="first", created_at=T_OWNER)
    second = Message(project_id=project.id, role="director", text="second", created_at=T_OWNER)
    db_session.add_all([first, second])
    await db_session.commit()

    body = (await core_client.get("/api/messages?limit=10")).json()
    texts = [message["text"] for message in body["messages"]]
    assert sorted(texts) == ["first", "second"]
    # The same order comes back on a refetch: created_at + id is deterministic.
    again = (await core_client.get("/api/messages?limit=10")).json()
    assert [message["text"] for message in again["messages"]] == texts


async def test_a_director_reply_linked_to_a_recording_is_not_a_voice_note(core_client, db_session):
    """A review reply carries the recording's capture_id (so the dock can find it);
    only the owner's own note has a transcription, so the reply must not show one."""
    from sqlalchemy import text

    project = await _seed_project(db_session, "Reply link probe")
    cap_id = uuid.uuid4()
    now = datetime.now(UTC)
    await db_session.execute(
        text(
            "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
            "last_activity_at, finalized_at, saved_through_ms) "
            "VALUES (:id, :clid, 'review', 'finalized', 'audio/webm', :now, :now, :now, 20000)"
        ),
        {"id": cap_id, "clid": uuid.uuid4(), "now": now},
    )
    await db_session.execute(
        text("INSERT INTO transcription_job (id, capture_id, state) VALUES (:id, :cid, 'failed')"),
        {"id": uuid.uuid4(), "cid": cap_id},
    )
    for role, at in (("owner", T_OWNER), ("director", T_DIRECTOR)):
        db_session.add(
            Message(
                project_id=project.id,
                role=role,
                text=f"{role} text",
                capture_id=cap_id,
                created_at=at,
            )
        )
    await db_session.commit()

    body = (await core_client.get("/api/messages?limit=10")).json()
    by_role = {m["role"]: m for m in body["messages"]}
    assert (by_role["owner"].get("transcription") or {}).get("state") == "failed"
    assert (by_role["director"].get("transcription") or {}).get("state") != "failed"
