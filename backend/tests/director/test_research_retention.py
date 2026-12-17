"""Tests for research retention, budget fallback, history pruning, derived claims, and checks."""

from __future__ import annotations

import json
import uuid

import httpx
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text
from tests.director.scripted_models import _fake_resolve

from studio.config import Settings
from studio.director.agents_explore import run_child_task_agent
from studio.director.config import load_runtime_config, set_model_override
from studio.director.db import get_sync_engine, utcnow
from studio.director.db_work import save_source
from studio.director.explore_steps import (
    set_research_test_hooks,
    set_runtime_settings,
    step_persist_explore_outputs,
    step_plan_round,
    step_synthesize_and_judge,
)
from studio.director.policy import (
    EXPLORE_PARENT_CAPABILITIES,
    extract_owner_questions,
    find_ungrounded_details,
    map_questions_to_claims,
)
from studio.director.report import build_project_report
from studio.director.schemas import ClaimProposal, MentalObjectSpec, PlanTask, TreatmentSpec
from studio.director.tools import ChildToolDeps


def _seed_proj_run_task(db_url: str) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    pid, rid, tid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    eng = get_sync_engine(db_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project "
                "(id, slug, title, goal, state, status_line, needs_you, created_at, updated_at) "
                "VALUES (:id, :slug, 'Test', 'Goal', 'researching', '', false, :now, :now)"
            ),
            {"id": pid, "slug": f"r-{pid.hex[:8]}", "now": utcnow()},
        )
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, created_at, updated_at) "
                "VALUES (:id, :pid, 'explore', 'running', :now, :now)"
            ),
            {"id": rid, "pid": pid, "now": utcnow()},
        )
        conn.execute(
            text(
                "INSERT INTO task (id, run_id, project_id, title, goal, capabilities, state, "
                "created_at, updated_at) VALUES (:id, :rid, :pid, 'T1', 'G', '[]'::jsonb, "
                "'running', :now, :now)"
            ),
            {"id": tid, "rid": rid, "pid": pid, "now": utcnow()},
        )
    return pid, rid, tid


def test_policy_has_no_word_list_and_checks_owner_questions():
    from studio.director import policy

    assert not hasattr(policy, "_COMMON_CAPITALIZED_WORDS")
    assert not hasattr(policy, "_GENERIC_ACRONYMS")

    note = (
        "I keep hearing that the new DeepSeek and the new Qwen models have lookup tables. "
        "What is actually in the table? Why would you want to look something up when you "
        "already have all those layers? Do DeepSeek and Qwen do it the same way or not? "
        "I'd like a short video that makes it click for me."
    )
    qs = extract_owner_questions(note)
    assert len(qs) == 3
    assert "What is actually in the table?" in qs
    assert "Do DeepSeek and Qwen do it the same way or not?" in qs

    # Only DeepSeek claims -> "Do DeepSeek and Qwen..." and "Why..." stay unanswered.
    ds_only = [
        {"text": "DeepSeek stores static n-gram embedding rows in the table.", "quote": "n-gram"}
    ]
    mapped = map_questions_to_claims(qs, ds_only, context_text=note)
    by_q = {m["question"]: m["answered"] for m in mapped}
    assert by_q["Do DeepSeek and Qwen do it the same way or not?"] is False
    why_q = "Why would you want to look something up when you already have all those layers?"
    assert by_q[why_q] is False

    # Suspicious name rule: sentence-initial words and words in source/note are allowed;
    # invented mid-sentence/inner-cap/digit names are caught.
    claims = [ClaimProposal(text="DeepSeek uses an n-gram table with 16 heads.")]
    mo = MentalObjectSpec(
        summary="Looking up a phrase returns a prebuilt row. Layers skip work using Vortex.",
        mechanism="Hash tables route tokens in Qwen4.",
        picture="Vertical stack.",
        maps_to=["16 heads -> row"],
        breaks_at=["Collisions"],
        viewer_can_predict=["Same phrase hits same row"],
    )
    tr = TreatmentSpec(
        title="How tables save work",
        mental_model="Static lookup",
        spatial_representation="Stack and shelf",
        what_moves_and_why="Rows move",
        where_it_breaks="Collisions",
        viewer_can_predict="16 heads",
    )
    bad = find_ungrounded_details(
        mo, [tr], claims, evidence_texts=["DeepSeek uses an n-gram table.", "Layers skip work."]
    )
    assert "Vortex" in bad["proper_names"]
    assert "Qwen4" in bad["proper_names"]
    assert "Looking" not in bad["proper_names"]
    assert "Layers" not in bad["proper_names"]


