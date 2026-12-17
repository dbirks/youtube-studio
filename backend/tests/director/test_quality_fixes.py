"""Tests for director quality fixes: prompts, JSON/table quotes, grounding, dedup, tokens, logs."""

from __future__ import annotations

import logging
import uuid

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy import text

from studio.config import Settings
from studio.director import prompts
from studio.director.agents_explore import run_child_task_agent, run_replace_treatment
from studio.director.claims import verify_and_store_claims
from studio.director.config import load_runtime_config, set_model_override
from studio.director.db import get_sync_engine, utcnow
from studio.director.db_work import save_source
from studio.director.explore_steps import step_plan_round
from studio.director.policy import (
    EXPLORE_PARENT_CAPABILITIES,
    find_duplicate_plan_tasks,
    find_meta_work_text,
    find_ungrounded_claim_names,
    find_ungrounded_details,
)
from studio.director.report import build_project_report
from studio.director.schemas import ClaimProposal, MentalObjectSpec, PlanTask, TreatmentSpec
from studio.director.tools import ChildToolDeps


def test_prompts_have_no_topic_specific_hints_and_check_unanswered_questions():
    combined = "\n".join(
        [
            prompts.PLAN_SYSTEM_PROMPT,
            prompts.CHILD_TASK_SYSTEM_PROMPT,
            prompts.SYNTHESIS_SYSTEM_PROMPT,
            prompts.REPLACE_TREATMENT_PROMPT,
        ]
    )
    for forbidden in ("DeepSeek", "Qwen", "Engram", "V2/V3", "Qwen2.5", "hashing", "convolution"):
        assert forbidden.lower() not in combined.lower(), f"topic hint left in prompt: {forbidden}"
    assert "which question of the owner is not answered yet" in prompts.PLAN_SYSTEM_PROMPT.lower()
    assert "both occur in the owner's subject" in prompts.SYNTHESIS_SYSTEM_PROMPT.lower()


def test_json_config_and_table_quotes_verify_as_sourced(director_settings: Settings):
    pid = uuid.uuid4()
    rid = uuid.uuid4()
    eng = get_sync_engine(director_settings.database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project "
                "(id, slug, title, goal, state, status_line, needs_you, created_at, updated_at) "
                "VALUES (:id, :slug, 'T', 'G', 'idle', '', false, :now, :now)"
            ),
            {"id": pid, "slug": f"s-{pid.hex[:8]}", "now": utcnow()},
        )
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, created_at, updated_at) "
                "VALUES (:id, :pid, 'explore', 'running', :now, :now)"
            ),
            {"id": rid, "pid": pid, "now": utcnow()},
        )

    json_url = "https://example.org/config.json"
    save_source(
        director_settings.database_url,
        project_id=pid,
        title="config.json",
        url=json_url,
        content_text='{\n  "ple_layer_ids": [\n    2\n  ],\n  "ngram_size": 3\n}\n',
        sha256="j1",
    )
    table_url = "https://example.org/card"
    save_source(
        director_settings.database_url,
        project_id=pid,
        title="Model Card",
        url=table_url,
        content_text="| N-gram Embedding | 20,000,000 (bigrams/trigrams at layer 2) |\n",
        sha256="t1",
    )

    rows = verify_and_store_claims(
        director_settings.database_url,
        run_id=rid,
        project_id=pid,
        proposals=[
            ClaimProposal(
                text="Config places PLE at layer 2.",
                source_url=json_url,
                quote='"ple_layer_ids": [2]',
            ),
            ClaimProposal(
                text="Card lists 20M n-gram rows at layer 2.",
                source_url=table_url,
                quote="| N-gram Embedding | 20,000,000 (bigrams/trigrams at layer 2) |",
            ),
        ],
    )
    assert [r["status"] for r in rows] == ["sourced", "sourced"]
    assert all(r["quote_verified"] for r in rows)


def test_meta_work_and_ungrounded_detail_checks():
    assert find_meta_work_text(["Starting: read DeepSeek and Qwen table shapes."])
    assert find_meta_work_text(["Cannot predict until the sources are read."])
    assert not find_meta_work_text(["Lookups read 256 dims from host memory before layer 2."])

    claims = [
        ClaimProposal(
            text="DeepSeek-V4.1-Flash places Engram at layers 1 and 14 with 384,006,168 rows.",
            quote="engram_layer_ids: [1, 14]",
        )
    ]
    mo = MentalObjectSpec(
        summary="DeepSeek uses a 40-layer stack with DevSeek tables.",
        mechanism="Rows enter at layers 1 and 14.",
        picture="A 40-layer column.",
        maps_to=["384M rows -> host memory"],
        breaks_at=["Collisions"],
        viewer_can_predict=["Layer 1 and 14 receive lookups"],
    )
    tr = TreatmentSpec(
        title="Side tables",
        mental_model="Side shelf",
        spatial_representation="40-layer vertical stack",
        what_moves_and_why="Rows enter at layer 1",
        where_it_breaks="DevSeek latency",
        viewer_can_predict="384M capacity",
    )
    bad = find_ungrounded_details(mo, [tr], claims)
    assert "40" in bad["numbers"]
    assert "DevSeek" in bad["proper_names"]
    assert "DeepSeek" not in bad["proper_names"]
    assert "384M" not in bad["numbers"]

    bad_claim = [ClaimProposal(text="DevSeek uses Engram.", quote="Engram conditional memory.")]
    assert "DevSeek" in find_ungrounded_claim_names(bad_claim, ["DeepSeek uses Engram."])


