"""Tests for the explain-first pipeline: claims-only synthesis -> explanation.

Covers: no topic names in the general prompts, the happy path where every
explain call answers, the legacy fallback when explain calls fail, and the
80-word summary_reply limit on the typed spec turn.
"""

from __future__ import annotations

import json
import re
import uuid

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text

from studio.config import Settings
from studio.director import explain as explain_mod
from studio.director import prompts
from studio.director.config import set_model_override
from studio.director.db import get_sync_engine, utcnow
from studio.director.db_work import save_source
from studio.director.explore_steps import set_runtime_settings, step_synthesize_and_judge

SOURCE_URL = "https://example.org/modelx-card"
SOURCE_TEXT = (
    "# ModelX\n"
    "ModelX stores learned vectors for short phrases in an external table "
    "indexed by local token hashes.\n"
)
NOTE = "What is actually stored in the ModelX table? Why store it at all?"


def _seed(director_settings: Settings) -> tuple[uuid.UUID, uuid.UUID]:
    pid, rid = uuid.uuid4(), uuid.uuid4()
    eng = get_sync_engine(director_settings.database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project "
                "(id, slug, title, goal, state, status_line, needs_you, created_at, updated_at) "
                "VALUES (:id, :slug, 'Test', 'Explain the mechanism', 'researching', '', "
                "false, :now, :now)"
            ),
            {"id": pid, "slug": f"ef-{pid.hex[:8]}", "now": utcnow()},
        )
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, created_at, updated_at) "
                "VALUES (:id, :pid, 'explore', 'running', :now, :now)"
            ),
            {"id": rid, "pid": pid, "now": utcnow()},
        )
    save_source(
        director_settings.database_url,
        project_id=pid,
        title="ModelX card",
        url=SOURCE_URL,
        content_text=SOURCE_TEXT,
        sha256="s1",
    )
    return pid, rid


def _claims_only_payload() -> dict:
    return {
        "claims": [
            {
                "text": (
                    "ModelX stores learned vectors for short phrases in an external "
                    "table indexed by local token hashes."
                ),
                "source_url": SOURCE_URL,
                "quote": (
                    "ModelX stores learned vectors for short phrases in an external "
                    "table indexed by local token hashes."
                ),
            }
        ]
    }


def _legacy_payload() -> dict:
    payload = _claims_only_payload()
    payload["mental_object"] = {
        "summary": "LEGACY MARKER summary.",
        "mechanism": "Legacy mechanism.",
        "picture": "Legacy picture.",
        "maps_to": ["Phrase -> row"],
        "breaks_at": ["Collisions"],
        "viewer_can_predict": ["Which layer reads a row"],
    }
    payload["treatments"] = [
        {
            "title": f"Legacy idea {i}",
            "mental_model": "Legacy model",
            "spatial_representation": "Legacy layout",
            "what_moves_and_why": "Rows move",
            "where_it_breaks": "Collisions",
            "viewer_can_predict": "Rows enter",
        }
        for i in range(4)
    ]
    payload["summary_reply"] = (
        "LEGACY REPLY MARKER: ModelX stores learned vectors for short phrases. "
        "The hash index is described in the card."
    )
    return payload


def _system_text(messages: list[ModelMessage]) -> str:
    return "\n".join(
        str(getattr(p, "content", ""))
        for m in messages
        for p in getattr(m, "parts", [])
        if getattr(p, "part_kind", "") == "system-prompt"
    )