async def test_fetch_nudge_history_pruning_and_budget_fallback(director_settings: Settings):
    models_cfg, _ = load_runtime_config(director_settings)
    pid, rid, tid = _seed_proj_run_task(director_settings.database_url)

    long_page = "\n".join(
        [f"Boilerplate header line {i}" for i in range(120)]
        + [
            "Qwen4 config places ple_layer_ids at layer 2 with ngram_size 3.",
            'Exact quote: "ple_layer_ids": [2] and "ngram_size": 3 in config.',
        ]
        + [f"Trailing footer line {i}" for i in range(120)]
    )
    page_url = "https://example.org/qwen4-long"

    def transport_handler(req: httpx.Request) -> httpx.Response:
        if str(req.url) == page_url:
            return httpx.Response(200, headers={"content-type": "text/plain"}, text=long_page)
        if "huggingface.co/api/models" in str(req.url):
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json=[
                    {
                        "id": "Qwen/Qwen4-35B-A3B",
                        "createdAt": "2026-12-10T00:00:00Z",
                        "lastModified": "2026-12-15T00:00:00Z",
                        "downloads": 1000,
                        "likes": 50,
                    }
                ],
            )
        return httpx.Response(404, text="not found")

    seen_histories: list[str] = []
    seen_tools_per_step: list[set[str]] = []

    def nudge_factory(model_name: str, role_hint: str) -> FunctionModel:
        step = {"n": 0}

        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            step["n"] += 1
            seen_histories.append(str(messages))
            seen_tools_per_step.append({t.name for t in info.function_tools})
            if step["n"] == 1:
                return ModelResponse(
                    parts=[ToolCallPart("list_recent_models", {"maker_or_query": "Qwen"})]
                )
            if step["n"] == 2:
                return ModelResponse(
                    parts=[ToolCallPart("fetch_url", {"url": page_url, "query": "ple_layer_ids"})]
                )
            if step["n"] == 3:
                # Try to finish without calling save_note -> validator should nudge!
                return ModelResponse(parts=[TextPart("Finished without noting.")])
            if step["n"] == 4:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            "save_note",
                            {
                                "title": "Qwen4 PLE config",
                                "summary": "Layer 2 PLE with ngram_size 3.",
                                "findings": ['"ple_layer_ids": [2] and "ngram_size": 3'],
                            },
                        )
                    ]
                )
            if step["n"] == 5:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            "read_source_lines",
                            {"source_url": page_url, "start_line": 120, "num_lines": 10},
                        )
                    ]
                )
            return ModelResponse(parts=[TextPart("Recorded Qwen4 findings.")])

        return FunctionModel(respond)

    set_model_override(nudge_factory)
    spec = PlanTask(
        title="Qwen4 lookup check",
        goal="Find Qwen4 ple_layer_ids and ngram_size",
        instructions="Check recent models and read config",
        capabilities=["web.search", "web.fetch", "note.write", "claim.write"],
        expected_artifact="note",
    )
    deps = ChildToolDeps(
        database_url=director_settings.database_url,
        run_id=rid,
        project_id=pid,
        task_id=tid,
        capabilities=frozenset({"web.search", "web.fetch", "note.write", "claim.write"}),
        task_title=spec.title,
        fetch_transport=httpx.MockTransport(transport_handler),
        fetch_resolver=_fake_resolve,
    )
    out, _ = await run_child_task_agent(spec, deps, "qwen4-35b-a3b", models_cfg)
    assert out == "Recorded Qwen4 findings."
    assert deps.note_nudges == 1
    assert deps.final_status == "done"
    # fetch_url showed matching lines (around 121), not line 1 boilerplate, with record hint.
    assert "ple_layer_ids" in seen_histories[2]
    assert "save_note" in seen_histories[2]
    # list_recent_models returned dated entry.
    assert "2026-12-15" in seen_histories[1]
    # After save_note ran, older fetch_url text was pruned before step 6.
    assert "page text omitted from history after notes were saved" in seen_histories[5]

    # Now test hitting request_limit: tool-less fallback extracts findings + quotes,
    # and if fallback returns partial/fails, task is partial/failed, never done.
    tid2 = uuid.uuid4()
    eng = get_sync_engine(director_settings.database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO task (id, run_id, project_id, title, goal, capabilities, state, "
                "created_at, updated_at) VALUES (:id, :rid, :pid, 'T2', 'G', '[]'::jsonb, "
                "'running', :now, :now)"
            ),
            {"id": tid2, "rid": rid, "pid": pid, "now": utcnow()},
        )

    limit_seen_tools: list[set[str]] = []

    def limit_factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if role_hint.startswith("child_fallback:"):
                assert not info.function_tools  # strictly tool-less!
                assert "ple_layer_ids" in str(messages)
                tname = info.output_tools[0].name
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "summary": "Extracted Qwen4 layer 2 placement after step limit.",
                                "findings": ['"ple_layer_ids": [2] and "ngram_size": 3 in config.'],
                                "claims": [
                                    {
                                        "text": "Qwen4 places PLE at layer 2 with ngram_size 3.",
                                        "source_url": page_url,
                                        "quote": (
                                            '"ple_layer_ids": [2] and "ngram_size": 3 in config.'
                                        ),
                                    }
                                ],
                                "coverage_complete": False,
                                "gaps_reason": "Still need offload mechanism details.",
                            },
                        )
                    ]
                )
            limit_seen_tools.append({t.name for t in info.function_tools})
            if "fetch_url" in {t.name for t in info.function_tools}:
                return ModelResponse(parts=[ToolCallPart("fetch_url", {"url": page_url})])
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "read_source_lines",
                        {"source_url": page_url, "query": "ple_layer_ids"},
                    )
                ]
            )

        return FunctionModel(respond)

    set_model_override(limit_factory)
    deps2 = ChildToolDeps(
        database_url=director_settings.database_url,
        run_id=rid,
        project_id=pid,
        task_id=tid2,
        capabilities=frozenset({"web.search", "web.fetch", "note.write", "claim.write"}),
        task_title="Limit task",
        request_limit=5,
        fetch_transport=httpx.MockTransport(transport_handler),
        fetch_resolver=_fake_resolve,
    )
    fb_summary, _ = await run_child_task_agent(spec, deps2, "qwen4-35b-a3b", models_cfg)
    assert "layer 2" in fb_summary
    assert deps2.final_status == "partial"
    assert "offload" in (deps2.final_reason or "")
    assert any(c["quote_verified"] for c in deps2.proposed_claims)
    # With <= 3 requests left, search_web and fetch_url were removed from tools!
    assert "fetch_url" in limit_seen_tools[0]
    assert "fetch_url" not in limit_seen_tools[-1]
    assert "search_web" not in limit_seen_tools[-1]


