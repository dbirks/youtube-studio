"""Retry service for a capture's failed transcription job.

The API process does not run workflows: a retry writes a
``start_transcription`` job_outbox row (the same job type the first
dispatch uses) that the director worker claims and turns into a fresh
capture workflow. Every press writes a new row, and the worker carries
the row id in the workflow id, so a second retry is a new workflow
instead of DBOS handing back the failed first attempt's stored result
(the same pattern as revision Retry, director/production_intake.py).
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.capture.service import serialize_capture
from studio.config import Settings
from studio.core.jobs import JobLauncher
from studio.errors import ApiError
from studio.models import Capture, TranscriptionJob


async def retry_transcription(
    session: AsyncSession,
    launcher: JobLauncher,
    settings: Settings,
    capture_id: uuid.UUID,
) -> dict:
    """Queue a failed capture's transcription again; the worker re-runs it.

    Only a ``failed`` transcription job can be retried: a second press while
    the note is queued, running, pending or done is a 409. The job goes back
    to ``queued`` with its failure line cleared, and the response is the
    updated capture, so the client can show pending text at once.
    """
    cap = (
        await session.execute(select(Capture).where(Capture.id == capture_id).with_for_update())
    ).scalar_one_or_none()
    if cap is None:
        raise ApiError(404, "not_found", "capture not found", capture_id=str(capture_id))
    job = (
        await session.execute(
            select(TranscriptionJob)
            .where(TranscriptionJob.capture_id == capture_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if job is None:
        raise ApiError(
            409,
            "invalid_state",
            "this recording has no transcription job to retry",
            capture_id=str(capture_id),
        )
    if job.state != "failed":
        raise ApiError(
            409,
            "invalid_state",
            f"cannot retry transcription in state {job.state!r}",
            capture_id=str(capture_id),
            state=job.state,
        )
    job.state = "queued"
    job.failure = None
    await launcher.start_transcription(session, capture_id)
    return await serialize_capture(session, settings, cap)
