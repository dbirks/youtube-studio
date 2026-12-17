"""JobLauncher protocol and default outbox implementation."""

import uuid
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.models import JobOutbox


class JobLauncher(Protocol):
    """Abstraction over durable workflow dispatch (replaced by director later)."""

    async def start_transcription(
        self,
        session: AsyncSession,
        capture_id: uuid.UUID,
        message_id: uuid.UUID | None = None,
    ) -> uuid.UUID: ...

    async def start_explore(
        self,
        session: AsyncSession,
        project_id: uuid.UUID | None,
        run_id: uuid.UUID,
        note: str | None = None,
    ) -> uuid.UUID: ...

    async def start_produce(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        candidate_id: uuid.UUID,
        revision_id: uuid.UUID,
        run_id: uuid.UUID | None = None,
    ) -> uuid.UUID: ...

    async def start_revise(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        revision_id: uuid.UUID,
        run_id: uuid.UUID,
        note: str | None = None,
    ) -> uuid.UUID: ...

    async def stop_task(self, session: AsyncSession, task_id: uuid.UUID) -> uuid.UUID: ...

    async def stop_revision(self, session: AsyncSession, revision_id: uuid.UUID) -> uuid.UUID: ...

    async def retry_task(self, session: AsyncSession, task_id: uuid.UUID) -> uuid.UUID: ...

    async def card_answered(self, session: AsyncSession, card_id: uuid.UUID) -> uuid.UUID: ...

    async def retry_revision(self, session: AsyncSession, revision_id: uuid.UUID) -> uuid.UUID: ...


class OutboxJobLauncher:
    """Default launcher that records dispatch intents in the job_outbox table."""

    async def _record(
        self,
        session: AsyncSession,
        job_type: str,
        target_id: uuid.UUID,
        run_id: uuid.UUID | None,
        payload: dict,
    ) -> uuid.UUID:
        entry = JobOutbox(
            job_type=job_type,
            target_id=target_id,
            run_id=run_id,
            payload=payload,
            state="pending",
        )
        session.add(entry)
        await session.flush()
        return entry.id

    async def start_transcription(
        self,
        session: AsyncSession,
        capture_id: uuid.UUID,
        message_id: uuid.UUID | None = None,
    ) -> uuid.UUID:
        payload = {"capture_id": str(capture_id)}
        if message_id is not None:
            payload["message_id"] = str(message_id)
        return await self._record(session, "start_transcription", capture_id, None, payload)

    async def start_explore(
        self,
        session: AsyncSession,
        project_id: uuid.UUID | None,
        run_id: uuid.UUID,
        note: str | None = None,
    ) -> uuid.UUID:
        target = project_id if project_id is not None else run_id
        payload: dict = {"project_id": str(project_id) if project_id else None}
        if note is not None:
            payload["note"] = note
        return await self._record(session, "start_explore", target, run_id, payload)

    async def start_produce(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        candidate_id: uuid.UUID,
        revision_id: uuid.UUID,
        run_id: uuid.UUID | None = None,
    ) -> uuid.UUID:
        payload = {
            "project_id": str(project_id),
            "candidate_id": str(candidate_id),
            "revision_id": str(revision_id),
        }
        return await self._record(session, "start_produce", revision_id, run_id, payload)

    async def start_revise(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        revision_id: uuid.UUID,
        run_id: uuid.UUID,
        note: str | None = None,
    ) -> uuid.UUID:
        payload: dict = {
            "project_id": str(project_id),
            "revision_id": str(revision_id),
        }
        if note is not None:
            payload["note"] = note
        return await self._record(session, "start_revise", revision_id, run_id, payload)

    async def stop_task(self, session: AsyncSession, task_id: uuid.UUID) -> uuid.UUID:
        return await self._record(session, "stop_task", task_id, None, {"task_id": str(task_id)})

    async def stop_revision(self, session: AsyncSession, revision_id: uuid.UUID) -> uuid.UUID:
        return await self._record(
            session, "stop_revision", revision_id, None, {"revision_id": str(revision_id)}
        )

    async def retry_task(self, session: AsyncSession, task_id: uuid.UUID) -> uuid.UUID:
        return await self._record(session, "retry_task", task_id, None, {"task_id": str(task_id)})

    async def card_answered(self, session: AsyncSession, card_id: uuid.UUID) -> uuid.UUID:
        return await self._record(
            session, "card_answered", card_id, None, {"card_id": str(card_id)}
        )

    async def retry_revision(self, session: AsyncSession, revision_id: uuid.UUID) -> uuid.UUID:
        return await self._record(
            session, "retry_revision", revision_id, None, {"revision_id": str(revision_id)}
        )