async def test_limit_failure_never_done_and_round2_replans_partial(director_settings: Settings):
    models_cfg, _ = load_runtime_config(director_settings)
    pid, rid, tid = _seed_proj_run_task(director_settings.database_url)
    set_runtime_settings(director_settings)

    def fail_fb_factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if role_hint.startswith("child_fallback:"):
                raise RuntimeError("fallback model unavailable")
            return ModelResponse(parts=[ToolCallPart("search_web", {"query": "qwen4"})])

        return FunctionModel(respond)

    set_model_override(fail_fb_factory)
    spec = PlanTask(
        title="No notes limit fail",
        goal="Find Qwen4 details",
        instructions="Search",
        capabilities=["web.search", "note.write"],
        expected_artifact="note",
    )
    deps = ChildToolDeps(
        database_url=director_settings.database_url,
        run_id=rid,
        project_id=pid,
        task_id=tid,
        capabilities=frozenset({"web.search", "note.write"}),
        task_title=spec.title,
        request_limit=2,
    )
    summary, _ = await run_child_task_agent(spec, deps, "qwen4-35b-a3b", models_cfg)
    assert deps.final_status == "failed"
    assert "budget" in summary.lower()

    # Round 2 review MUST plan the gap again when Round 1 has a partial task.
    review_calls = {"n": 0}

    def round2_factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            tname = info.output_tools[0].name
            review_calls["n"] += 1
            if review_calls["n"] == 1:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "needs_more_research": False,
                                "tasks": [],
                                "summary": "Skipping.",
                            },
                        )
                    ]
                )
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tname,
                        {
                            "needs_more_research": True,
                            "tasks": [
                                {
                                    "title": "Finish Qwen4 offload gap",
                                    "goal": "Check Qwen4 host offload",
                                    "instructions": "Inspect Qwen4 README",
                                    "capabilities": ["web.fetch", "note.write"],
                                    "needs_images": False,
                                    "expected_artifact": "note",
                                }
                            ],
                            "summary": "Re-planned partial task gap.",
                        },
                    )
                ]
            )

        return FunctionModel(respond)

    set_model_override(round2_factory)
    r1_outcomes = [
        {
            "task_id": str(tid),
            "title": "Qwen4 lookup check",
            "status": "partial",
            "reason": "Still need offload details.",
            "summary": "Found layer 2 config.",
        }
    ]
    plan2_json = await step_plan_round(
        str(pid),
        str(rid),
        2,
        "What does Qwen4 do?",
        sorted(EXPLORE_PARENT_CAPABILITIES),
        json.dumps(r1_outcomes),
    )
    plan2 = json.loads(plan2_json)
    assert review_calls["n"] == 2
    assert plan2["needs_more"] is True
    assert len(plan2["tasks"]) == 1