def _make_factory(
    state: dict, *, synth_payload: dict | None = None, explain_fails: bool = False
) -> FunctionModel:
    """A factory answering every role by system-prompt text; unscripted -> 'ok'."""
    synth_payload = synth_payload or _claims_only_payload()

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        sys_text = _system_text(messages)
        tname = info.output_tools[0].name if info.output_tools else "final_result"

        if "synthesize verified research" in sys_text:  # synthesis: claims only
            return ModelResponse(parts=[ToolCallPart(tname, synth_payload)])

        explain_roles = {
            "at a table": "draft",
            "choose the explanation": "pick",
            "repair its faults": "rewrite",
            "turn a finished explanation": "spec",
            "divide one short video": "divide",
            "one of the four treatments": "treatment",
        }
        for needle, role in explain_roles.items():
            if needle in sys_text:
                if explain_fails:
                    raise RuntimeError("backend down")
                if role == "draft":
                    return ModelResponse(
                        parts=[TextPart("DRAFT TEXT about the stored phrase vectors.")]
                    )
                if role == "pick":
                    return ModelResponse(parts=[ToolCallPart(tname, {"chosen": 1, "faults": []})])
                if role == "rewrite":
                    return ModelResponse(
                        parts=[TextPart("FINAL EXPLANATION MARKER rewritten text.")]
                    )
                if role == "spec":
                    state["spec_calls"] += 1
                    if state.get("spec_long_first") and state["spec_calls"] == 1:
                        reply = " ".join(["word"] * 90)
                    else:
                        reply = (
                            "SPEC REPLY MARKER: ModelX stores learned vectors for "
                            "short phrases; the index is described in the card."
                        )
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tname,
                                {
                                    "mental_object": {
                                        "summary": "SPEC MARKER summary.",
                                        "mechanism": "Local hashes index the stored rows.",
                                        "picture": "A stack beside a stored list.",
                                        "maps_to": ["Phrase -> row"],
                                        "breaks_at": ["Collisions mix phrases"],
                                        "viewer_can_predict": ["Which layer reads a row"],
                                    },
                                    "summary_reply": reply,
                                },
                            )
                        ]
                    )
                if role == "divide":
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tname,
                                {
                                    "ideas": [
                                        {
                                            "idea": f"After this the viewer understands why {i}.",
                                            "claim_ids": ["C1"],
                                            "question": "Why?",
                                        }
                                        for i in range(4)
                                    ]
                                },
                            )
                        ]
                    )
                state["treatment_calls"] += 1
                # Derive the title from the idea text so retries cannot
                # shift the numbering.
                user_text = "\n".join(
                    str(getattr(pp, "content", ""))
                    for m in messages
                    for pp in getattr(m, "parts", [])
                    if getattr(pp, "part_kind", "") == "user-prompt"
                )
                match = re.search(r"understands why (\d)", user_text)
                n = (int(match.group(1)) + 1) if match else state["treatment_calls"]
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "treatment": {
                                    "title": f"Treatment {n}",
                                    "mental_model": f"Lens {n}.",
                                    "spatial_representation": f"Layout {n}.",
                                    "what_moves_and_why": "The stored row moves in.",
                                    "where_it_breaks": "Collisions mix phrases.",
                                    "viewer_can_predict": "Which layer reads a row.",
                                }
                            },
                        )
                    ]
                )

        if "curious software engineer reading" in sys_text:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tname,
                        {
                            "what_is_stored_or_happening": "Stored phrase vectors.",
                            "why_it_helps": "Skips rebuilding.",
                            "unseen_example_prediction": "A phrase reads a row.",
                            "unclear_or_jargon": [],
                        },
                    )
                ]
            )
        if "grade whether a mental-object" in sys_text:
            return ModelResponse(
                parts=[ToolCallPart(tname, {"passed": True, "gaps": [], "feedback": "Good"})]
            )
        if "independent editorial reviewer" in sys_text:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tname,
                        {"all_distinct": True, "duplicate_pair": None, "reason": "Distinct"},
                    )
                ]
            )
        if "strict fact-grounding auditor" in sys_text:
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
                                        "ModelX stores learned vectors for short phrases."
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
        return ModelResponse(parts=[TextPart("ok")])

    def factory(model_name: str, role_hint: str) -> FunctionModel:
        def child_respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            already = any("ToolReturnPart" in str(m) for m in messages)
            if not already and info.function_tools:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            "save_note",
                            {
                                "title": "Targeted source check",
                                "summary": "Checked the stored sources.",
                                "findings": ["The card describes the stored vectors."],
                            },
                        )
                    ]
                )
            return ModelResponse(parts=[TextPart("Checked stored source.")])

        if role_hint.startswith("child:"):
            return FunctionModel(child_respond)
        return FunctionModel(respond)

    return factory


