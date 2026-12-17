"""Tests for claim checks, heading/file version rules, repo lookup, indexing, and ranking."""

from __future__ import annotations

import json
import uuid

import httpx
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text

from studio.config import Settings
from studio.director.claims import check_claim_source_model_match, verify_and_store_claims
from studio.director.config import set_model_override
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
    enforce_claim_ranking_and_background_cap,
    extract_owner_questions,
    find_mixed_indexing_without_clarification,
    rank_candidate_claims,
    strip_owner_note_echo,
    validate_statement_claim_mapping,
)
from studio.director.report import build_project_report
from studio.director.schemas import ClaimProposal
from studio.director.tools import fetch_repo_file_list


def _seed_proj_and_run(db_url: str) -> tuple[uuid.UUID, uuid.UUID]:
    pid, rid = uuid.uuid4(), uuid.uuid4()
    eng = get_sync_engine(db_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project "
                "(id, slug, title, goal, state, status_line, needs_you, created_at, updated_at) "
                "VALUES (:id, :slug, 'Test', 'Explain mechanism', 'researching', '', false, "
                ":now, :now)"
            ),
            {"id": pid, "slug": f"tm-{pid.hex[:8]}", "now": utcnow()},
        )
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, created_at, updated_at) "
                "VALUES (:id, :pid, 'explore', 'running', :now, :now)"
            ),
            {"id": rid, "pid": pid, "now": utcnow()},
        )
    return pid, rid


def test_heading_and_filename_model_version_mismatch_not_sourced(director_settings: Settings):
    pid, rid = _seed_proj_and_run(director_settings.database_url)
    readme_url = "https://github.com/QwenLM/Qwen4"
    save_source(
        director_settings.database_url,
        project_id=pid,
        title="Qwen4 README",
        url=readme_url,
        content_text=(
            "# Qwen4\n\n### Qwen3.8-Flash-Next\n"
            "the embedding table can be offloaded to host memory and overlapped with "
            "model computation.\n"
        ),
        sha256="r1",
    )
    demo_url = "https://raw.githubusercontent.com/deepseek-ai/Engram/main/engram_demo_v1.py"
    save_source(
        director_settings.database_url,
        project_id=pid,
        title="engram_demo_v1.py",
        url=demo_url,
        content_text="compressed_id = hash_fn(tokens)\n",
        sha256="d1",
    )

    ok_bad, reason = check_claim_source_model_match(
        "Qwen4 can offload its embedding table to host memory.",
        "### Qwen3.8-Flash-Next",
        readme_url,
    )
    assert not ok_bad and "Qwen3.8-Flash-Next" in (reason or "")

    ok_good, _ = check_claim_source_model_match(
        "Described for Qwen3.8-Flash-Next in Qwen's README, the table can be offloaded.",
        "### Qwen3.8-Flash-Next",
        readme_url,
    )
    assert ok_good

    rows = verify_and_store_claims(
        director_settings.database_url,
        run_id=rid,
        project_id=pid,
        proposals=[
            ClaimProposal(
                text="Qwen4 can offload its embedding table to host memory.",
                source_url=readme_url,
                quote=(
                    "the embedding table can be offloaded to host memory and overlapped with "
                    "model computation."
                ),
            ),
            ClaimProposal(
                text=(
                    "Described for Qwen3.8-Flash-Next, the embedding table can be offloaded "
                    "to host memory."
                ),
                source_url=readme_url,
                quote=(
                    "the embedding table can be offloaded to host memory and overlapped with "
                    "model computation."
                ),
            ),
            ClaimProposal(
                text="DeepSeek-V4.1 hashes tokens via hash_fn.",
                source_url=demo_url,
                quote="compressed_id = hash_fn(tokens)",
            ),
            ClaimProposal(
                text=(
                    "In the public demonstration script engram_demo_v1, compressed_id uses hash_fn."
                ),
                source_url=demo_url,
                quote="compressed_id = hash_fn(tokens)",
            ),
        ],
    )
    assert [r["status"] for r in rows] == ["assumed", "sourced", "assumed", "sourced"]


