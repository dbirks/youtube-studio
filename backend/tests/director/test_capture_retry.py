"""A retried review note produces its remark: the Retry press re-runs the workflow.

A capture whose first workflow died (the model endpoint returned 404) keeps
its audio and a failed transcription job. The Retry endpoint
(core/services/captures.py) puts the job back to ``queued`` and writes a
``start_transcription`` outbox row; the worker claims the row and enqueues
``capture_workflow`` under ``retry-{capture_id}-{outbox hex}`` — a fresh id
per press. DBOS would otherwise hand back the failed first attempt's stored
result under ``review-{capture_id}`` and the note could never be retried
(the same fault revision Retry fixed in production_intake).
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text
from tests.director.test_review_workflow import (
    REVIEW_EVENTS,
    REVIEW_TEXT,
    REVIEW_WORDS,
    _insert_capture,
    _review_plan_items,
    _rows,
    _scalar,
    _seed_project_with_two_candidates,
    _wait_until,
    _wire,
)

from studio.capture.storage import ChunkStorage
from studio.config import Settings
from studio.director.db import get_sync_engine
from studio.director.intake import DirectorWorker


def _resolve_events(ids: dict[str, str]) -> list[tuple[int, str, dict[str, Any]]]:
    def _resolve(val: Any) -> Any:
        if not isinstance(val, str):
            return val
        for token, real in (
            ("__CAND_A__", ids["candidate_a"]),
            ("__REV_A__", ids["revision_a"]),
            ("__CAND_B__", ids["candidate_b"]),
            ("__REV_B__", ids["revision_b"]),
        ):
            val = val.replace(token, real)
        return val

    return [
        (at, etype, {k: _resolve(v) for k, v in payload.items()})
        for at, etype, payload in REVIEW_EVENTS
    ]


async def test_retry_of_failed_review_note_produces_remarks(
    director_settings: Settings, dbos_schema: str, tmp_path: Path
):
    eng = get_sync_engine(director_settings.database_url)
    ids = _seed_project_with_two_candidates(eng)
    cap_id = uuid.uuid4()
    audio_path = ChunkStorage(director_settings.media_dir).joined_audio_path(cap_id)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"OggS-fake")
    _insert_capture(eng, cap_id=cap_id, kind="review", events=_resolve_events(ids))
    # The first attempt died on the model endpoint's 404: the job is failed
    # and keeps the exception's first line (db_ops.exception_summary).
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE transcription_job SET state = 'failed', "
                "failure = '404 page not found' WHERE capture_id = :cid"
            ),
            {"cid": cap_id},
        )
    _wire(REVIEW_TEXT, _review_plan_items(ids), words=REVIEW_WORDS)

    # The Retry press, exactly what core/services/captures.py writes: the
    # job back to queued with its failure cleared, and a fresh
    # start_transcription outbox row for the worker to claim.
    outbox_id = uuid.uuid4()
    with eng.begin() as conn:
        conn.execute(
            text(
                "UPDATE transcription_job SET state = 'queued', failure = NULL "
                "WHERE capture_id = :cid"
            ),
            {"cid": cap_id},
        )
        conn.execute(
            text(
                "INSERT INTO job_outbox (id, job_type, target_id, run_id, payload, state) "
                "VALUES (:id, 'start_transcription', :cid, NULL, "
                "CAST(:payload AS jsonb), 'pending')"
            ),
            {"id": outbox_id, "cid": cap_id, "payload": json.dumps({"capture_id": str(cap_id)})},
        )

    worker = DirectorWorker(
        director_settings,
        executor_id="capture-retry-e2e",
        dbos_schema=dbos_schema,
        poll_interval_s=0.05,
    )
    await worker.start()
    try:
        await _wait_until(
            lambda: (
                _scalar(
                    eng, "SELECT state FROM transcription_job WHERE capture_id = :cid", cid=cap_id
                )
                == "done"
            )
        )
        # The retried review note produced its remark: 5 pinned items, the
        # withdrawn request and the chatter unpinned (as the first attempt).
        remarks = _rows(
            eng,
            "SELECT revision_id, text FROM remark WHERE capture_id = :cid ORDER BY at_ms",
            cid=cap_id,
        )
        assert len(remarks) == 5
        assert any("Make the labels on the shelf bigger too." in r["text"] for r in remarks)

        # The retry ran under its own workflow id, carrying the outbox row's
        # hex — not the first attempt's review-{capture_id}.
        with eng.connect() as conn:
            wfids = [
                row[0]
                for row in conn.execute(
                    text(
                        f"SELECT workflow_uuid FROM {dbos_schema}.workflow_status "
                        "WHERE workflow_uuid LIKE :pattern"
                    ),
                    {"pattern": f"retry-{cap_id}-%"},
                ).all()
            ]
        assert wfids == [f"retry-{cap_id}-{outbox_id.hex[:12]}"]

        # The row was claimed for the retry and the failure marker is gone.
        # 'dispatched' is the claim; 'done' is the workflow's last step, which
        # can land before this poll on a slow runner (seen on the 2-core CI:
        # the job is done before the outbox row is marked done, so both are
        # legitimate end states of a successful retry).
        assert _scalar(eng, "SELECT state FROM job_outbox WHERE id = :id", id=outbox_id) in (
            "dispatched",
            "done",
        )
        assert (
            _scalar(
                eng,
                "SELECT failure FROM transcription_job WHERE capture_id = :cid",
                cid=cap_id,
            )
            is None
        )
    finally:
        await worker.stop(destroy_dbos=True)