async def test_replace_treatment_rejects_meta_talk_and_sees_evidence(director_settings: Settings):
    models_cfg, _ = load_runtime_config(director_settings)
    seen_prompts: list[str] = []

    def factory(model_name: str, role_hint: str) -> FunctionModel:
        calls = {"n": 0}

        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            calls["n"] += 1
            seen_prompts.append(str(messages))
            tname = info.output_tools[0].name
            if calls["n"] == 1:
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tname,
                            {
                                "replace_index": 2,
                                "treatment": {
                                    "title": "Page table",
                                    "mental_model": "Starting: read DeepSeek table shapes.",
                                    "spatial_representation": "Two panels",
                                    "what_moves_and_why": "Rows move",
                                    "where_it_breaks": "Breaks",
                                    "viewer_can_predict": "Until sources are read.",
                                },
                            },
                        )
                    ]
                )
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tname,
                        {
                            "replace_index": 2,
                            "treatment": {
                                "title": "Layer-indexed gate",
                                "mental_model": "DeepSeek gates 256 dims at layer 1.",
                                "spatial_representation": "Layer 1 gate block",
                                "what_moves_and_why": "256-dim vector enters layer 1.",
                                "where_it_breaks": "Fails on collision",
                                "viewer_can_predict": "256 dims enter at layer 1",
                            },
                        },
                    )
                ]
            )

        return FunctionModel(respond)

    set_model_override(factory)
    mo = MentalObjectSpec(
        summary="DeepSeek injects 256 dims at layer 1.",
        mechanism="Hash lookup",
        picture="Vertical stack",
        maps_to=["layer 1 -> gate"],
        breaks_at=["Collisions"],
        viewer_can_predict=["256 dims"],
    )
    claims = [ClaimProposal(text="DeepSeek injects 256 dims at layer 1.")]
    treatments = [
        TreatmentSpec(
            title=f"T{i}",
            mental_model="m",
            spatial_representation="s",
            what_moves_and_why="w",
            where_it_breaks="b",
            viewer_can_predict="p",
        )
        for i in range(4)
    ]
    repl, _ = await run_replace_treatment(
        "Explain DeepSeek",
        treatments,
        2,
        "Overlap",
        models_cfg,
        mental_object=mo,
        claims=claims,
        evidence_context="Source: engram_head_dim=256",
    )
    assert "Starting:" not in repl.treatment.mental_model
    assert "engram_head_dim=256" in seen_prompts[0]
    assert "DeepSeek injects 256 dims at layer 1." in seen_prompts[0]


