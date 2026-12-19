"""The owner's accepted guidance reaches every new video (guidance-used).

The sync reader ``load_guidance`` has the same meaning as the async service
``current_guidance_for`` (the latest accepted version plus the "Only for this
project" additions, built by the shared merge rules); the start steps read it
once and store it in their output, so a restart keeps the text the running
video was made with; the teaching text reaches the draft and rewrite prompts
and the revision script call, the visual text reaches the plan, plan rewrite,
scene code and revision scene calls, and the glossary is merged over the
default at every narration. The truth check, the pick and the fact check never
see it, and empty guidance leaves every prompt exactly as it is.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text

from studio.director.config import RuntimeModels, set_model_override
from studio.director.db import get_sync_engine, utcnow
from studio.production.creative.common_steps import run_glossary
from studio.production.creative.db import create_revision_from_base
from studio.production.creative.prompts import owner_guidance_block
from studio.production.creative.scene_agents import (
    run_plan_initial,
    run_plan_rewrite,
    run_revision_scene,
    run_scene_code_from_plan,
)
from studio.production.creative.scripting import load_guidance
from studio.production.creative.scripting.prompts import build_word_remark_prompt
from studio.production.creative.scripting.writer import write_script
from studio.production.creative.workflows_produce import step_script_write, step_start_produce
from studio.production.creative.workflows_revise import step_start_revise
from studio.voice.glossary import glossary_with_overrides, load_default_glossary

from .helpers import seed_base
from .scripted_setup import _prompt_text
from .test_script_quality import BASE_RESPONDERS, LEDGER, Harness, models

BLOCK_HEAD = "What the owner wants in every video"


def _insert_version(
    database_url: str,
    version: int,
    *,
    teaching: str = "",
    visual: str = "",
    glossary: dict[str, str] | None = None,
) -> str:
    row_id = uuid.uuid4()
    now = utcnow()
    with get_sync_engine(database_url).begin() as conn:
        conn.execute(
            text(
                "INSERT INTO guidance_version (id, version, teaching_guide, visual_guide, "
                "pronunciation_glossary, accepted_at, created_at) VALUES "
                "(:id, :ver, :teaching, :visual, CAST(:glossary AS jsonb), :now, :now)"
            ),
            {
                "id": row_id,
                "ver": version,
                "teaching": teaching,
                "visual": visual,
                "glossary": json.dumps(glossary or {}),
                "now": now,
            },
        )
    return str(row_id)


def _insert_project_only(
    database_url: str,
    project_id: uuid.UUID,
    kind: str,
    content: dict[str, Any],
    *,
    resolved_at=None,
) -> str:
    row_id = uuid.uuid4()
    now = utcnow()
    with get_sync_engine(database_url).begin() as conn:
        conn.execute(
            text(
                "INSERT INTO guidance_proposal (id, project_id, kind, title, reason, "
                "diff_text, proposed_content, evidence, state, created_at, resolved_at) "
                "VALUES (:id, :pid, :kind, 'A project rule', '', '', "
                "CAST(:content AS jsonb), '[]'::jsonb, 'project_only', :now, :resolved)"
            ),
            {
                "id": row_id,
                "pid": project_id,
                "kind": kind,
                "content": json.dumps(content),
                "now": now,
                "resolved": resolved_at or now,
            },
        )
    return str(row_id)


def _revision_guidance_id(database_url: str, revision_id: str) -> str | None:
    eng = get_sync_engine(database_url)
    with eng.connect() as conn:
        row = conn.execute(
            text("SELECT guidance_version_id FROM revision WHERE id = :id"),
            {"id": uuid.UUID(revision_id)},
        ).first()
    return str(row[0]) if row is not None and row[0] is not None else None


# ------------------------------------------------------------------ reader


async def test_load_guidance_matches_the_async_service(database_url, db_session):
    """Same meaning as current_guidance_for, including project-only texts."""
    from studio.core.services.guidance import current_guidance_for

    ids = seed_base(database_url)
    project_id = uuid.UUID(ids["project_id"])
    # A second project, minimal: guidance only needs its id for the reads.
    other_id = uuid.uuid4()
    now = utcnow()
    with get_sync_engine(database_url).begin() as conn:
        conn.execute(
            text(
                "INSERT INTO project (id, slug, title, goal, state, status_line, "
                "created_at, updated_at) VALUES (:id, :slug, 'Other', 'G', 'producing', "
                "'', :now, :now)"
            ),
            {"id": other_id, "slug": f"other-{other_id.hex[:8]}", "now": now},
        )

    # Nothing accepted yet: empty texts and no version.
    empty = load_guidance(database_url, project_id)
    assert empty["version"] is None
    assert empty["version_id"] is None
    assert empty["teaching"] == ""
    assert empty["visual"] == ""
    assert empty["glossary"] == {}
    version_id = _insert_version(
        database_url,
        2,
        teaching="Speak slowly.",
        visual="Label the diagrams.",
        glossary={"vLLM": "vee L L M"},
    )
    _insert_project_only(
        database_url, project_id, "teaching_guide", {"text": "Leave a pause between points."}
    )
    _insert_project_only(
        database_url, other_id, "visual_guide", {"text": "Only the other project sees this."}
    )

    loaded = load_guidance(database_url, project_id)
    assert loaded["version"] == 2
    assert loaded["version_id"] == version_id
    assert "Leave a pause between points." in loaded["teaching"]
    assert "Speak slowly." in loaded["teaching"]
    assert "Only the other project" not in loaded["visual"]
    assert loaded["glossary"] == {"vLLM": "vee L L M"}

    service = await current_guidance_for(db_session, project_id=project_id)
    assert service["version"] == loaded["version"]
    assert service["version_id"] == loaded["version_id"]
    assert service["teaching_guide"] == loaded["teaching"]
    assert service["visual_guide"] == loaded["visual"]
    assert service["pronunciation_glossary"] == loaded["glossary"]

    # The other project sees its own addition and never the first one's.
    other_loaded = load_guidance(database_url, other_id)
    assert "Only the other project sees this." in other_loaded["visual"]
    assert "Leave a pause between points." not in other_loaded["teaching"]
    assert other_loaded["version"] == 2
    assert other_loaded["version_id"] == version_id


def test_project_only_additions_never_change_the_version_number(database_url):
    ids = seed_base(database_url)
    project_id = uuid.UUID(ids["project_id"])
    version_id = _insert_version(database_url, 5, teaching="Base rule.")
    _insert_project_only(database_url, project_id, "teaching_guide", {"text": "One more rule."})
    loaded = load_guidance(database_url, project_id)
    assert loaded["version"] == 5
    assert loaded["version_id"] == version_id
    assert loaded["teaching"] == "Base rule.\nOne more rule."


# --------------------------------------------------------------- prompts


def _scene_capture_factory(calls: list[tuple[str, str]]):
    """A FunctionModel factory that records every user prompt by role hint."""

    def factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            prompt = _prompt_text(messages)
            calls.append((role_hint, prompt))
            tools = info.output_tools
            if tools:
                payload = (
                    {"plan": "REVISED PLAN", "scene_ts": "// REVISED\n"}
                    if role_hint == "creative_revision_scene"
                    else {"scene_ts": "// SCENE\n"}
                )
                return ModelResponse(parts=[ToolCallPart(tools[0].name, payload)])
            return ModelResponse(parts=[TextPart("## PLAN\nSEEN: one object\nHAPPENS: it moves")])

        return FunctionModel(respond)

    return factory


def test_accepted_text_is_in_the_draft_and_rewrite_prompts(monkeypatch):
    monkeypatch.setattr("random.shuffle", lambda items: None)
    harness = Harness(BASE_RESPONDERS)
    harness.install()
    try:
        payload = asyncio.run(
            write_script(
                title="Lookup tables explainer",
                goal="Explain lookup tables.",
                mental_object={},
                treatment={"angle": "the model works out again who New York City is"},
                ledger=LEDGER,
                models_cfg=models(),
                guidance="Name the mechanism before the example.",
            )
        )
    finally:
        harness.uninstall()
    assert payload["screen"]["lines"]
    block = owner_guidance_block("Name the mechanism before the example.")
    drafts = [prompt for role, prompt in harness.calls if role.startswith("scripting_draft")]
    rewrites = [prompt for role, prompt in harness.calls if role.endswith("rewrite")]
    checks = [prompt for role, prompt in harness.calls if role.endswith("check")]
    picks = [prompt for role, prompt in harness.calls if role.endswith("pick")]
    assert drafts and rewrites
    for prompt in drafts + rewrites:
        assert block in prompt
    # The fact check and the picker never see the guidance.
    for prompt in checks + picks:
        assert BLOCK_HEAD not in prompt


def test_accepted_text_is_in_the_plan_prompts(database_url, tmp_path):
    guidance = {"teaching": "", "visual": "One object travels the whole story."}
    cfg = models()
    for runner, label in (
        (
            lambda g: asyncio.run(
                run_plan_initial(
                    speech="0 ms speech.", angle="an angle", models_cfg=cfg, guidance=g
                )
            ),
            "plan",
        ),
        (
            lambda g: asyncio.run(
                run_plan_rewrite(
                    speech="0 ms speech.",
                    angle="an angle",
                    initial_plan="## PLAN",
                    critic="the thread is lost",
                    models_cfg=cfg,
                    guidance=g,
                )
            ),
            "rewrite",
        ),
        (
            lambda g: asyncio.run(
                run_scene_code_from_plan(
                    speech="0 ms speech.",
                    angle="an angle",
                    plan="## PLAN",
                    models_cfg=cfg,
                    guidance=g,
                )
            ),
            "code",
        ),
        (
            lambda g: asyncio.run(
                run_revision_scene(
                    previous_code="// CODE",
                    requests_json="[]",
                    context_prompt="context",
                    models_cfg=cfg,
                    guidance=g,
                )
            ),
            "revision",
        ),
    ):
        calls: list[tuple[str, str]] = []
        set_model_override(_scene_capture_factory(calls))
        try:
            runner("One object travels the whole story.")
        finally:
            set_model_override(None)
        assert calls, label
        for _role, prompt in calls:
            assert owner_guidance_block(guidance["visual"]) in prompt, label


def test_empty_guidance_changes_no_prompt():
    assert owner_guidance_block("") == ""
    assert owner_guidance_block("   ") == ""
    assert build_word_remark_prompt(draft="a draft", remark="a remark") == (
        build_word_remark_prompt(draft="a draft", remark="a remark", guidance="")
    )
    cfg = models()
    # Each pair: one call passes an empty guidance, the other passes none at
    # all (the default). Every captured prompt must be identical.
    pairs = [
        (
            lambda g: run_plan_initial(speech="s", angle="a", models_cfg=cfg, guidance=g),
            lambda: run_plan_initial(speech="s", angle="a", models_cfg=cfg),
        ),
        (
            lambda g: run_plan_rewrite(
                speech="s", angle="a", initial_plan="p", critic="c", models_cfg=cfg, guidance=g
            ),
            lambda: run_plan_rewrite(
                speech="s", angle="a", initial_plan="p", critic="c", models_cfg=cfg
            ),
        ),
        (
            lambda g: run_scene_code_from_plan(
                speech="s", angle="a", plan="p", models_cfg=cfg, guidance=g
            ),
            lambda: run_scene_code_from_plan(speech="s", angle="a", plan="p", models_cfg=cfg),
        ),
        (
            lambda g: run_revision_scene(
                previous_code="c",
                requests_json="[]",
                context_prompt="x",
                models_cfg=cfg,
                guidance=g,
            ),
            lambda: run_revision_scene(
                previous_code="c", requests_json="[]", context_prompt="x", models_cfg=cfg
            ),
        ),
    ]
    for with_empty, without in pairs:
        empty_calls: list[tuple[str, str]] = []
        none_calls: list[tuple[str, str]] = []
        set_model_override(_scene_capture_factory(empty_calls))
        try:
            asyncio.run(with_empty(""))
        finally:
            set_model_override(None)
        set_model_override(_scene_capture_factory(none_calls))
        try:
            asyncio.run(without())
        finally:
            set_model_override(None)
        assert empty_calls == none_calls
        assert all(BLOCK_HEAD not in prompt for _role, prompt in empty_calls)


def test_empty_guidance_changes_no_script_prompt(monkeypatch):
    """write_script with empty guidance produces the same prompts as none."""
    monkeypatch.setattr("random.shuffle", lambda items: None)

    def run(guidance):
        harness = Harness(BASE_RESPONDERS)
        harness.install()
        try:
            asyncio.run(
                write_script(
                    title="Lookup tables explainer",
                    goal="Explain lookup tables.",
                    mental_object={},
                    treatment={"angle": "the model works out again who New York City is"},
                    ledger=LEDGER,
                    models_cfg=models(),
                    **({} if guidance is None else {"guidance": guidance}),
                )
            )
        finally:
            harness.uninstall()
        return harness.calls

    assert sorted(run("")) == sorted(run(None))
    assert all(BLOCK_HEAD not in prompt for _role, prompt in run(""))


# ---------------------------------------------------------------- glossary


def test_run_glossary_merges_the_owner_entries_over_the_default():
    start = {"guidance": {"glossary": {"PLE": "Pee ell ee", "Zorium": "Zaw-ree-um"}}}
    glossary = run_glossary(start)
    # The owner's entry wins over the shipped one for the same term.
    assert glossary.entry_for_written("PLE").spoken == "Pee ell ee"
    # A new term joins the shipped ones.
    assert glossary.entry_for_written("Zorium").spoken == "Zaw-ree-um"
    # A term the owner did not touch keeps its shipped entry.
    assert (
        glossary.entry_for_written("Engram").spoken == "EN gram"
    )  # measured 2026-12-19 (docs/research/2026-12-19-engram-vs-ngram-speech.md)
    # No snapshot or no entries: the shipped glossary stays as it is.
    plain = run_glossary({})
    assert plain.entry_for_written("PLE").spoken == "P L E"


async def test_glossary_entry_changes_what_is_sent_to_speech(tmp_path):
    from tests.production.builders import make_script_dict
    from tests.production.fake_inference import FakeInference

    from studio.production.media.narration import narrate
    from studio.production.media.script import parse_script

    written = "The Zorium table holds learned rows."
    script = parse_script(
        make_script_dict(
            segments=[{"id": "s1", "written": written, "scene_id": "a"}],
            scenes=[{"id": "a", "title": "Table", "showing": "one table", "simplifies": "rest"}],
        )
    )
    default = load_default_glossary()
    merged = glossary_with_overrides(default, {"Zorium": "Zaw-ree-um"})
    spoken = merged.expand(written).spoken_text

    fake = FakeInference()
    fake.set_verdict(spoken, 0, spoken)
    result = await narrate(script, fake, glossary=merged, out_dir=tmp_path / "merged")
    assert result.status == "pass"
    sent = [call["text"] for call in fake.speech_calls]
    assert any("Zaw-ree-um" in text for text in sent), sent

    # Without the owner's entry the shipped glossary says nothing about the
    # term, so the written words go to speech unchanged.
    plain = FakeInference()
    plain.set_verdict(written, 0, written)
    result2 = await narrate(script, plain, glossary=default, out_dir=tmp_path / "plain")
    assert result2.status == "pass"
    sent_plain = [call["text"] for call in plain.speech_calls]
    assert all("Zaw-ree-um" not in text for text in sent_plain), sent_plain


# ------------------------------------------------- start steps and restarts


async def test_restart_after_accepting_keeps_the_running_videos_text(
    database_url, creative_settings, tmp_path
):
    """The start step stores the guidance it read; later steps read the store.

    Accepting a new version mid-run must not change the text of the video
    already running (DBOS replays the recorded start output on restart).
    """
    ids = seed_base(database_url)
    v1 = _insert_version(database_url, 1, teaching="Say the first rule.")
    start_json = await step_start_produce(
        ids["project_id"], ids["candidate_id"], ids["revision_id"], None
    )
    payload = json.loads(start_json)
    assert payload["guidance"]["teaching"] == "Say the first rule."
    assert payload["guidance"]["version"] == 1
    # The revision records the version the video was made with.
    assert _revision_guidance_id(database_url, ids["revision_id"]) == v1

    # The owner accepts a new version while the video is running.
    _insert_version(database_url, 2, teaching="Say the second rule.")

    harness = Harness(BASE_RESPONDERS)
    harness.install()
    try:
        await step_script_write(ids["revision_id"], start_json, None)
    finally:
        harness.uninstall()
    drafts = [prompt for role, prompt in harness.calls if role.startswith("scripting_draft")]
    assert drafts
    for prompt in drafts:
        assert "Say the first rule." in prompt
        assert "Say the second rule." not in prompt
    # The revision still carries the version the run started with.
    assert _revision_guidance_id(database_url, ids["revision_id"]) == v1


async def test_revision_of_an_old_video_carries_todays_version_id(
    database_url, creative_settings, tmp_path
):
    """A revision of an old video uses the guidance of today, not the base's id."""
    ids = seed_base(database_url)
    v1 = _insert_version(database_url, 1, teaching="The old rule.")
    v2 = _insert_version(database_url, 2, teaching="The new rule.")
    base_id = uuid.UUID(ids["revision_id"])
    with get_sync_engine(database_url).begin() as conn:
        conn.execute(
            text(
                "UPDATE revision SET state = 'ready', guidance_version_id = CAST(:gv AS uuid) "
                "WHERE id = :id"
            ),
            {"gv": v1, "id": base_id},
        )

    new_id = create_revision_from_base(database_url, base_revision_id=base_id, run_id=None)
    # The new revision does not inherit the base's guidance version.
    assert _revision_guidance_id(database_url, str(new_id)) is None

    start_json = await step_start_revise(
        ids["project_id"], ids["revision_id"], str(new_id), None, None
    )
    payload = json.loads(start_json)
    assert payload["guidance"]["teaching"] == "The new rule."
    assert payload["guidance"]["version"] == 2
    assert _revision_guidance_id(database_url, str(new_id)) == v2


