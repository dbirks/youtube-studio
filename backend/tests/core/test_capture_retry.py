"""POST /api/captures/{id}/retry — retrying a failed voice-note transcription.

A capture whose transcription workflow failed (a model endpoint returned
404) keeps its audio; the Retry endpoint puts the failed job back to
``queued`` and writes a ``start_transcription`` outbox row for the worker.
A second press while queued or running — and any press when the job is not
failed — is a 409. The capture and message read models expose the failed
state and its one-line failure summary for the note's "Try again".

The message read model also keeps a note's transcription state true between
the steps: the job only moves to ``done`` when triage finishes, so a finished
transcript row for the capture reads as ``done`` in the meantime (the Sent
view shows the text while the director still works), unless the job says
failed — and a Retry (``queued``) returns the note to the waiting text.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def _seed(
    session: AsyncSession,
    *,
    job_state: str = "failed",
    failure: str | None = "404 page not found",
    message_state: str = "failed",
    with_job: bool = True,
    transcript_state: str | None = None,
) -> dict[str, str]:
    """One finalized review capture, its owner message, and its job row."""
    cap_id = uuid.uuid4()
    msg_id = uuid.uuid4()
    now = datetime.now(UTC)
    await session.execute(
        text(
            "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
            "last_activity_at, finalized_at, saved_through_ms) "
            "VALUES (:id, :clid, 'review', 'finalized', 'audio/webm', :now, :now, :now, 20000)"
        ),
        {"id": cap_id, "clid": uuid.uuid4(), "now": now},
    )
    await session.execute(
        text(
            "INSERT INTO message (id, role, project_id, text, capture_id, spoken_ms, "
            "transcription_state, transcription_progress, created_at) "
            "VALUES (:id, 'owner', NULL, 'Make the shelf labels bigger.', :cid, 20000, "
            ":state, 1.0, :now)"
        ),
        {"id": msg_id, "cid": cap_id, "state": message_state, "now": now},
    )
    if with_job:
        await session.execute(
            text(
                "INSERT INTO transcription_job (id, capture_id, state, failure) "
                "VALUES (:id, :cid, :state, :failure)"
            ),
            {"id": uuid.uuid4(), "cid": cap_id, "state": job_state, "failure": failure},
        )
    if transcript_state is not None:
        await session.execute(
            text(
                "INSERT INTO transcript (id, capture_id, message_id, variant, state, text, "
                "created_at, updated_at) "
                "VALUES (:id, :cid, :mid, 'cleaned', :state, "
                "'Why does the sky look blue?', :now, :now)"
            ),
            {
                "id": uuid.uuid4(),
                "cid": cap_id,
                "mid": msg_id,
                "state": transcript_state,
                "now": now,
            },
        )
    await session.commit()
    return {"capture_id": str(cap_id), "message_id": str(msg_id)}


async def test_retry_failed_transcription_requeues_and_enqueues(
    core_client, db_session: AsyncSession
):
    ids = await _seed(db_session)
    response = await core_client.post(f"/api/captures/{ids['capture_id']}/retry")
    assert response.status_code == 202
    body = response.json()
    assert body["id"] == ids["capture_id"]
    assert body["transcription"] == "queued"
    assert body["transcription_failure"] is None

    job = (
        await db_session.execute(
            text("SELECT state, failure FROM transcription_job WHERE capture_id = :cid"),
            {"cid": uuid.UUID(ids["capture_id"])},
        )
    ).one()
    assert job.state == "queued"
    assert job.failure is None

    # The same job type the first dispatch uses is queued for the worker;
    # the API process itself runs no workflow.
    outbox = (
        await db_session.execute(
            text("SELECT job_type, state FROM job_outbox WHERE target_id = :cid"),
            {"cid": uuid.UUID(ids["capture_id"])},
        )
    ).one()
    assert outbox.job_type == "start_transcription"
    assert outbox.state == "pending"


async def test_second_press_while_queued_is_409(core_client, db_session: AsyncSession):
    ids = await _seed(db_session)
    first = await core_client.post(f"/api/captures/{ids['capture_id']}/retry")
    assert first.status_code == 202
    second = await core_client.post(f"/api/captures/{ids['capture_id']}/retry")
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "invalid_state"
    # One press, one outbox row.
    rows = (
        await db_session.execute(
            text("SELECT count(*) FROM job_outbox WHERE target_id = :cid"),
            {"cid": uuid.UUID(ids["capture_id"])},
        )
    ).scalar_one()
    assert rows == 1


@pytest.mark.parametrize("job_state", ["pending", "running", "done"])
async def test_retry_when_not_failed_is_409(core_client, db_session: AsyncSession, job_state: str):
    ids = await _seed(db_session, job_state=job_state, failure=None)
    response = await core_client.post(f"/api/captures/{ids['capture_id']}/retry")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_state"


async def test_retry_unknown_capture_is_404(core_client):
    response = await core_client.post(f"/api/captures/{uuid.uuid4()}/retry")
    assert response.status_code == 404


async def test_capture_without_a_job_cannot_be_retried(core_client, db_session: AsyncSession):
    # A recording still being recorded has no transcription job to retry.
    ids = await _seed(db_session, with_job=False)
    response = await core_client.post(f"/api/captures/{ids['capture_id']}/retry")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_state"


async def test_failed_state_and_failure_are_exposed(core_client, db_session: AsyncSession):
    """The capture and message read models carry the failure for "Try again".

    The job wins over the message's own column: the failure can land after
    the transcription column already said done/running (the workflow died in
    the review plan, after cleaning), and the note list must still show it.
    """
    ids = await _seed(
        db_session, job_state="failed", failure="404 page not found", message_state="running"
    )
    capture = await core_client.get(f"/api/captures/{ids['capture_id']}")
    body = capture.json()
    assert body["transcription"] == "failed"
    assert body["transcription_failure"] == "404 page not found"

    listing = (await core_client.get("/api/messages")).json()
    owner = next(m for m in listing["messages"] if m["id"] == ids["message_id"])
    assert owner["transcription"]["state"] == "failed"
    assert owner["transcription"]["failure"] == "404 page not found"


async def test_after_retry_the_note_reads_as_pending(core_client, db_session: AsyncSession):
    ids = await _seed(db_session)
    response = await core_client.post(f"/api/captures/{ids['capture_id']}/retry")
    assert response.status_code == 202
    listing = (await core_client.get("/api/messages")).json()
    owner = next(m for m in listing["messages"] if m["id"] == ids["message_id"])
    # The queued job reads as pending: the note is back to its waiting text.
    assert owner["transcription"]["state"] == "pending"
    assert owner["transcription"]["failure"] is None


@pytest.mark.parametrize("job_state", ["pending", "running"])
async def test_saved_transcript_reads_as_done_while_the_job_runs(
    core_client, db_session: AsyncSession, job_state: str
):
    """A finished transcript is the truth for the "Transcribed" step.

    The job only moves to ``done`` when triage finishes, so between "the
    transcript is saved" and "the director answered" it still reads
    pending/running; the Sent view must show the text in that window
    (the regression this slice fixes).
    """
    ids = await _seed(
        db_session,
        job_state=job_state,
        failure=None,
        message_state="running",
        transcript_state="done",
    )
    listing = (await core_client.get("/api/messages")).json()
    owner = next(m for m in listing["messages"] if m["id"] == ids["message_id"])
    assert owner["transcription"]["state"] == "done"
    assert owner["transcription"]["failure"] is None


async def test_failed_job_wins_over_a_saved_transcript(core_client, db_session: AsyncSession):
    # The workflow can die after cleaning (the review plan): the failure is
    # the truth, with its one-line reason for "Try again".
    ids = await _seed(
        db_session,
        job_state="failed",
        failure="404 page not found",
        message_state="done",
        transcript_state="done",
    )
    listing = (await core_client.get("/api/messages")).json()
    owner = next(m for m in listing["messages"] if m["id"] == ids["message_id"])
    assert owner["transcription"]["state"] == "failed"
    assert owner["transcription"]["failure"] == "404 page not found"


async def test_retry_after_a_saved_transcript_reads_as_queued(
    core_client, db_session: AsyncSession
):
    # A failed attempt can leave a finished transcript (the workflow died in
    # triage, after cleaning). The Retry press puts the note back to the
    # waiting text even so.
    ids = await _seed(
        db_session,
        job_state="queued",
        failure=None,
        message_state="failed",
        transcript_state="done",
    )
    listing = (await core_client.get("/api/messages")).json()
    owner = next(m for m in listing["messages"] if m["id"] == ids["message_id"])
    assert owner["transcription"]["state"] == "pending"
    assert owner["transcription"]["failure"] is None


async def test_failed_transcript_row_is_not_evidence(core_client, db_session: AsyncSession):
    # The undecodable-audio path writes its raw transcript in state failed;
    # that must not read as transcribed.
    ids = await _seed(
        db_session,
        job_state="pending",
        failure=None,
        message_state="running",
        transcript_state="failed",
    )
    listing = (await core_client.get("/api/messages")).json()
    owner = next(m for m in listing["messages"] if m["id"] == ids["message_id"])
    assert owner["transcription"]["state"] == "pending"
