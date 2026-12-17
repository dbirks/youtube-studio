"""Scripted end-to-end tests for the review-remarks pipeline.

A review capture becomes pinned Remarks, one start_revise job per candidate,
an answered question, and one short reply. A note that names a video goes the
same way without video time. A plain note keeps its old triage behavior.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text
from tests.director.scripted_models import make_scripted_model_factory

from studio.capture.storage import ChunkStorage
from studio.config import Settings
from studio.director.config import set_model_override
from studio.director.db import get_sync_engine, utcnow
from studio.director.explore_steps import set_research_test_hooks
from studio.director.intake import DirectorWorker
from studio.director.triage_steps import set_asr_override
from studio.voice.asr import AsrSegment, AsrWord, TranscriptResult

ASR_DURATION_S = 20.0


def _word_at(word: str, start_s: float) -> AsrWord:
    return AsrWord(text=word, start_s=start_s, end_s=start_s + 0.3)


def _wire(
    asr_text: str,
    review_plan: dict[str, Any] | str | None,
    *,
    words: list[AsrWord] | None = None,
    scenario: str = "happy",
) -> None:
    """Script the models: review_plan gets *review_plan* (dict or 'fail'), the rest delegated."""
    base = make_scripted_model_factory(scenario)
    state = {"review_calls": 0}

    def factory(model_name: str, role_hint: str) -> FunctionModel:
        if role_hint != "review_plan":
            return base(model_name, role_hint)

        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            state["review_calls"] += 1
            tool_name = info.output_tools[0].name if info.output_tools else "final_result"
            if review_plan == "fail" or review_plan is None:
                return ModelResponse(parts=[TextPart("ok")])
            if isinstance(review_plan, list):
                payload = review_plan[min(state["review_calls"] - 1, len(review_plan) - 1)]
            else:
                payload = review_plan
            return ModelResponse(parts=[ToolCallPart(tool_name, payload)])

        return FunctionModel(respond)

    set_model_override(factory)

    async def _fake_asr(path: Path, model: str) -> TranscriptResult:
        return TranscriptResult(
            text=asr_text,
            words=words or [],
            segments=[AsrSegment(text=asr_text, start_s=0.0, end_s=ASR_DURATION_S)],
            model=model,
            duration_s=ASR_DURATION_S,
        )

    set_asr_override(_fake_asr)


async def _wait_until(cond, timeout_s: float = 60.0):
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        val = cond()
        if val:
            return val
        await asyncio.sleep(0.05)
    raise TimeoutError("timed out waiting for workflow condition")


def _scalar(eng, sql: str, **params):
    with eng.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


def _rows(eng, sql: str, **params):
    with eng.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _seed_project_with_two_candidates(eng) -> dict[str, str]:
    pid, cand_a, rev_a, cand_b, rev_b = (uuid.uuid4() for _ in range(5))
    now = utcnow()
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, needs_you, "
                "created_at, updated_at) VALUES (:id, :slug, 'Shelf growth', 'G', 'producing', "
                "'', false, :now, :now)"
            ),
            {"id": pid, "slug": f"shelf-{pid.hex[:8]}", "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position) "
                "VALUES (:id, :pid, 'Shelf one', 'I', 0)"
            ),
            {"id": cand_a, "pid": pid},
        )
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position) "
                "VALUES (:id, :pid, 'Second take', 'I', 1)"
            ),
            {"id": cand_b, "pid": pid},
        )
        scenes_a = json.dumps(
            [
                {"id": "a1", "title": "First scene", "start_ms": 0, "end_ms": 6000},
                {"id": "a2", "title": "Shelf scene", "start_ms": 6000, "end_ms": 12000},
            ]
        )
        scenes_b = json.dumps(
            [
                {"id": "b1", "title": "Intro", "start_ms": 0, "end_ms": 5000},
                {"id": "b2", "title": "Main", "start_ms": 5000, "end_ms": 15000},
            ]
        )
        conn.execute(
            text(
                "INSERT INTO revision (id, candidate_id, project_id, number, state, scenes) "
                "VALUES (:id, :cid, :pid, 1, 'ready', CAST(:scenes AS jsonb))"
            ),
            {"id": rev_a, "cid": cand_a, "pid": pid, "scenes": scenes_a},
        )
        conn.execute(
            text(
                "INSERT INTO revision (id, candidate_id, project_id, number, state, scenes) "
                "VALUES (:id, :cid, :pid, 1, 'ready', CAST(:scenes AS jsonb))"
            ),
            {"id": rev_b, "cid": cand_b, "pid": pid, "scenes": scenes_b},
        )
        conn.execute(
            text("UPDATE candidate SET latest_ready_revision_id = :rev WHERE id = :cid"),
            {"rev": rev_a, "cid": cand_a},
        )
        conn.execute(
            text("UPDATE candidate SET latest_ready_revision_id = :rev WHERE id = :cid"),
            {"rev": rev_b, "cid": cand_b},
        )
    return {
        "project_id": str(pid),
        "candidate_a": str(cand_a),
        "revision_a": str(rev_a),
        "candidate_b": str(cand_b),
        "revision_b": str(rev_b),
    }


def _insert_capture(
    eng,
    *,
    cap_id: uuid.UUID,
    kind: str,
    events: list[tuple[int, str, dict[str, Any]]] | None = None,
    audio: Path | None = None,
) -> None:
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
                "last_activity_at, finalized_at, saved_through_ms) "
                "VALUES (:id, :clid, :kind, 'finalized', 'audio/webm', :now, :now, :now, 20000)"
            ),
            {"id": cap_id, "clid": uuid.uuid4(), "kind": kind, "now": datetime.now(UTC)},
        )
        for seq, (at_ms, etype, payload) in enumerate(events or []):
            conn.execute(
                text(
                    "INSERT INTO capture_event (id, capture_id, client_seq, at_ms, type, payload) "
                    "VALUES (:id, :cid, :seq, :at_ms, :type, CAST(:payload AS jsonb))"
                ),
                {
                    "id": uuid.uuid4(),
                    "cid": cap_id,
                    "seq": seq,
                    "at_ms": at_ms,
                    "type": etype,
                    "payload": json.dumps(payload),
                },
            )
        conn.execute(
            text(
                "INSERT INTO transcription_job (id, capture_id, state) "
                "VALUES (:id, :cid, 'pending')"
            ),
            {"id": uuid.uuid4(), "cid": cap_id},
        )


REVIEW_TEXT = (
    "Um, let me see here. Make the arrow in the first scene bigger. No, forget that. "
    "Keep the shelf timing, this part works. Make the labels on the shelf bigger too. "
    "In the second take, trim the long intro. Overall the voice is calm and clear. "
    "Why does the shelf appear before the explanation?"
)

REVIEW_WORDS = [
    _word_at("Um,", 0.2),
    _word_at("Make", 1.5),  # sentence 1: withdrawn request
    _word_at("No,", 4.0),  # sentence 2: the retraction
    _word_at("Keep", 5.5),  # sentence 3: praise
    _word_at("Make", 8.0),  # sentence 4: surviving request (candidate A)
    _word_at("In", 11.0),  # sentence 5: request (candidate B, after the switch)
    _word_at("Overall", 14.0),  # sentence 6: overall praise
    _word_at("Why", 17.0),  # sentence 7: question
]

REVIEW_EVENTS = [
    (500, "candidate", {"candidate_id": "__CAND_A__"}),
    (500, "revision", {"revision_id": "__REV_A__", "candidate_id": "__CAND_A__"}),
    (500, "play", {"at_ms": 0}),
    (10000, "candidate", {"candidate_id": "__CAND_B__"}),
    (10000, "revision", {"revision_id": "__REV_B__", "candidate_id": "__CAND_B__"}),
    (10500, "seek", {"time_ms": 12500}),
    (11000, "panel", {"section": "model"}),
]


def _review_plan_items(ids: dict[str, str]) -> dict[str, Any]:
    return {
        "items": [
            {"kind": "chatter", "quote": "Um, let me see here."},
            {
                "kind": "change_request",
                "quote": "Make the arrow in the first scene bigger.",
                "short": "Bigger arrow",
                "candidate_id": ids["candidate_a"],
            },
            {
                "kind": "praise",
                "quote": "Keep the shelf timing, this part works.",
                "short": "Keep timing",
                "candidate_id": ids["candidate_a"],
            },
            {
                "kind": "change_request",
                "quote": "Make the labels on the shelf bigger too.",
                "short": "Bigger labels",
                "candidate_id": ids["candidate_a"],
            },
            {
                "kind": "change_request",
                "quote": "trim the long intro",
                "short": "Trim intro",
                "candidate_id": ids["candidate_b"],
            },
            {
                "kind": "praise",
                "quote": "Overall the voice is calm and clear.",
                "short": "Calm voice",
                "scope": "overall",
                "candidate_id": ids["candidate_b"],
            },
            {
                "kind": "question",
                "quote": "Why does the shelf appear before the explanation?",
                "candidate_id": ids["candidate_b"],
            },
        ],
        "reply_text": (
            "For Shelf one: I will change 'Make the labels on the shelf bigger too.' "
            "and keep 'Keep the shelf timing, this part works.' For Second take: I "
            "will change 'trim the long intro' and keep 'Overall the voice is calm "
            "and clear.' The shelf appears before the explanation because it sets "
            "up the example; I can reorder that if you prefer."
        ),
    }


async def test_review_capture_two_candidates_withdrawal_and_reply(
    director_settings: Settings, dbos_schema: str, tmp_path: Path
):
    eng = get_sync_engine(director_settings.database_url)
    ids = _seed_project_with_two_candidates(eng)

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

    events = [
        (at, etype, {k: _resolve(v) for k, v in payload.items()})
        for at, etype, payload in REVIEW_EVENTS
    ]
    cap_id = uuid.uuid4()
    audio_path = ChunkStorage(director_settings.media_dir).joined_audio_path(cap_id)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"OggS-fake")
    _insert_capture(eng, cap_id=cap_id, kind="review", events=events)
    _wire(REVIEW_TEXT, _review_plan_items(ids), words=REVIEW_WORDS)

    worker = DirectorWorker(
        director_settings, executor_id="review-e2e", dbos_schema=dbos_schema, poll_interval_s=0.05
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
        await _wait_until(
            lambda: (
                _scalar(
                    eng,
                    "SELECT count(*) FROM job_outbox WHERE job_type = 'start_revise'",
                )
                == 2
            )
        )

        remarks = _rows(
            eng,
            "SELECT revision_id, at_ms, text, short, panel FROM remark "
            "WHERE capture_id = :cid ORDER BY at_ms",
            cid=cap_id,
        )
        # 5 remarks: the withdrawn request and the chatter are not pinned.
        assert len(remarks) == 5
        by_rev = {}
        for r in remarks:
            by_rev.setdefault(str(r["revision_id"]), []).append(r)
        rev_a_rems = by_rev[ids["revision_a"]]
        rev_b_rems = by_rev[ids["revision_b"]]
        assert [r["text"] for r in rev_a_rems] == [
            "Keep the shelf timing, this part works.",
            "Make the labels on the shelf bigger too.",
        ]
        assert [r["at_ms"] for r in rev_a_rems] == [5000, 7500]  # video time at sentence start
        assert [r["text"] for r in rev_b_rems] == [
            "trim the long intro",
            "Overall the voice is calm and clear.",
            "Why does the shelf appear before the explanation?",
        ]
        # Video times clamped to revision B's length (scenes end at 15000ms).
        assert [r["at_ms"] for r in rev_b_rems] == [13000, 15000, 15000]
        assert all(r["panel"] == "model" for r in rev_b_rems)
        assert any("Make the arrow" not in r["text"] for r in remarks)
        assert not any("Make the arrow" in r["text"] for r in remarks)

        # One start_revise job per candidate, each with its remarks and keep notes.
        jobs = _rows(
            eng,
            "SELECT target_id, payload FROM job_outbox WHERE job_type = 'start_revise' "
            "ORDER BY created_at",
        )
        assert len(jobs) == 2
        job_by_rev = {str(j["target_id"]): j["payload"] for j in jobs}
        job_a = job_by_rev[ids["revision_a"]]
        job_b = job_by_rev[ids["revision_b"]]
        assert job_a["candidate_id"] == ids["candidate_a"]
        assert len(job_a["remark_ids"]) == 2  # praise + surviving request
        assert job_a["keep_quotes"] == ["Keep the shelf timing, this part works."]
        assert "Make the labels on the shelf bigger too." in job_a["note"]
        assert "Make the arrow" not in job_a["note"]  # withdrawn
        assert job_b["candidate_id"] == ids["candidate_b"]
        assert len(job_b["remark_ids"]) == 3
        assert job_b["keep_quotes"] == ["Overall the voice is calm and clear."]
        assert "whole video" in job_b["note"]

        # The question got no job; it is answered in the one reply message.
        revise_runs = _rows(eng, "SELECT id, kind, note FROM run WHERE kind = 'revise'")
        assert len(revise_runs) == 2
        # The reply is committed in its own effect after the jobs; wait for it.
        await _wait_until(
            lambda: _scalar(eng, "SELECT count(*) FROM message WHERE role = 'director'") >= 1
        )
        dir_msgs = _rows(
            eng, "SELECT text FROM message WHERE role = 'director' ORDER BY created_at"
        )
        assert len(dir_msgs) == 1
        # The reply names each change under the candidate of its job.
        assert "Make the labels" in dir_msgs[0]["text"]
        assert "shelf timing" in dir_msgs[0]["text"]
        assert "trim the long intro" in dir_msgs[0]["text"]
        assert "Shelf one" in dir_msgs[0]["text"]
        assert "Second take" in dir_msgs[0]["text"]

        # The artifact keeps the whole moment table, including what was withdrawn.
        art = _rows(
            eng,
            "SELECT content FROM artifact WHERE kind = 'review_moments' AND project_id = :pid",
            pid=ids["project_id"],
        )
        assert len(art) == 1
        content = art[0]["content"]
        assert len(content["moments"]) == 8
        withdrawn = [i for i in content["items"] if i.get("withdrawn")]
        assert len(withdrawn) == 1
        assert withdrawn[0]["quote"] == "Make the arrow in the first scene bigger."
        assert content["withdrawn"][0]["phrase"].lower().startswith("no, forget that")
        scenes = {m["index"]: m["scene"] for m in content["moments"]}
        assert scenes[3] == "First scene"  # praise at video 5000
        assert scenes[5] == "Main"  # request on candidate B at video 13000
        # Chatter stayed in the transcript only.
        raw = _scalar(
            eng,
            "SELECT text FROM transcript WHERE capture_id = :cid AND variant = 'raw'",
            cid=cap_id,
        )
        assert "Um, let me see here." in raw
    finally:
        await worker.stop(destroy_dbos=True)


async def test_note_naming_a_video_goes_the_same_way_without_timing(
    director_settings: Settings, dbos_schema: str
):
    """Requirement 6: a kind 'note' that mentions a video by name is pinned the
    same way, but carries no video time (there is no playhead to anchor)."""
    eng = get_sync_engine(director_settings.database_url)
    ids = _seed_project_with_two_candidates(eng)
    cap_id = uuid.uuid4()
    audio_path = ChunkStorage(director_settings.media_dir).joined_audio_path(cap_id)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"OggS-fake")
    _insert_capture(eng, cap_id=cap_id, kind="note")
    note_text = "In the shelf one, the labels are too small."
    _wire(
        note_text,
        {
            "items": [
                {
                    "kind": "change_request",
                    "quote": "the labels are too small",
                    "short": "Bigger labels",
                    "candidate_id": ids["candidate_a"],
                }
            ],
            "reply_text": "On the shelf candidate I will make the labels bigger.",
        },
    )

    worker = DirectorWorker(
        director_settings, executor_id="review-note", dbos_schema=dbos_schema, poll_interval_s=0.05
    )
    await worker.start()
    try:
        await _wait_until(
            lambda: (
                _scalar(
                    eng,
                    "SELECT count(*) FROM job_outbox WHERE job_type = 'start_revise'",
                )
                == 1
            )
        )
        remarks = _rows(
            eng, "SELECT revision_id, at_ms, text FROM remark WHERE capture_id = :cid", cid=cap_id
        )
        assert len(remarks) == 1
        assert remarks[0]["revision_id"].__str__() == ids["revision_a"]
        assert remarks[0]["at_ms"] == 0  # no video time for a note
        assert remarks[0]["text"] == "the labels are too small"
        job = _rows(eng, "SELECT payload FROM job_outbox WHERE job_type = 'start_revise'")[0][
            "payload"
        ]
        assert job["candidate_id"] == ids["candidate_a"]
        assert job["revision_id"] == ids["revision_a"]
        art = _rows(
            eng,
            "SELECT content FROM artifact WHERE kind = 'review_moments'",
        )[0]["content"]
        assert all(m["video_at_ms"] == 0 for m in art["moments"])
        assert art["items"][0]["timing_source"] in ("segment", "estimated", "none")
    finally:
        await worker.stop(destroy_dbos=True)


async def test_plain_note_keeps_its_old_triage_behavior(
    director_settings: Settings, dbos_schema: str
):
    """A note that names no video is delegated to the existing triage chain."""
    from tests.director.scripted_models import (
        ScriptedResearchProvider,
        _fake_resolve,
        _make_fake_fetch_transport,
    )

    set_research_test_hooks(
        search_providers=[ScriptedResearchProvider()],
        fetch_transport=_make_fake_fetch_transport(),
        fetch_resolver=_fake_resolve,
    )
    eng = get_sync_engine(director_settings.database_url)
    _seed_project_with_two_candidates(eng)  # candidates exist but are not named
    cap_id = uuid.uuid4()
    audio_path = ChunkStorage(director_settings.media_dir).joined_audio_path(cap_id)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"OggS-fake")
    _insert_capture(eng, cap_id=cap_id, kind="note")
    # The review planner fails (no usable plan); triage takes over as before.
    _wire("Let us start a new project about PLE weights", "fail")

    worker = DirectorWorker(
        director_settings,
        executor_id="review-delegate",
        dbos_schema=dbos_schema,
        poll_interval_s=0.05,
    )
    await worker.start()
    try:
        await _wait_until(
            lambda: _scalar(eng, "SELECT count(*) FROM artifact WHERE kind = 'triage'") >= 1
        )
        with eng.connect() as conn:
            proj_titles = [r[0] for r in conn.execute(text("SELECT title FROM project")).all()]
            assert "PLE Weights" in proj_titles  # triage created the project
            assert conn.execute(text("SELECT count(*) FROM remark")).scalar_one() == 0
            assert (
                conn.execute(
                    text("SELECT count(*) FROM artifact WHERE kind = 'review_moments'")
                ).scalar_one()
                == 0
            )
            assert conn.execute(text("SELECT count(*) FROM job_outbox")).scalar_one() == 0
    finally:
        await worker.stop(destroy_dbos=True)


async def test_review_capture_falls_back_to_triage_when_planner_fails(
    director_settings: Settings, dbos_schema: str
):
    """If the review planner cannot produce a plan, the old remark/revise path
    still pins the feedback, so nothing is lost."""
    eng = get_sync_engine(director_settings.database_url)
    ids = _seed_project_with_two_candidates(eng)
    cap_id = uuid.uuid4()
    audio_path = ChunkStorage(director_settings.media_dir).joined_audio_path(cap_id)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"OggS-fake")
    events = [
        (0, "revision", {"revision_id": ids["revision_a"]}),
        (0, "seek", {"time_ms": 12500}),
        (0, "panel", {"section": "script"}),
    ]
    _insert_capture(eng, cap_id=cap_id, kind="review", events=events)
    _wire("Slow down the cache shelf animation here. This label looks crisp.", "fail")

    worker = DirectorWorker(
        director_settings,
        executor_id="review-fallback",
        dbos_schema=dbos_schema,
        poll_interval_s=0.05,
    )
    await worker.start()
    try:
        await _wait_until(lambda: _scalar(eng, "SELECT count(*) FROM remark") >= 2)
        await _wait_until(
            lambda: _scalar(eng, "SELECT count(*) FROM message WHERE role = 'director'") >= 1
        )
        remarks = _rows(
            eng,
            "SELECT at_ms, panel, text FROM remark WHERE revision_id = :rid",
            rid=ids["revision_a"],
        )
        assert all(r["at_ms"] == 12500 and r["panel"] == "script" for r in remarks)
        assert _scalar(eng, "SELECT count(*) FROM run WHERE kind = 'revise'") >= 1
        assert (
            _scalar(eng, "SELECT count(*) FROM artifact WHERE kind = 'review_moments'") == 0
        )  # fallback uses the triage artifact
        assert _scalar(eng, "SELECT count(*) FROM message WHERE role = 'director'") == 1
    finally:
        await worker.stop(destroy_dbos=True)


async def test_paraphrased_quote_is_rejected_and_repaired(
    director_settings: Settings, dbos_schema: str
):
    """Code checks every quote: a paraphrase is rejected, the model repairs it."""
    eng = get_sync_engine(director_settings.database_url)
    ids = _seed_project_with_two_candidates(eng)
    cap_id = uuid.uuid4()
    audio_path = ChunkStorage(director_settings.media_dir).joined_audio_path(cap_id)
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"OggS-fake")
    _insert_capture(eng, cap_id=cap_id, kind="review")
    text_ = "Make the labels on the shelf bigger too."
    bad_first = {
        "items": [
            {
                "kind": "change_request",
                "quote": "enlarge the shelf lettering please",  # not spoken
                "candidate_id": ids["candidate_a"],
            }
        ],
        "reply_text": "x",
    }
    good_second = {
        "items": [
            {
                "kind": "change_request",
                "quote": "Make the labels on the shelf bigger too.",
                "short": "Bigger labels",
                "candidate_id": ids["candidate_a"],
            }
        ],
        "reply_text": "On the shelf candidate I will make the labels bigger.",
    }
    _wire(text_, [bad_first, good_second])

    worker = DirectorWorker(
        director_settings,
        executor_id="review-repair",
        dbos_schema=dbos_schema,
        poll_interval_s=0.05,
    )
    await worker.start()
    try:
        await _wait_until(lambda: _scalar(eng, "SELECT count(*) FROM remark") >= 1)
        remarks = _rows(eng, "SELECT text FROM remark WHERE capture_id = :cid", cid=cap_id)
        assert [r["text"] for r in remarks] == ["Make the labels on the shelf bigger too."]
    finally:
        await worker.stop(destroy_dbos=True)
