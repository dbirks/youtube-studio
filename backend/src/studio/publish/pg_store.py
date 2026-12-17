"""Postgres-backed OperationStore for the publisher (docs/adr/0009).

Built on the core tables ``publish_operation`` and ``publish_claim``
(migration 0004):

- One ``publish_operation`` row per operation, with real columns for the
  lease (``lease_holder`` and ``lease_expires_at``, epoch seconds on the
  *database* clock), the save ``version`` and the resumable ``state_doc``
  document. Claim rows used to be synthetic ``publish_operation`` rows
  (states ``requested``/``published``); migration 0004 moved them out so
  the table holds real operations only and the Publishing/Library pages
  stay clean.
- Claims live in ``publish_claim``: one row per intent digest and one per
  ``(channel_id, render_sha256)`` (unless the approved intent itself
  carries ``allow_duplicate_render``). Each row's primary key is a uuid5
  of what it is unique on, created with ``INSERT ... ON CONFLICT DO
  NOTHING`` followed by ``SELECT ... FOR UPDATE``, so the database's own
  unique indexes are the uniqueness guarantee: two concurrent claimers can
  never both win, and there is no check-then-write race window.
- A claim held by a *different* operation is handed over only when the old
  operation is provably untouched (store repair A): its state document must
  be final-failed, carry no video id, and show no opened session and no
  sent byte. Anything else — a live operation, a ``needs_attention``
  outcome, a missing or corrupt state document — keeps the claim and
  raises :class:`~studio.publish.errors.ClaimConflict` explaining why.
- Leases use the database clock: expiry is computed and compared with
  ``clock_timestamp()`` inside the database, so an application clock jump
  cannot steal or extend a lease. Acquire and renew are single atomic
  compare-and-set statements guarded by the row lock (READ COMMITTED
  re-evaluates the predicate after the blocking update commits).
- Every ``save`` is a compare-and-set on (lease holder, version): the
  statement applies only while the row still carries this holder's lease
  and the version the store last wrote; otherwise it raises
  :class:`~studio.publish.errors.OperationBusy` and never clobbers the new
  holder's state.

The ``approval`` table is not written by this store: approval rows are
created by the app when the owner approves, and an approval predates the
publish. The publish-side guarantees (one upload per approval, one upload
per render) live in the claim rows above; a claim row that recorded a video
refuses ``fresh=True`` re-runs even when the operation row was lost.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .errors import ClaimConflict, OperationBusy
from .operation import state_proves_untouched_failure

#: Fixed namespace for the deterministic row ids below (project-local).
ROW_NAMESPACE = uuid.UUID("8a4f6d2c-9b1e-4f5a-8c3d-2e1f0a9b8c7d")

_YOUTUBE_WATCH = "https://www.youtube.com/watch?v={video_id}"

#: Default lease TTL, mirroring studio.publish.operation.DEFAULT_LEASE_TTL_S.
DEFAULT_LEASE_TTL_S = 30.0

#: Pipeline state -> publish_operation.state check-constraint value. The
#: authoritative pipeline state stays in the state document; this column is
#: the coarse, constraint-legal mirror for queries.
_ROW_STATE = {
    "verified": "requested",
    "session_created": "requested",
    "uploading": "uploading",
    "uploaded": "processing",
    "processing": "processing",
    "captions_done": "processed",
    "playlists_done": "processed",
    "complete": "published",
    "failed": "failed",
    "needs_attention": "unknown",
}


def operation_row_id(operation_id: str) -> uuid.UUID:
    return uuid.uuid5(ROW_NAMESPACE, f"operation:{operation_id}")


def claim_row_id(intent_digest: str) -> uuid.UUID:
    return uuid.uuid5(ROW_NAMESPACE, f"claim:{intent_digest}")


def render_row_id(channel_id: str, render_sha256: str) -> uuid.UUID:
    return uuid.uuid5(ROW_NAMESPACE, f"render:{channel_id}:{render_sha256}")


def _untouched_failure(state_doc: Any) -> bool:
    """Store repair A — see :func:`studio.publish.operation
    .state_proves_untouched_failure` for the one rule both stores apply."""
    return state_proves_untouched_failure(state_doc)


class PostgresOperationStore:
    """OperationStore over ``publish_operation``/``publish_claim``; all
    capabilities required by :class:`~studio.publish.operation.PublishOperation`
    are implemented."""

    def __init__(
        self,
        database_url: str,
        *,
        project_id: uuid.UUID,
        revision_id: uuid.UUID,
        engine: Engine | None = None,
    ) -> None:
        """``project_id``/``revision_id`` satisfy the publish_operation
        foreign keys: the app constructs one store per publish, bound to the
        revision being published."""
        if not database_url:
            raise ValueError("database_url is required")
        url = database_url
        if url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://") :]
        self._engine = engine or create_engine(url, pool_pre_ping=True)
        self.project_id = project_id
        self.revision_id = revision_id
        self._holders: dict[str, str] = {}
        self._versions: dict[str, int] = {}

    def close(self) -> None:
        self._engine.dispose()

    # --- OperationStore basics ---------------------------------------------

    def load(self, operation_id: str) -> dict[str, Any] | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                text("SELECT state_doc, version FROM publish_operation WHERE id = :id"),
                {"id": operation_row_id(operation_id)},
            ).fetchone()
        if row is None:
            self._versions.pop(operation_id, None)
            return None
        self._versions[operation_id] = int(row[1])
        doc = row[0]
        return doc if doc else None

    def save(self, operation_id: str, state: dict[str, Any]) -> None:
        holder = self._holders.get(operation_id)
        version = self._versions.get(operation_id)
        if holder is None or version is None:
            raise OperationBusy(
                f"cannot save operation {operation_id!r}: no lease held by this "
                "store (acquire_lease first) or no version loaded"
            )
        row_state = _ROW_STATE.get(str(state.get("state", "")), "requested")
        with self._engine.begin() as conn:
            result = conn.execute(
                text(
                    """
                    UPDATE publish_operation
                    SET state_doc = CAST(:doc AS jsonb),
                        version = :new_version,
                        state = :row_state,
                        youtube_video_id = :video_id,
                        error = :error,
                        updated_at = now()
                    WHERE id = :id
                      AND lease_holder = :holder
                      AND version = :version
                    """
                ),
                {
                    "id": operation_row_id(operation_id),
                    "holder": holder,
                    "version": version,
                    "new_version": version + 1,
                    "doc": _json(state),
                    "row_state": row_state,
                    "video_id": state.get("video_id"),
                    "error": state.get("error"),
                },
            )
            if result.rowcount == 0:
                raise OperationBusy(
                    f"save refused for operation {operation_id!r}: the lease holder "
                    "or the state version changed under us (compare-and-set)"
                )
        self._versions[operation_id] = version + 1

    # --- claims --------------------------------------------------------------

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
    ) -> dict[str, Any]:
        with self._engine.begin() as conn:
            record = self._claim_row(
                conn,
                row_id=claim_row_id(intent_digest),
                digest=intent_digest,
                operation_id=operation_id,
                fresh=fresh,
                video_id=video_id,
                completed=completed,
                channel_id=None,
                render_sha256=None,
                what="intent digest",
                what_label=f"{intent_digest[:16]}…",
            )
            if channel_id and render_sha256 and not allow_duplicate_render:
                self._claim_row(
                    conn,
                    row_id=render_row_id(channel_id, render_sha256),
                    digest=intent_digest,
                    operation_id=operation_id,
                    fresh=fresh,
                    video_id=video_id,
                    completed=completed,
                    channel_id=channel_id,
                    render_sha256=render_sha256,
                    what=f"render for channel {channel_id!r}",
                    what_label=f"{render_sha256[:16]}…",
                )
        return record

    def _claim_row(
        self,
        conn,
        *,
        row_id: uuid.UUID,
        digest: str,
        operation_id: str,
        fresh: bool,
        video_id: str | None,
        completed: bool,
        channel_id: str | None,
        render_sha256: str | None,
        what: str,
        what_label: str,
    ) -> dict[str, Any]:
        conn.execute(
            text(
                """
                INSERT INTO publish_claim
                    (id, project_id, intent_digest, channel_id, render_sha256,
                     operation_id)
                VALUES
                    (:id, :project_id, :digest, :channel_id, :render_sha256,
                     :operation_id)
                ON CONFLICT DO NOTHING
                """
            ),
            {
                "id": row_id,
                "project_id": self.project_id,
                "digest": digest,
                "channel_id": channel_id,
                "render_sha256": render_sha256,
                "operation_id": operation_id,
            },
        )
        row = conn.execute(
            text(
                """
                SELECT operation_id, video_id, youtube_url, completed
                FROM publish_claim
                WHERE id = :id
                FOR UPDATE
                """
            ),
            {"id": row_id},
        ).one()
        record: dict[str, Any] = {
            "operation_id": row[0],
            "video_id": row[1],
            "youtube_url": row[2],
            "completed": row[3],
        }
        holder = record["operation_id"]
        prior = self._prior_link(record)
        if holder != operation_id:
            self._handover_or_refuse(
                conn,
                row_id=row_id,
                record=record,
                operation_id=operation_id,
                digest=digest,
                what=what,
                what_label=what_label,
                prior=prior,
            )
            row = conn.execute(
                text(
                    """
                    SELECT operation_id, video_id, youtube_url, completed
                    FROM publish_claim
                    WHERE id = :id
                    FOR UPDATE
                    """
                ),
                {"id": row_id},
            ).one()
            record = {
                "operation_id": row[0],
                "video_id": row[1],
                "youtube_url": row[2],
                "completed": row[3],
            }
        if fresh and (record.get("video_id") or record.get("completed")):
            raise ClaimConflict(
                f"operation {operation_id!r} already uploaded for this {what} "
                f"({what_label}){'; earlier upload: ' + prior if prior else ''}; "
                "the saved state is lost and a second upload is refused"
            )
        if video_id is not None and record.get("video_id") not in (None, video_id):
            raise ClaimConflict(
                f"claim for {what} ({what_label}) already carries video "
                f"{record.get('video_id')!r}; refusing to record {video_id!r}"
            )
        updates = False
        if video_id is not None and not record.get("video_id"):
            record["video_id"] = video_id
            record["youtube_url"] = _YOUTUBE_WATCH.format(video_id=video_id)
            updates = True
        if completed and not record.get("completed"):
            record["completed"] = True
            updates = True
        if updates:
            conn.execute(
                text(
                    """
                    UPDATE publish_claim
                    SET video_id = :video_id,
                        youtube_url = :youtube_url,
                        completed = :completed,
                        updated_at = now()
                    WHERE id = :id
                    """
                ),
                {
                    "video_id": record.get("video_id"),
                    "youtube_url": record.get("youtube_url"),
                    "completed": bool(record.get("completed")),
                    "id": row_id,
                },
            )
        return record

    def _handover_or_refuse(
        self,
        conn,
        *,
        row_id: uuid.UUID,
        record: dict[str, Any],
        operation_id: str,
        digest: str,
        what: str,
        what_label: str,
        prior: str | None,
    ) -> None:
        """Store repair A: hand a claim over only on proof of no remote effect.

        The old holder's persisted state document must show a final-failed
        operation with no video id, no opened session and no sent byte.
        Otherwise the claim is kept and the refusal explains why.
        """
        old_op = record["operation_id"]
        doc_row = conn.execute(
            text("SELECT state_doc FROM publish_operation WHERE id = :id"),
            {"id": operation_row_id(old_op)},
        ).fetchone()
        state_doc = doc_row[0] if doc_row else None
        if not _untouched_failure(state_doc):
            raise ClaimConflict(
                f"{what} ({what_label}) is already claimed by operation "
                f"{old_op!r}{'; earlier upload: ' + prior if prior else ''}; "
                "one approval is one upload"
                + f"; operation {old_op!r} is not provably untouched — no "
                "final-failed state document without a video id, an opened "
                "session or a sent byte — so the claim is kept"
            )
        conn.execute(
            text(
                """
                UPDATE publish_claim
                SET operation_id = :operation_id,
                    intent_digest = :digest,
                    video_id = NULL,
                    youtube_url = NULL,
                    completed = false,
                    claimed_at = now(),
                    updated_at = now()
                WHERE id = :id
                """
            ),
            {"operation_id": operation_id, "digest": digest, "id": row_id},
        )

    @staticmethod
    def _prior_link(record: dict[str, Any]) -> str | None:
        url = record.get("youtube_url")
        if isinstance(url, str) and url:
            return url
        video_id = record.get("video_id")
        if isinstance(video_id, str) and video_id:
            return _YOUTUBE_WATCH.format(video_id=video_id)
        return None

    # --- leases (database clock) -------------------------------------------

    def _ensure_operation_row(self, conn, row_id: uuid.UUID) -> None:
        conn.execute(
            text(
                """
                INSERT INTO publish_operation
                    (id, revision_id, project_id, state, intent, intent_digest)
                VALUES
                    (:id, :revision_id, :project_id, 'requested',
                     '{}'::jsonb, NULL)
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "id": row_id,
                "revision_id": self.revision_id,
                "project_id": self.project_id,
            },
        )

    def acquire_lease(
        self, operation_id: str, holder: str, ttl_s: float = DEFAULT_LEASE_TTL_S
    ) -> bool:
        """Atomic compare-and-set acquire, guarded by the row lock.

        Succeeds when there is no lease, the lease belongs to this holder,
        or the lease expired — expiry computed and compared entirely with
        the database clock. Two concurrent acquires can never both succeed.
        """
        row_id = operation_row_id(operation_id)
        with self._engine.begin() as conn:
            self._ensure_operation_row(conn, row_id)
            row = conn.execute(
                text(
                    """
                    UPDATE publish_operation
                    SET lease_holder = :holder,
                        lease_expires_at = extract(epoch from clock_timestamp()
                                                   + make_interval(secs => :ttl)),
                        updated_at = now()
                    WHERE id = :id
                      AND (
                        lease_holder IS NULL
                        OR lease_holder = :holder
                        OR lease_expires_at <= extract(epoch from clock_timestamp())
                      )
                    RETURNING version
                    """
                ),
                {"id": row_id, "holder": holder, "ttl": float(ttl_s)},
            ).fetchone()
        if row is None:
            return False
        self._holders[operation_id] = holder
        self._versions[operation_id] = int(row[0])
        return True

    def renew_lease(
        self, operation_id: str, holder: str, ttl_s: float = DEFAULT_LEASE_TTL_S
    ) -> bool:
        """Extend only while this holder still holds an unexpired lease.

        Fails (and thereby tells the runner its lease was lost) once the
        lease expired or was taken over; the expiry check uses the database
        clock, so a jumped application clock cannot extend or fail it.
        """
        with self._engine.begin() as conn:
            result = conn.execute(
                text(
                    """
                    UPDATE publish_operation
                    SET lease_expires_at = extract(epoch from clock_timestamp()
                                                    + make_interval(secs => :ttl)),
                        updated_at = now()
                    WHERE id = :id
                      AND lease_holder = :holder
                      AND lease_expires_at > extract(epoch from clock_timestamp())
                    """
                ),
                {"id": operation_row_id(operation_id), "holder": holder, "ttl": float(ttl_s)},
            )
        return result.rowcount > 0

    def release_lease(self, operation_id: str, holder: str) -> None:
        """Clear the lease, only for the current holder."""
        with self._engine.begin() as conn:
            conn.execute(
                text(
                    """
                    UPDATE publish_operation
                    SET lease_holder = NULL,
                        lease_expires_at = NULL,
                        updated_at = now()
                    WHERE id = :id
                      AND lease_holder = :holder
                    """
                ),
                {"id": operation_row_id(operation_id), "holder": holder},
            )
        self._holders.pop(operation_id, None)


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True)