def test_mixed_indexing_check_and_claim_ranking_cap():
    claims = [
        ClaimProposal(
            text="Weight file stores shard at layers.1.",
            quote='"model.layers.1.ple.weight": "shard.safetensors"',
        ),
        ClaimProposal(
            text="Config places PLE at layer 2.",
            quote='"ple_layer_ids": [2]',
        ),
    ]
    warns = find_mixed_indexing_without_clarification(
        claims,
        ["DeepSeek uses layer 1 while Qwen uses layer 2."],
    )
    assert len(warns) == 1
    ok_warns = find_mixed_indexing_without_clarification(
        claims,
        ["Weight keys use 0-indexed layers.1 (the 2nd layer), matching 1-indexed layer 2."],
    )
    assert ok_warns == []

    note = "How does speculative decoding get the same answer faster? And when is it slower?"
    qs = extract_owner_questions(note)
    candidates = [
        {
            "text": "Tokenizers split text into subword IDs.",
            "quote": "subword",
            "quote_verified": True,
        },
        {
            "text": "Transformers stack residual blocks.",
            "quote": "residual",
            "quote_verified": True,
        },
        {"text": "Model weights are stored in BF16.", "quote": "BF16", "quote_verified": True},
        {
            "text": (
                "Speculative decoding uses a small draft model whose tokens are verified in one "
                "target pass, giving the same distribution via rejection sampling."
            ),
            "quote": "rejection sampling",
            "quote_verified": True,
        },
        {
            "text": (
                "When acceptance rate is low or batch size is large, verification overhead makes "
                "speculative decoding slower than standard decode."
            ),
            "quote": "slower",
            "quote_verified": True,
        },
        {
            "text": (
                "Verifying K draft tokens in parallel uses idle compute on memory-bound decode, "
                "making it faster."
            ),
            "quote": "faster",
            "quote_verified": True,
        },
    ]
    ranked_cands = rank_candidate_claims(candidates, qs, note, limit=6)
    assert "speculative decoding" in ranked_cands[0]["text"].lower()
    # Background-only candidates capped at <= 1/3 (<= 2 out of 6, and here <= 1 if 3 direct)
    bg_texts = {
        "Tokenizers split text into subword IDs.",
        "Transformers stack residual blocks.",
        "Model weights are stored in BF16.",
    }
    kept_bg = [c for c in ranked_cands if c["text"] in bg_texts]
    assert len(kept_bg) <= len(ranked_cands) // 3

    # Enforce final ranking & background <= 1/3 cap and ID remapping.
    claim_props = [ClaimProposal(text=c["text"], quote=c["quote"]) for c in candidates]
    assessments = [
        {"claim_id": "C1", "role": "background", "helpfulness_rank": 5},
        {"claim_id": "C2", "role": "background", "helpfulness_rank": 6},
        {"claim_id": "C3", "role": "background", "helpfulness_rank": 4},
        {"claim_id": "C4", "role": "direct", "helpfulness_rank": 1},
        {"claim_id": "C5", "role": "direct", "helpfulness_rank": 2},
        {"claim_id": "C6", "role": "direct", "helpfulness_rank": 3},
    ]
    final_claims, id_map, stats = enforce_claim_ranking_and_background_cap(
        claim_props, assessments, qs, note
    )
    assert stats["background_count"] * 3 <= len(final_claims)
    assert id_map["C4"] == "C1"


def test_statement_claim_validation_rejects_missing_ids():
    val = validate_statement_claim_mapping(
        [
            {
                "section": "message",
                "field": "summary_reply",
                "statement": "Qwen keeps its table inside one dedicated prediction block.",
                "is_factual": True,
                "claim_ids": ["C99"],
                "supported": True,
                "is_explicit_assumption": False,
            },
            {
                "section": "message",
                "field": "summary_reply",
                "statement": "Next I will build four scenes.",
                "is_factual": False,
                "claim_ids": [],
                "supported": True,
                "is_explicit_assumption": False,
            },
        ],
        valid_claim_ids={"C1", "C2"},
        verified_claim_ids={"C1"},
    )
    assert "C99" in val["invalid_ids"]
    assert len(val["unbacked"]) == 1
    assert "prediction block" in val["unbacked"][0]["statement"]