async def test_synthesis_targeted_source_task_mo_rewrite_and_reviewer_flags(
    director_settings: Settings,
):
    set_runtime_settings(director_settings)
    pid, rid, _ = _seed_proj_run_task(director_settings.database_url)
    qwen_url = "https://example.org/qwen4-config"
    save_source(
        director_settings.database_url,
        project_id=pid,
        title="Qwen4 config",
        url=qwen_url,
        content_text=(
            "Qwen4-35B-A3B stores a 20B n-gram embedding table at layer 2.\n"
            "Lookups avoid early transformer layer reconstruction.\n"
        ),
        sha256="q1",
    )

    counts = {"targeted": 0, "synth": 0, "mo_grader": 0, "mo_rewrite": 0, "repair": 0}

    def synth_factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if role_hint.startswith("child:"):
                counts["targeted"] += 1
                already = any("ToolReturnPart" in str(m) for m in messages)
                if not already and info.function_tools:
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                "propose_claim",
                                {
                                    "text": (
                                        "Qwen4-35B-A3B stores a 20B n-gram embedding table "
                                        "at layer 2."
                                    ),
                                    "source_url": qwen_url,
                                    "quote": (
                                        "Qwen4-35B-A3B stores a 20B n-gram embedding table "
                                        "at layer 2."
                                    ),
                                },
                            ),
                            ToolCallPart(
                                "save_note",
                                {
                                    "title": "Qwen4 gap check",
                                    "summary": "Qwen4 stores a 20B n-gram table at layer 2.",
                                    "findings": [
                                        "Qwen4-35B-A3B stores a 20B n-gram embedding table "
                                        "at layer 2."
                                    ],
                                },
                            ),
                        ]
                    )
                return ModelResponse(parts=[TextPart("Found Qwen4 claim in stored source.")])

            tname = info.output_tools[0].name
            if role_hint == "synthesize":
                counts["synth"] += 1
                # First call violates 120-word summary_reply -> ModelRetry!
                reply = (
                    " ".join(["word"] * 125)
                    if counts["synth"] == 1
                    else (
                        "Both models store static word-chunk embeddings in a lookup table. "
                        "Lookups let early layers skip reconstructing common phrases. "
                        "DeepSeek and Qwen use the same hashed lookup idea with different "
                        "layer placements. Pick a treatment next."
                    )
                )
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "claims": [
                                    {
                                        "text": (
                                            "Qwen4-35B-A3B stores a 20B n-gram embedding table "
                                            "at layer 2."
                                        ),
                                        "source_url": qwen_url,
                                        "quote": (
                                            "Qwen4-35B-A3B stores a 20B n-gram embedding table "
                                            "at layer 2."
                                        ),
                                    }
                                ],
                                "mental_object": {
                                    "summary": "A lookup table stores n-gram rows.",
                                    "mechanism": "Hash lookup at layer 2.",
                                    "picture": "Table beside layers.",
                                    "maps_to": ["Phrase -> row"],
                                    "breaks_at": ["Collisions"],
                                    "viewer_can_predict": ["Layer 2 gets the row"],
                                },
                                "treatments": [
                                    {
                                        "title": f"Plain idea {i}",
                                        "mental_model": f"Different causal lens {i}",
                                        "spatial_representation": f"Spatial layout {i}",
                                        "what_moves_and_why": "Rows move into layer 2",
                                        "where_it_breaks": "Collisions",
                                        "viewer_can_predict": "Layer 2 gets the row",
                                    }
                                    for i in range(4)
                                ],
                                "summary_reply": reply,
                            },
                        )
                    ]
                )
            if role_hint == "mo_reader":
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "what_is_stored_or_happening": "Static word-chunk rows.",
                                "why_it_helps": "Skips early reconstruction.",
                                "unseen_example_prediction": "A city name pulls a ready vector.",
                                "unclear_or_jargon": [],
                            },
                        )
                    ]
                )
            if role_hint == "mo_grader":
                counts["mo_grader"] += 1
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "passed": counts["mo_grader"] > 1,
                                "gaps": ["Missing concrete word-run example up front"]
                                if counts["mo_grader"] == 1
                                else [],
                                "feedback": "Open with a concrete phrase example."
                                if counts["mo_grader"] == 1
                                else "Good.",
                            },
                        )
                    ]
                )
            if role_hint == "mo_rewrite":
                counts["mo_rewrite"] += 1
                # Leave an ungrounded invented name "VortexTable" to test reviewer flagging!
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "mental_object": {
                                    "summary": (
                                        "Reading 'San Francisco' pulls a row from VortexTable "
                                        "so layer 2 skips reconstructing it."
                                    ),
                                    "mechanism": "Hashed n-gram lookup feeds layer 2.",
                                    "picture": "A stack next to a lookup shelf.",
                                    "maps_to": ["Phrase -> row"],
                                    "breaks_at": ["Hash collisions"],
                                    "viewer_can_predict": ["Layer 2 receives the vector"],
                                }
                            },
                        )
                    ]
                )
            if role_hint == "distinctness_judge":
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {"all_distinct": True, "duplicate_pair": None, "reason": "Distinct."},
                        )
                    ]
                )
            if role_hint == "statement_claim_check":
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "statements": [
                                    {
                                        "section": "mental_object",
                                        "field": "summary",
                                        "statement": (
                                            "Qwen4-35B-A3B stores a 20B n-gram embedding table "
                                            "at layer 2."
                                        ),
                                        "is_factual": True,
                                        "claim_ids": ["C1"],
                                        "supported": True,
                                        "is_explicit_assumption": False,
                                    }
                                ],
                                "claim_assessments": [
                                    {"claim_id": "C1", "role": "direct", "helpfulness_rank": 1}
                                ],
                            },
                        )
                    ]
                )
            if role_hint == "repair_grounding":
                counts["repair"] += 1
                # Repair still leaves "VortexTable" suspicious -> run keeps text and flags reviewer!
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "claims": [
                                    {
                                        "text": (
                                            "Qwen4-35B-A3B stores a 20B n-gram embedding table "
                                            "at layer 2."
                                        ),
                                        "source_url": qwen_url,
                                        "quote": (
                                            "Qwen4-35B-A3B stores a 20B n-gram embedding table "
                                            "at layer 2."
                                        ),
                                    }
                                ],
                                "mental_object": {
                                    "summary": (
                                        "Reading 'San Francisco' pulls a row from VortexTable "
                                        "so layer 2 skips reconstructing it."
                                    ),
                                    "mechanism": "Hashed n-gram lookup feeds layer 2.",
                                    "picture": "A stack next to a lookup shelf.",
                                    "maps_to": ["Phrase -> row"],
                                    "breaks_at": ["Hash collisions"],
                                    "viewer_can_predict": ["Layer 2 receives the vector"],
                                },
                                "treatments": [
                                    {
                                        "title": f"Plain idea {i}",
                                        "mental_model": f"Different causal lens {i}",
                                        "spatial_representation": f"Spatial layout {i}",
                                        "what_moves_and_why": "Rows move into layer 2",
                                        "where_it_breaks": "Collisions",
                                        "viewer_can_predict": "Layer 2 gets the row",
                                    }
                                    for i in range(4)
                                ],
                            },
                        )
                    ]
                )
            return ModelResponse(parts=[TextPart("ok")])

        return FunctionModel(respond)

    set_model_override(synth_factory)
    set_research_test_hooks()
    synth_json = await step_synthesize_and_judge(
        str(pid),
        str(rid),
        "What is in Qwen4's table and why does it help?",
        json.dumps(
            [{"title": "T1", "status": "done", "summary": "Checked", "proposed_claims": []}]
        ),
    )
    assert counts["targeted"] >= 1
    assert counts["synth"] == 2
    assert counts["mo_rewrite"] == 1
    assert counts["repair"] == 1

    payload = json.loads(synth_json)
    assert "VortexTable" in payload["grounding_warnings"]["proper_names"]
    assert "VortexTable" in payload["brief"]["mental_object"]["summary"]

    res = await step_persist_explore_outputs(str(pid), str(rid), None, synth_json, "[]")
    assert res["claims"] == 1
    report = build_project_report(director_settings.database_url, project_id=pid)
    assert "## Reviewer Grounding Flags" in report
    assert "VortexTable" in report