# ------------------------------------------------------------------- live


LIVE_RULE = "Never say the word 'basically'. End with a question."

LIVE_LEDGER = {
    "c1": {
        "id": "c1",
        "status": "sourced",
        "text": "A work queue holds tasks until a worker takes one.",
    },
    "c2": {
        "id": "c2",
        "status": "sourced",
        "text": "One worker takes one task at a time from the front of the queue.",
    },
    "c3": {
        "id": "c3",
        "status": "sourced",
        "text": "Workers can finish in a different order than the tasks arrived.",
    },
}


def _live_models() -> RuntimeModels:
    data = json.loads((Path.home() / ".pi" / "agent" / "models.json").read_text(encoding="utf-8"))
    base_url = data["providers"]["collective"]["baseUrl"].rstrip("/")
    name = "qwen4-35b-a3b"
    return RuntimeModels(
        director_model=name,
        image_model=name,
        task_model=name,
        asr_model=name,
        asr_word_model=name,
        base_url=base_url,
        api_key=os.environ["LLMC_API_KEY"],
    )


def _live_spoken(payload: dict) -> str:
    return " ".join(line["text"] for line in payload["screen"]["lines"])


@pytest.mark.live
def test_live_guidance_rule_before_and_after(tmp_path):
    """One script, one rule: the text before and after the guidance.

    The rule goes into the draft and rewrite prompts only; the fact check and
    the pick never see it. Prints both spoken texts and stores them under
    backend/out/ (never the key or the service URL).
    """
    if not os.environ.get("LLMC_API_KEY"):
        pytest.skip("LLMC_API_KEY not set")
    cfg = _live_models()
    shared = {
        "title": "A queue explainer",
        "goal": "Explain what a work queue does.",
        "mental_object": {},
        "treatment": {"angle": "the front of the queue"},
        "ledger": LIVE_LEDGER,
        "models_cfg": cfg,
    }
    before = asyncio.run(write_script(**shared))
    after = asyncio.run(write_script(guidance=LIVE_RULE, **shared))
    before_text = _live_spoken(before)
    after_text = _live_spoken(after)
    out = Path(__file__).resolve().parents[2] / "out" / "production_creative" / "guidance"
    out.mkdir(parents=True, exist_ok=True)
    (out / "before.txt").write_text(before_text + "\n", encoding="utf-8")
    (out / "after.txt").write_text(after_text + "\n", encoding="utf-8")
    print(f"BEFORE (no guidance):\n{before_text}")
    print(f"AFTER (rule: {LIVE_RULE!r}):\n{after_text}")