async def test_repo_file_list_mechanism_resolution_statement_removal_and_parallel_checks(
    director_settings: Settings,
):
    set_runtime_settings(director_settings)
    pid, rid = _seed_proj_and_run(director_settings.database_url)
    card_url = "https://huggingface.co/acme/ModelX"
    cfg_url = "https://huggingface.co/acme/ModelX/raw/main/config.json"
    mod_url = "https://huggingface.co/acme/ModelX/raw/main/modeling_x.py"

    save_source(
        director_settings.database_url,
        project_id=pid,
        title="ModelX Card",
        url=card_url,
        content_text="# ModelX\nUses an extra lookup table.\n",
        sha256="c0",
    )

    def transport(req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if "huggingface.co/api/models/acme/ModelX/tree/main" in u:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json=[
                    {"type": "file", "path": "model-00001.safetensors"},
                    {"type": "file", "path": "config.json"},
                    {"type": "file", "path": "modeling_x.py"},
                ],
            )
        if u == cfg_url:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                text='{"ngram_size": 3, "heads_per_ngram": 8}',
            )
        if u == mod_url:
            return httpx.Response(
                200,
                headers={"content-type": "text/plain"},
                text=(
                    "def forward(x):\n"
                    "    # ModelX hashes bigram and trigram keys across 16 heads, sigmoid gate\n"
                    "    return x + gated_lookup\n"
                ),
            )
        return httpx.Response(404, text="not found")

    async def _resolve_public(host: str) -> list[str]:
        return ["93.184.216.34"]

    set_research_test_hooks(
        fetch_transport=httpx.MockTransport(transport),
        fetch_resolver=_resolve_public,
    )

    # Verify list helper skips .safetensors and prioritizes config.json & modeling_x.py.
    repo_label, files = await fetch_repo_file_list(
        card_url, resolver=_resolve_public, transport=httpx.MockTransport(transport)
    )
    assert repo_label == card_url
    assert [f["path"] for f in files] == ["config.json", "modeling_x.py"]

    # Verify Round 2 prompt asks which MECHANISM step between input and output cannot be described
    # and attaches the discovered repo file list.
    seen_round2_prompts: list[str] = []
    seen_mech_prompts: list[str] = []
    state = {"synth_calls": 0, "stmt_calls": 0, "mo_calls": 0, "dj_calls": 0}

    def factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if role_hint == "round_review":
                seen_round2_prompts.append(str(messages))
                tname = info.output_tools[0].name
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "needs_more_research": False,
                                "tasks": [],
                                "summary": "Checked.",
                            },
                        )
                    ]
                )

            if role_hint.startswith("child:Inspect config and modeling files"):
                seen_mech_prompts.append(str(messages))
                already = sum(1 for m in messages if "ToolReturnPart" in str(m))
                if already == 0:
                    return ModelResponse(parts=[ToolCallPart("fetch_url", {"url": cfg_url})])
                if already == 1:
                    return ModelResponse(parts=[ToolCallPart("fetch_url", {"url": mod_url})])
                if already == 2:
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                "propose_claim",
                                {
                                    "text": (
                                        "ModelX hashes bigram and trigram keys across 16 heads, "
                                        "sigmoid gate."
                                    ),
                                    "source_url": mod_url,
                                    "quote": (
                                        "ModelX hashes bigram and trigram keys across 16 heads, "
                                        "sigmoid gate"
                                    ),
                                },
                            ),
                            ToolCallPart(
                                "save_note",
                                {
                                    "title": "ModelX mechanism",
                                    "summary": (
                                        "Bigram/trigram keys across 16 heads gated with sigmoid."
                                    ),
                                    "findings": ['"ngram_size": 3, "heads_per_ngram": 8'],
                                },
                            ),
                        ]
                    )
                return ModelResponse(parts=[TextPart("Opened config and modeling files.")])

            if role_hint.startswith("child:"):
                already = any("ToolReturnPart" in str(m) for m in messages)
                if not already and info.function_tools:
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                "save_note",
                                {
                                    "title": "ModelX card",
                                    "summary": "ModelX uses an extra lookup table.",
                                    "findings": ["Uses an extra lookup table."],
                                },
                            )
                        ]
                    )
                return ModelResponse(parts=[TextPart("Checked stored source.")])

            tname = info.output_tools[0].name
            if role_hint == "synthesize":
                state["synth_calls"] += 1
                if state["synth_calls"] == 1:
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tname,
                                {
                                    "claims": [
                                        {
                                            "text": "ModelX uses an extra lookup table.",
                                            "source_url": card_url,
                                            "quote": "Uses an extra lookup table.",
                                        }
                                    ],
                                    "mental_object": {
                                        "summary": "Exact keying is not established.",
                                        "mechanism": "Not established.",
                                        "picture": "Table beside layers.",
                                        "maps_to": ["Token -> row"],
                                        "breaks_at": ["Not established"],
                                        "viewer_can_predict": ["Table exists"],
                                    },
                                    "treatments": [
                                        {
                                            "title": f"Idea {i}",
                                            "mental_model": "ModelX lookup",
                                            "spatial_representation": f"Layout {i}",
                                            "what_moves_and_why": "Rows move",
                                            "where_it_breaks": "Unknown",
                                            "viewer_can_predict": "Rows enter",
                                        }
                                        for i in range(4)
                                    ],
                                    "summary_reply": (
                                        "ModelX has a table, though keying is not established."
                                    ),
                                },
                            )
                        ]
                    )
                # Second synth after mechanism resolution still includes one unbacked false sentence
                # in summary_reply so we verify 1 repair + deterministic removal!
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "claims": [
                                    {
                                        "text": (
                                            "ModelX hashes bigram and trigram keys across 16 "
                                            "heads, sigmoid gate."
                                        ),
                                        "source_url": mod_url,
                                        "quote": (
                                            "ModelX hashes bigram and trigram keys across 16 "
                                            "heads, sigmoid gate"
                                        ),
                                    }
                                ],
                                "mental_object": {
                                    "summary": (
                                        "For 'red fox', ModelX hashes bigram and trigram keys "
                                        "across 16 heads."
                                    ),
                                    "mechanism": (
                                        "16 heads read rows and combine them via a sigmoid gate."
                                    ),
                                    "picture": "A layer stack with 16 hash drawers.",
                                    "maps_to": ["Bigram/trigram -> 16 rows"],
                                    "breaks_at": ["Hash collisions reuse rows"],
                                    "viewer_can_predict": [
                                        "Each token reads 16 rows gated by sigmoid"
                                    ],
                                },
                                "treatments": [
                                    {
                                        "title": f"Angle {i}",
                                        "mental_model": "ModelX hashes 16 heads",
                                        "spatial_representation": f"Diagram {i}",
                                        "what_moves_and_why": "16 rows combine with sigmoid gate",
                                        "where_it_breaks": "Collisions",
                                        "viewer_can_predict": "16 rows per token",
                                    }
                                    for i in range(4)
                                ],
                                "summary_reply": (
                                    "ModelX hashes bigram and trigram keys across 16 heads, "
                                    "sigmoid gate. ModelX keeps its table inside one dedicated "
                                    "prediction block."
                                ),
                            },
                        )
                    ]
                )

            if role_hint == "mo_reader":
                state["mo_calls"] += 1
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "what_is_stored_or_happening": (
                                    "16 heads hash bigrams and trigrams."
                                ),
                                "why_it_helps": "Gated lookup injects stored patterns.",
                                "unseen_example_prediction": "A phrase hits 16 rows.",
                                "unclear_or_jargon": [],
                            },
                        )
                    ]
                )

            if role_hint == "mo_grader":
                return ModelResponse(
                    parts=[ToolCallPart(tname, {"passed": True, "gaps": [], "feedback": "Good"})]
                )

            if role_hint == "distinctness_judge":
                state["dj_calls"] += 1
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {"all_distinct": True, "duplicate_pair": None, "reason": "Distinct"},
                        )
                    ]
                )

            if role_hint == "statement_claim_check":
                state["stmt_calls"] += 1
                stmts = [
                    {
                        "section": "message",
                        "field": "summary_reply",
                        "statement": (
                            "ModelX hashes bigram and trigram keys across 16 heads, sigmoid gate."
                        ),
                        "is_factual": True,
                        "claim_ids": ["C1"],
                        "supported": True,
                        "is_explicit_assumption": False,
                    },
                    {
                        "section": "message",
                        "field": "summary_reply",
                        "statement": (
                            "ModelX keeps its table inside one dedicated prediction block."
                        ),
                        "is_factual": True,
                        "claim_ids": [],
                        "supported": False,
                        "is_explicit_assumption": False,
                        "reason": "No claim mentions a dedicated prediction block.",
                    },
                ]
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "statements": stmts,
                                "claim_assessments": [
                                    {"claim_id": "C1", "role": "direct", "helpfulness_rank": 1}
                                ],
                            },
                        )
                    ]
                )

            if role_hint == "claim_support":
                # The repair below adds a sentence that its quote does not show.
                said_more = "Every other model copied it" in str(messages)
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "missing": ["that others copied it"] if said_more else [],
                                "proven": (
                                    "ModelX hashes bigram and trigram keys across 16 heads, "
                                    "sigmoid gate."
                                ),
                            },
                        )
                    ]
                )

            if role_hint == "claim_evidence":
                return ModelResponse(parts=[ToolCallPart(tname, {"found": False})])

            if role_hint == "repair_grounding":
                # Simulate repair leaving false sentence -> code removal must strip it!
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "claims": [
                                    {
                                        "text": (
                                            "ModelX hashes bigram and trigram keys across 16 "
                                            "heads, sigmoid gate. Every other model copied it."
                                        ),
                                        "source_url": mod_url,
                                        "quote": (
                                            "ModelX hashes bigram and trigram keys across 16 "
                                            "heads, sigmoid gate"
                                        ),
                                    }
                                ],
                                "mental_object": {
                                    "summary": (
                                        "For 'red fox', ModelX hashes bigram and trigram keys "
                                        "across 16 heads."
                                    ),
                                    "mechanism": (
                                        "16 heads read rows and combine them via a sigmoid gate."
                                    ),
                                    "picture": "A layer stack with 16 hash drawers.",
                                    "maps_to": ["Bigram/trigram -> 16 rows"],
                                    "breaks_at": ["Hash collisions reuse rows"],
                                    "viewer_can_predict": [
                                        "Each token reads 16 rows gated by sigmoid"
                                    ],
                                },
                                "treatments": [
                                    {
                                        "title": f"Angle {i}",
                                        "mental_model": "ModelX hashes 16 heads",
                                        "spatial_representation": f"Diagram {i}",
                                        "what_moves_and_why": "16 rows combine with sigmoid gate",
                                        "where_it_breaks": "Collisions",
                                        "viewer_can_predict": "16 rows per token",
                                    }
                                    for i in range(4)
                                ],
                                "summary_reply": (
                                    "ModelX hashes bigram and trigram keys across 16 heads, "
                                    "sigmoid gate. ModelX keeps its table inside one dedicated "
                                    "prediction block."
                                ),
                            },
                        )
                    ]
                )

            return ModelResponse(parts=[TextPart("ok")])

        return FunctionModel(respond)

    set_model_override(factory)
    await step_plan_round(
        str(pid),
        str(rid),
        2,
        "What is looked up in ModelX and how are rows combined?",
        sorted(EXPLORE_PARENT_CAPABILITIES),
        json.dumps([{"title": "T1", "status": "done", "summary": "Found ModelX card."}]),
    )
    assert seen_round2_prompts
    assert (
        "which mechanism step between input and output can we not yet describe"
        in seen_round2_prompts[0].lower()
    )
    assert "modeling_x.py" in seen_round2_prompts[0]

    synth_json = await step_synthesize_and_judge(
        str(pid),
        str(rid),
        "What is looked up in ModelX and how are rows combined?",
        json.dumps(
            [
                {
                    "title": "T1",
                    "status": "done",
                    "summary": "Found ModelX card.",
                    "proposed_claims": [],
                }
            ]
        ),
    )
    assert seen_mech_prompts
    assert "config.json" in seen_mech_prompts[0] and "modeling_x.py" in seen_mech_prompts[0]
    assert state["synth_calls"] == 2
    assert state["stmt_calls"] >= 2
    # Wait: time.sleep in sync respond blocks event loop unless async, so check both loops ran.
    payload = json.loads(synth_json)
    assert "prediction block" not in payload["brief"]["summary_reply"]
    assert "16 heads" in payload["brief"]["summary_reply"]
    assert payload["statement_claim_map"]["removed_statements"]
    # A claim rewritten by the repair is checked again: what its quote does not show is gone.
    assert [c["text"] for c in payload["brief"]["claims"]] == [
        "ModelX hashes bigram and trigram keys across 16 heads, sigmoid gate."
    ]
    assert payload["claim_support"]["log"][-1]["outcome"] == "reduced"

    await step_persist_explore_outputs(str(pid), str(rid), None, synth_json, "[]")
    report = build_project_report(director_settings.database_url, project_id=pid)
    assert "## Statement-to-Claim Table" in report
    assert "| Step | Model | Requests | Input Tokens | Output Tokens | Elapsed (s) |" in report
    assert "C1:" in report


def test_strip_owner_note_echo_removes_verbatim_note_sentences():
    note = (
        "What does it do? I'd like a short video that makes it click for me. "
        "Don't just read me a spec sheet."
    )
    reply = (
        "Don't just read me a spec sheet. I'd like a short video that makes it click for me. "
        "ModelX hashes keys across 16 heads."
    )
    cleaned = strip_owner_note_echo(reply, note)
    assert "spec sheet" not in cleaned
    assert "I'd like" not in cleaned
    assert "ModelX hashes keys across 16 heads." in cleaned


def test_check_claim_source_model_match_ignores_utf8_and_dtype_tags():
    ok, reason = check_claim_source_model_match(
        "ModelX hashes keys across heads.",
        "# a partial UTF-8 byte token in fp8",
        "https://huggingface.co/org/ModelX/raw/main/engram.py",
    )
    assert ok is True
    assert reason is None