def test_general_prompts_have_no_topic_names():
    combined = "\n".join(
        [
            prompts.SYNTHESIS_SYSTEM_PROMPT,
            explain_mod.DRAFT_SYSTEM_PROMPT,
            explain_mod.PICK_SYSTEM_PROMPT,
            explain_mod.REWRITE_SYSTEM_PROMPT,
            explain_mod.SPEC_SYSTEM_PROMPT,
            explain_mod.DIVIDE_SYSTEM_PROMPT,
            explain_mod.TREATMENT_SYSTEM_PROMPT,
            explain_mod.EXAMPLE_EXPLANATION,
        ]
    ).lower()
    for forbidden in (
        "deepseek",
        "qwen",
        "engram",
        "n-gram",
        "ngram",
        "lookup table",
        "per-layer",
        "tables",
        "lookup table",
        "hash",
    ):
        assert forbidden not in combined, f"topic hint left in prompt: {forbidden}"


async def test_explain_pipeline_happy_path(director_settings: Settings):
    set_runtime_settings(director_settings)
    pid, rid = _seed(director_settings)
    state = {"spec_calls": 0, "treatment_calls": 0}
    set_model_override(_make_factory(state))
    synth_json = await step_synthesize_and_judge(
        str(pid),
        str(rid),
        NOTE,
        json.dumps(
            [
                {
                    "title": "T1",
                    "status": "done",
                    "summary": "Found the ModelX card.",
                    "proposed_claims": [],
                }
            ]
        ),
    )
    payload = json.loads(synth_json)
    brief = payload["brief"]
    assert "SPEC MARKER summary." == brief["mental_object"]["summary"]
    assert "SPEC REPLY MARKER" in brief["summary_reply"]
    assert len(brief["summary_reply"].split()) <= 80
    assert [t["title"] for t in payload["treatments"]] == [
        "Treatment 1",
        "Treatment 2",
        "Treatment 3",
        "Treatment 4",
    ]
    assert "FINAL EXPLANATION MARKER" in payload["explain"]["explanation"]
    assert payload["explain"]["fallback"] is False
    assert state["spec_calls"] == 1
    steps = {u.get("step") for u in payload["usages"]}
    assert {
        "explain_draft",
        "explain_pick",
        "explain_rewrite",
        "explain_spec",
        "explain_divide",
        "explain_treatment",
    } <= steps


async def test_explain_pipeline_falls_back_to_legacy(director_settings: Settings):
    set_runtime_settings(director_settings)
    pid, rid = _seed(director_settings)
    state: dict = {}
    set_model_override(_make_factory(state, synth_payload=_legacy_payload(), explain_fails=True))
    synth_json = await step_synthesize_and_judge(
        str(pid),
        str(rid),
        NOTE,
        json.dumps(
            [
                {
                    "title": "T1",
                    "status": "done",
                    "summary": "Found the ModelX card.",
                    "proposed_claims": [],
                }
            ]
        ),
    )
    payload = json.loads(synth_json)
    brief = payload["brief"]
    assert brief["mental_object"]["summary"] == "LEGACY MARKER summary."
    assert "LEGACY REPLY MARKER" in brief["summary_reply"]
    assert [t["title"] for t in payload["treatments"]] == [f"Legacy idea {i}" for i in range(4)]
    assert payload["explain"]["fallback"] is True
    assert payload["explain"]["warnings"]


async def test_spec_reply_word_limit_retries_once(director_settings: Settings):
    set_runtime_settings(director_settings)
    pid, rid = _seed(director_settings)
    state = {"spec_calls": 0, "treatment_calls": 0, "spec_long_first": True}
    set_model_override(_make_factory(state))
    synth_json = await step_synthesize_and_judge(
        str(pid),
        str(rid),
        NOTE,
        json.dumps(
            [
                {
                    "title": "T1",
                    "status": "done",
                    "summary": "Found the ModelX card.",
                    "proposed_claims": [],
                }
            ]
        ),
    )
    payload = json.loads(synth_json)
    assert state["spec_calls"] == 2  # the 90-word reply was rejected, then fixed
    assert "SPEC REPLY MARKER" in payload["brief"]["summary_reply"]
    assert len(payload["brief"]["summary_reply"].split()) <= 80
