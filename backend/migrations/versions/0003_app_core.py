"""Add application core tables, constraints, indexes, and event trigger.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "project",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("slug", sa.String(128), nullable=False, unique=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False, server_default=""),
        sa.Column("state", sa.String(32), nullable=False, server_default="idle"),
        sa.Column("status_line", sa.String(512), nullable=False, server_default=""),
        sa.Column("needs_you", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("suggested_revision_id", sa.Uuid(), nullable=True),
        sa.Column("suggestion", sa.Text(), nullable=True),
        sa.Column("playlist", sa.String(255), nullable=True),
        sa.Column("is_sample", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "search_tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(goal, ''))",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.CheckConstraint(
            "state IN ('researching', 'producing', 'ready', 'idle', 'archived')",
            name="ck_project_state",
        ),
    )
    op.create_index(
        "ix_project_active_updated",
        "project",
        ["updated_at"],
        postgresql_where=sa.text("state <> 'archived'"),
        postgresql_include=["slug", "title", "state", "needs_you"],
    )
    op.create_index(
        "ix_project_needs_you",
        "project",
        ["updated_at"],
        postgresql_where=sa.text("needs_you = true"),
    )
    op.create_index("ix_project_search_tsv", "project", ["search_tsv"], postgresql_using="gin")

    op.create_table(
        "run",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column("kind", sa.String(32), nullable=False, server_default="explore"),
        sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("workflow_id", sa.String(255), nullable=True, unique=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "kind IN ('transcribe', 'triage', 'explore', 'produce', 'revise', 'more', 'combine')",
            name="ck_run_kind",
        ),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'done', 'failed', 'cancelled')",
            name="ck_run_state",
        ),
    )
    op.create_index(
        "ix_run_active",
        "run",
        ["state", "created_at"],
        postgresql_where=sa.text("state IN ('queued', 'running')"),
    )
    op.create_index("ix_run_project_created", "run", ["project_id", "created_at"])

    op.create_table(
        "task",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("run.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column(
            "parent_id", sa.Uuid(), sa.ForeignKey("task.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "capabilities",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("progress", sa.Float(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("workflow_id", sa.String(255), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'done', 'failed', 'cancelled')",
            name="ck_task_state",
        ),
        sa.CheckConstraint(
            "progress IS NULL OR (progress >= 0.0 AND progress <= 1.0)",
            name="ck_task_progress",
        ),
    )
    op.create_index(
        "ix_task_active",
        "task",
        ["state", "created_at"],
        postgresql_where=sa.text("state IN ('queued', 'running')"),
        postgresql_include=["project_id", "title", "progress"],
    )
    op.create_index(
        "ix_task_project_created",
        "task",
        ["project_id", "created_at"],
        postgresql_where=sa.text("project_id IS NOT NULL"),
    )
    op.create_index("ix_task_run_id", "task", ["run_id"])

    op.create_table(
        "message",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "capture_id", sa.Uuid(), sa.ForeignKey("capture.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("spoken_ms", sa.Integer(), nullable=True),
        sa.Column("transcription_state", sa.String(16), nullable=True),
        sa.Column("transcription_progress", sa.Float(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("role IN ('owner', 'director')", name="ck_message_role"),
        sa.CheckConstraint(
            "transcription_state IS NULL OR "
            "transcription_state IN ('pending', 'running', 'done', 'failed')",
            name="ck_message_transcription_state",
        ),
        sa.CheckConstraint(
            "transcription_progress IS NULL OR "
            "(transcription_progress >= 0.0 AND transcription_progress <= 1.0)",
            name="ck_message_transcription_progress",
        ),
    )
    op.create_index("ix_message_created_id", "message", ["created_at", "id"])
    op.create_index(
        "ix_message_project_created",
        "message",
        ["project_id", "created_at", "id"],
        postgresql_where=sa.text("project_id IS NOT NULL"),
    )

    op.create_table(
        "card",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "message_id", sa.Uuid(), sa.ForeignKey("message.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("state", sa.String(16), nullable=False, server_default="open"),
        sa.Column(
            "payload", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("answer", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "kind IN ('question', 'candidate_gallery', 'evidence', "
            "'change_to_approve', 'work_row', 'idea', 'fallback')",
            name="ck_card_kind",
        ),
        sa.CheckConstraint(
            "state IN ('open', 'answered', 'dismissed', 'invalid')",
            name="ck_card_state",
        ),
    )
    op.create_index(
        "ix_card_open_kind",
        "card",
        ["kind", "created_at"],
        postgresql_where=sa.text("state = 'open'"),
        postgresql_include=["project_id", "state"],
    )
    op.create_index(
        "ix_card_project_created",
        "card",
        ["project_id", "created_at"],
        postgresql_where=sa.text("project_id IS NOT NULL"),
    )
    op.create_index(
        "ix_card_message_id",
        "card",
        ["message_id"],
        postgresql_where=sa.text("message_id IS NOT NULL"),
    )

    op.create_table(
        "artifact",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("run.id", ondelete="SET NULL"), nullable=True),
        sa.Column(
            "task_id", sa.Uuid(), sa.ForeignKey("task.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("revision_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("title", sa.String(255), nullable=False, server_default=""),
        sa.Column("mime_type", sa.String(128), nullable=True),
        sa.Column("content", postgresql.JSONB(), nullable=True),
        sa.Column("path", sa.String(512), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column("search_text", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "search_tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(search_text, ''))",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.CheckConstraint("content IS NOT NULL OR path IS NOT NULL", name="ck_artifact_body"),
    )
    op.create_index("ix_artifact_project_kind", "artifact", ["project_id", "kind", "created_at"])
    op.create_index("ix_artifact_search_tsv", "artifact", ["search_tsv"], postgresql_using="gin")

    op.create_table(
        "transcript",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "capture_id", sa.Uuid(), sa.ForeignKey("capture.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "message_id", sa.Uuid(), sa.ForeignKey("message.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("variant", sa.String(32), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("words", postgresql.JSONB(), nullable=True),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "search_tsv",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('english', coalesce(text, ''))", persisted=True),
            nullable=False,
        ),
        sa.CheckConstraint(
            "variant IN ('raw', 'cleaned', 'interpretation')", name="ck_transcript_variant"
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'running', 'done', 'failed')", name="ck_transcript_state"
        ),
    )
    op.create_index("ix_transcript_capture_variant", "transcript", ["capture_id", "variant"])
    op.create_index(
        "ix_transcript_search_tsv", "transcript", ["search_tsv"], postgresql_using="gin"
    )

    op.create_table(
        "job_outbox",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("job_type", sa.String(32), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column(
            "payload", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "job_type IN ('start_transcription', 'start_explore', 'start_produce', "
            "'start_revise', 'stop_task', 'retry_task', 'card_answered', 'retry_revision')",
            name="ck_job_outbox_type",
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'dispatched', 'done', 'failed')", name="ck_job_outbox_state"
        ),
    )
    op.create_index(
        "ix_job_outbox_pending",
        "job_outbox",
        ["created_at"],
        postgresql_where=sa.text("state = 'pending'"),
    )

    op.create_table(
        "source",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("content_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("sha256", sa.String(64), nullable=True),
        sa.Column(
            "retrieved_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_table(
        "claim",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "source_id", sa.Uuid(), sa.ForeignKey("source.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="assumed"),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column("quote_verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("locator", sa.String(512), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "search_tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('english', coalesce(text, '') || ' ' || coalesce(quote, ''))",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('sourced', 'assumed', 'disputed', 'measured')", name="ck_claim_status"
        ),
    )
    op.create_index("ix_claim_project", "claim", ["project_id"])
    op.create_index("ix_claim_search_tsv", "claim", ["search_tsv"], postgresql_using="gin")

    op.create_table(
        "candidate",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("idea", sa.Text(), nullable=False, server_default=""),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("latest_ready_revision_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "ix_candidate_project_pos", "candidate", ["project_id", "position", "created_at"]
    )

    op.create_table(
        "setting",
        sa.Column("section", sa.String(32), primary_key=True),
        sa.Column(
            "data", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "secrets", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "section IN ('voices', 'models', 'proactive', 'limits', 'channel')",
            name="ck_setting_section",
        ),
    )

    op.create_table(
        "guidance_version",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, unique=True),
        sa.Column("teaching_guide", sa.Text(), nullable=False, server_default=""),
        sa.Column("visual_guide", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "pronunciation_glossary",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "accepted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_table(
        "guidance_proposal",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column(
            "base_version_id",
            sa.Uuid(),
            sa.ForeignKey("guidance_version.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "applied_version_id",
            sa.Uuid(),
            sa.ForeignKey("guidance_version.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("diff_text", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "proposed_content",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "evidence", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("state", sa.String(24), nullable=False, server_default="pending"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('teaching_guide', 'visual_guide', 'pronunciation_glossary')",
            name="ck_guidance_proposal_kind",
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'accepted', 'rejected', 'project_only')",
            name="ck_guidance_proposal_state",
        ),
    )
    op.create_index(
        "ix_guidance_proposal_pending",
        "guidance_proposal",
        ["created_at"],
        postgresql_where=sa.text("state = 'pending'"),
    )

    op.create_table(
        "revision",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "candidate_id",
            sa.Uuid(),
            sa.ForeignKey("candidate.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column(
            "parent_ids", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("branch", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("state", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("progress", sa.Float(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("change_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("cause_quote", sa.Text(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("title", sa.String(255), nullable=False, server_default=""),
        sa.Column(
            "mental_object",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "video_artifact_id",
            sa.Uuid(),
            sa.ForeignKey("artifact.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "poster_artifact_id",
            sa.Uuid(),
            sa.ForeignKey("artifact.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "srt_artifact_id",
            sa.Uuid(),
            sa.ForeignKey("artifact.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "vtt_artifact_id",
            sa.Uuid(),
            sa.ForeignKey("artifact.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "script", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "scenes", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "cues", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "claim_ids", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "voice", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "checks", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("render_sha256", sa.String(64), nullable=True),
        sa.Column(
            "guidance_version_id",
            sa.Uuid(),
            sa.ForeignKey("guidance_version.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("script_text", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "search_tsv",
            postgresql.TSVECTOR(),
            sa.Computed(
                "to_tsvector('english', coalesce(title, '') || ' ' || coalesce(script_text, ''))",
                persisted=True,
            ),
            nullable=False,
        ),
        sa.UniqueConstraint("candidate_id", "number", name="uq_revision_candidate_number"),
        sa.CheckConstraint(
            "state IN ('queued', 'scripting', 'voicing', 'animating', "
            "'rendering', 'checking', 'ready', 'failed')",
            name="ck_revision_state",
        ),
        sa.CheckConstraint(
            "progress IS NULL OR (progress >= 0.0 AND progress <= 1.0)",
            name="ck_revision_progress",
        ),
    )
    op.create_index("ix_revision_candidate_num", "revision", ["candidate_id", "number"])
    op.create_index(
        "ix_revision_in_flight",
        "revision",
        ["state", "updated_at"],
        postgresql_where=sa.text("state NOT IN ('ready', 'failed')"),
    )
    op.create_index("ix_revision_search_tsv", "revision", ["search_tsv"], postgresql_using="gin")

    op.create_foreign_key(
        "fk_project_suggested",
        "project",
        "revision",
        ["suggested_revision_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_artifact_revision", "artifact", "revision", ["revision_id"], ["id"], ondelete="SET NULL"
    )
    op.create_foreign_key(
        "fk_candidate_latest_ready",
        "candidate",
        "revision",
        ["latest_ready_revision_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "remark",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "revision_id",
            sa.Uuid(),
            sa.ForeignKey("revision.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "capture_id", sa.Uuid(), sa.ForeignKey("capture.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("at_ms", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("short", sa.String(128), nullable=False),
        sa.Column("panel", sa.String(64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_remark_revision_at", "remark", ["revision_id", "at_ms"])

    op.create_table(
        "event",
        sa.Column("seq", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "name IN ('message.created', 'message.updated', 'project.updated', "
            "'task.updated', 'revision.updated', 'card.updated', 'capture.updated', "
            "'publish.updated')",
            name="ck_event_name",
        ),
    )

    op.execute(
        """
        CREATE FUNCTION studio_event_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'event table is append-only'; END $$;
        CREATE TRIGGER event_no_mutate BEFORE UPDATE OR DELETE ON event
        FOR EACH ROW EXECUTE FUNCTION studio_event_append_only();
        """
    )

    op.create_table(
        "approval",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "revision_id",
            sa.Uuid(),
            sa.ForeignKey("revision.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("render_sha256", sa.String(64), nullable=False),
        sa.Column("intent_digest", sa.String(64), nullable=False),
        sa.Column(
            "intent", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("state", sa.String(16), nullable=False, server_default="active"),
        sa.Column(
            "approved_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('active', 'invalidated', 'consumed', 'revoked')",
            name="ck_approval_state",
        ),
    )
    op.create_index(
        "ix_approval_active",
        "approval",
        ["revision_id"],
        postgresql_where=sa.text("state = 'active'"),
    )

    op.create_table(
        "publish_operation",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "revision_id",
            sa.Uuid(),
            sa.ForeignKey("revision.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "approval_id",
            sa.Uuid(),
            sa.ForeignKey("approval.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "project_id", sa.Uuid(), sa.ForeignKey("project.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("state", sa.String(32), nullable=False, server_default="draft"),
        sa.Column(
            "intent", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("intent_digest", sa.String(64), nullable=True),
        sa.Column("youtube_video_id", sa.String(64), nullable=True),
        sa.Column("youtube_url", sa.Text(), nullable=True),
        sa.Column(
            "playlist_ids",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "state IN ('draft', 'requested', 'uploading', 'processing', 'processed', "
            "'published', 'scheduled', 'failed', 'unknown')",
            name="ck_publish_operation_state",
        ),
    )
    op.create_index("ix_publish_project_state", "publish_operation", ["project_id", "state"])


def downgrade() -> None:
    op.drop_table("publish_operation")
    op.drop_table("approval")
    op.execute("DROP TRIGGER IF EXISTS event_no_mutate ON event")
    op.execute("DROP FUNCTION IF EXISTS studio_event_append_only()")
    op.drop_table("event")
    op.drop_table("remark")
    op.drop_constraint("fk_candidate_latest_ready", "candidate", type_="foreignkey")
    op.drop_constraint("fk_artifact_revision", "artifact", type_="foreignkey")
    op.drop_constraint("fk_project_suggested", "project", type_="foreignkey")
    op.drop_table("revision")
    op.drop_table("guidance_proposal")
    op.drop_table("guidance_version")
    op.drop_table("setting")
    op.drop_table("candidate")
    op.drop_table("claim")
    op.drop_table("source")
    op.drop_table("job_outbox")
    op.drop_table("transcript")
    op.drop_table("artifact")
    op.drop_table("card")
    op.drop_table("message")
    op.drop_table("task")
    op.drop_table("run")
    op.drop_table("project")