async def test_duplicate_task_filtering_across_runs(director_settings: Settings):
    pid = uuid.uuid4()
    rid1 = uuid.uuid4()
    rid2 = uuid.uuid4()
    tid1 = uuid.uuid4()
    eng = get_sync_engine(director_settings.database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project "
                "(id, slug, title, goal, state, status_line, needs_you, created_at, updated_at) "
                "VALUES (:id, :slug, 'PLE', 'Compare PLE', 'researching', '', false, :now, :now)"
            ),
            {"id": pid, "slug": f"p-{pid.hex[:8]}", "now": utcnow()},
        )
        conn.execute(
            text(
                "INSERT INTO run (id, project_id, kind, state, created_at, updated_at) "
                "VALUES (:r1, :pid, 'explore', 'done', :now, :now), "
                "(:r2, :pid, 'more', 'running', :now, :now)"
            ),
            {"r1": rid1, "r2": rid2, "pid": pid, "now": utcnow()},
        )
        conn.execute(
            text(
                "INSERT INTO task (id, run_id, project_id, title, goal, capabilities, state, "
                "created_at, updated_at) VALUES "
                "(:tid, :r1, :pid, 'DeepSeek primary sources for n-gram lookup tables', "
                "'Check DeepSeek Engram paper and configs', '[]'::jsonb, 'done', :now, :now)"
            ),
            {"tid": tid1, "r1": rid1, "pid": pid, "now": utcnow()},
        )

    dups = find_duplicate_plan_tasks(
        [
            PlanTask(
                title="DeepSeek primary sources: n-gram lookup tables",
                goal="Check DeepSeek Engram paper and configs",
                instructions="Search",
                capabilities=["web.search"],
                expected_artifact="note",
            ),
            PlanTask(
                title="Gemma PLE layer slice mechanism",
                goal="Verify Gemma per-layer token embeddings",
                instructions="Search",
                capabilities=["web.search"],
                expected_artifact="note",
            ),
        ],
        [
            {
                "title": "DeepSeek primary sources for n-gram lookup tables",
                "goal": "Check DeepSeek Engram paper and configs",
            }
        ],
    )
    assert len(dups) == 1 and dups[0][0] == 0

    def factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            tname = info.output_tools[0].name
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tname,
                        {
                            "tasks": [
                                {
                                    "title": "DeepSeek primary sources: n-gram lookup tables",
                                    "goal": "Check DeepSeek Engram paper and configs",
                                    "instructions": "Search",
                                    "capabilities": ["web.search"],
                                    "needs_images": False,
                                    "expected_artifact": "note",
                                },
                                {
                                    "title": "Gemma PLE layer slice mechanism",
                                    "goal": "Verify Gemma per-layer token embeddings",
                                    "instructions": "Search",
                                    "capabilities": ["web.search"],
                                    "needs_images": False,
                                    "expected_artifact": "note",
                                },
                            ],
                            "rationale": "Plan round",
                        },
                    )
                ]
            )

        return FunctionModel(respond)

    set_model_override(factory)
    out = await step_plan_round(
        str(pid),
        str(rid2),
        1,
        "Also check Gemma PLE",
        sorted(EXPLORE_PARENT_CAPABILITIES),
        "[]",
    )
    import json

    parsed = json.loads(out)
    assert len(parsed["tasks"]) == 1
    assert parsed["tasks"][0]["spec"]["title"] == "Gemma PLE layer slice mechanism"


async def test_child_task_records_real_tokens_and_timeout_logs_to_run(
    director_settings: Settings, caplog
):
    models_cfg, _ = load_runtime_config(director_settings)
    pid = uuid.uuid4()
    rid = uuid.uuid4()
    tid = uuid.uuid4()
    eng = get_sync_engine(director_settings.database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project "
                "(id, slug, title, goal, state, status_line, needs_you, created_at, updated_at) "
                "VALUES (:id, :slug, 'Tok', 'Goal', 'researching', '', false, :now, :now)"
            ),
            {"id": pid, "slug": f"t-{pid.hex[:8]}", "now": utcnow()},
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

    def ok_factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            return ModelResponse(
                parts=[TextPart("Done.")],
                usage=RequestUsage(input_tokens=1234, output_tokens=321),
            )

        return FunctionModel(respond)

    set_model_override(ok_factory)
    spec = PlanTask(
        title="T1",
        goal="G",
        instructions="I",
        capabilities=[],
        expected_artifact="note",
    )
    deps = ChildToolDeps(
        database_url=director_settings.database_url,
        run_id=rid,
        project_id=pid,
        task_id=tid,
        capabilities=frozenset(),
        task_title="T1",
    )
    _, usage = await run_child_task_agent(
        spec,
        deps,
        "qwen4-35b-a3b",
        models_cfg,
        failure_ctx={
            "database_url": director_settings.database_url,
            "run_id": rid,
            "project_id": pid,
        },
    )
    assert usage["input_tokens"] == 1234
    assert usage["output_tokens"] == 321

    def timeout_factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            raise TimeoutError("request timed out after 180s")

        return FunctionModel(respond)

    set_model_override(timeout_factory)
    with caplog.at_level(logging.ERROR):
        with pytest.raises(TimeoutError):
            await run_child_task_agent(
                spec,
                deps,
                "qwen4-35b-a3b",
                models_cfg,
                failure_ctx={
                    "database_url": director_settings.database_url,
                    "run_id": rid,
                    "project_id": pid,
                    "task_id": tid,
                },
            )

    assert any("timed out" in rec.message and "elapsed=" in rec.message for rec in caplog.records)
    with eng.connect() as conn:
        run_err = conn.execute(
            text("SELECT error FROM run WHERE id = :id"), {"id": rid}
        ).scalar_one()
        assert "task:T1" in run_err and "timed out after" in run_err
        mf = conn.execute(
            text("SELECT content FROM artifact WHERE run_id = :id AND kind = 'model_failure'"),
            {"id": rid},
        ).scalar_one()
        assert mf["timed_out"] is True
        assert mf["model"] == "qwen4-35b-a3b"
        assert isinstance(mf["elapsed_s"], float)
    report = build_project_report(director_settings.database_url, project_id=pid)
    assert "## Model Failures & Timeouts" in report
