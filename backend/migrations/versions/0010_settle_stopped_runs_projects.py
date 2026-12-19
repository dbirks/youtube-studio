"""Repair rows stranded by the stop/settle gap (seen live, Docker app 2026-12).

Two revisions stopped via the API were ``failed`` with the plain stop detail,
but their ``run`` rows stayed ``state='running'`` forever, so the header badge
counted them and Home's WORKING NOW listed the project as producing although
every video was ready or failed; a ready revision also kept its last stage
text ("Running final checks") as the detail. The code now ends a settled
revision's run in the same transaction (production.creative.db.fail_revision)
and settles the project's state (refresh_project_status_line); this migration
fixes the rows already stuck. Every statement is conditional, so running it
again - on a fresh database or twice - changes nothing.

* Runs (queued/running) whose revision is ready/failed end: 'done' when the
  revision is ready, 'cancelled' when the revision was stopped by the owner
  (error "Stopped by owner") and 'failed' otherwise; ``finished_at`` is set
  when still null. A run is matched to its revision by the workflow id of the
  pipeline that started it (``produce-<revision>``, ``revise-<revision>``,
  ``retry-<revision>-…`` with the per-press outbox suffix, or a legacy bare
  ``retry-<revision>``) or, for a produce run that never started, by the
  deterministic ``produce-run:<revision>`` row id.
* Ready revisions whose detail is not "Ready" say "Ready".
* Projects in 'producing' with no queued/running revision and at least one
  settled video (latest revision per candidate) become 'ready' when a video
  is ready for review and 'idle' when every video failed; their status line
  becomes the finished-count line.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-19
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None

IN_FLIGHT_REVISION_STATES = (
    "queued",
    "scripting",
    "voicing",
    "animating",
    "rendering",
    "checking",
)
STOPPED_REVISION_ERROR = "Stopped by owner"
#: studio.director.db.DIRECTOR_NS, the fixed UUIDv5 namespace of the
#: deterministic entity ids (duplicated so this migration stands alone).
DIRECTOR_NS = uuid.UUID("7f3b6a2c-9c41-4e7b-9d8a-1b4c2e5f8012")


def _count_line(ready: int, failed: int) -> str:
    """The plain count line production.creative.db gives a finished project."""
    videos = "video" if ready == 1 else "videos"
    if ready and failed:
        return f"{ready} {videos} ready, {failed} failed"
    if ready:
        return f"{ready} {videos} ready"
    return f"No videos ready, {failed} failed"


def _revision_id_from_workflow_id(workflow_id: str) -> uuid.UUID | None:
    """The revision a production workflow id names, or None.

    ``produce-<uuid>``, ``revise-<uuid>`` and ``retry-<uuid>`` name it
    directly; retry ids carry the per-press outbox suffix
    (``retry-<uuid>-<hex>``).
    """
    for prefix in ("produce-", "revise-", "retry-"):
        if not workflow_id.startswith(prefix):
            continue
        rest = workflow_id[len(prefix) :]
        head = rest[:36]
        if len(head) == 36 and (len(rest) == 36 or rest[36] == "-"):
            try:
                return uuid.UUID(head)
            except ValueError:
                return None
    return None


def upgrade() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC)

    # 1. Runs left active on a settled revision end with it.
    stuck_runs = bind.execute(
        sa.text("SELECT id, workflow_id FROM run WHERE state IN ('queued', 'running')")
    ).all()
    settled_revisions = {
        row.id: row
        for row in bind.execute(
            sa.text("SELECT id, state, error FROM revision WHERE state IN ('ready', 'failed')")
        ).all()
    }
    produce_run_ids = {
        uuid.uuid5(DIRECTOR_NS, f"produce-run:{rid}"): rid for rid in settled_revisions
    }
    for run in stuck_runs:
        target = None
        if run.workflow_id:
            rev_id = _revision_id_from_workflow_id(str(run.workflow_id))
            if rev_id is not None:
                target = settled_revisions.get(rev_id)
        else:
            rid = produce_run_ids.get(run.id)
            if rid is not None:
                target = settled_revisions.get(rid)
        if target is None:
            continue
        if str(target.state) == "ready":
            state = "done"
        elif str(target.error or "") == STOPPED_REVISION_ERROR:
            state = "cancelled"
        else:
            state = "failed"
        bind.execute(
            sa.text(
                "UPDATE run SET state = :state, "
                "finished_at = COALESCE(finished_at, :now), updated_at = :now "
                "WHERE id = :id"
            ),
            {"state": state, "now": now, "id": run.id},
        )

    # 2. A ready revision says it is ready: the last stage text ("Running
    #    final checks") must not stay on the record (truth in the status).
    bind.execute(
        sa.text(
            "UPDATE revision SET detail = 'Ready', updated_at = :now "
            "WHERE state = 'ready' AND detail IS DISTINCT FROM 'Ready'"
        ),
        {"now": now},
    )

    # 3. Projects with nothing being made leave 'producing'.
    in_flight_list = ", ".join(f"'{s}'" for s in IN_FLIGHT_REVISION_STATES)
    for project in bind.execute(sa.text("SELECT id FROM project WHERE state = 'producing'")).all():
        still_making = bind.execute(
            sa.text(
                f"SELECT 1 FROM revision WHERE project_id = :pid "
                f"AND state IN ({in_flight_list}) LIMIT 1"
            ),
            {"pid": project.id},
        ).first()
        if still_making is not None:
            continue
        counts = {
            str(state): int(n)
            for state, n in bind.execute(
                sa.text(
                    "WITH latest AS (SELECT DISTINCT ON (candidate_id) state FROM revision "
                    "WHERE project_id = :pid ORDER BY candidate_id, number DESC) "
                    "SELECT state, count(*) AS n FROM latest GROUP BY state"
                ),
                {"pid": project.id},
            ).all()
        }
        ready = counts.get("ready", 0)
        failed = counts.get("failed", 0)
        if ready + failed == 0:
            continue
        bind.execute(
            sa.text(
                "UPDATE project SET state = :state, status_line = :line, updated_at = :now "
                "WHERE id = :pid"
            ),
            {
                "state": "ready" if ready else "idle",
                "line": _count_line(ready, failed),
                "now": now,
                "pid": project.id,
            },
        )


def downgrade() -> None:
    # A data repair: the stranded rows cannot be told apart from healthy ones
    # afterwards, so the downgrade restores nothing.
    pass
