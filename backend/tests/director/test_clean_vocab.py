"""Transcript cleanup knows the project's words (the 'in Graham' case).

Real failure: the owner said 'Engram reads its memory'; qwen3-asr wrote
'in Graham reads its memory'; the cleanup model rewrote it to 'Qwen reads
its memory' — a wrong name shown to the owner as their own quote and used
to aim a revision. Cleanup now gets the glossary in force and the reviewed
video's script (or the project's title and claims) as context, and exact
``heard_as`` mishearings are replaced deterministically before the model
call.
"""

from __future__ import annotations

import json
import uuid

from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text
from tests.director.scripted_models import _prompt_text

from studio.config import Settings
from studio.director.agents import apply_heard_as_replacements, run_clean_transcript
from studio.director.config import load_runtime_config, set_model_override
from studio.director.db import get_sync_engine, utcnow
from studio.director.explore_steps import set_runtime_settings
from studio.director.triage_steps import _load_clean_vocabulary, step_clean_and_interpret
from studio.voice.glossary import load_default_glossary

RAW_NOTE = "When it says in Graham reads its memory at one or two layers"
SCRIPT_TEXT = (
    "Engram reads its memory at one or two layers. "
    "An n-gram table is a different thing: it indexes by local token hashes."
)


def _echo_clean_factory(seen: list[str]):
    """Scripted clean_transcript model: records its prompt and echoes the
    transcript (like the shared scripted model), so tests see exactly what
    the cleanup model was given and what flowed through it."""

    def factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            prompt = _prompt_text(messages)
            seen.append(prompt)
            tool_name = info.output_tools[0].name if info.output_tools else "final_result"
            transcript = prompt.split("Raw voice transcript:\n", 1)[-1].strip()
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name,
                        {
                            "cleaned_text": transcript or "No speech text.",
                            "interpretation": "Scripted: the owner is asking about memory.",
                        },
                    )
                ]
            )

        return FunctionModel(respond)

    return factory


def test_heard_as_replacements_are_deterministic():
    glossary = load_default_glossary()
    # The real case: ASR's 'in Graham' is the term Engram.
    assert (
        apply_heard_as_replacements(RAW_NOTE, glossary)
        == "When it says Engram reads its memory at one or two layers"
    )
    # 'n-gram' is a different term: never silently replaced with Engram.
    assert apply_heard_as_replacements("an n-gram table", glossary) == "an n-gram table"
    # Case-insensitive whole-phrase matches, including the lowercase form.
    assert (
        apply_heard_as_replacements("Ingram weights, n Graham cache, engram reads", glossary)
        == "Engram weights, Engram cache, Engram reads"
    )
    # Other reviewed spellings still apply; unknown text is untouched.
    assert apply_heard_as_replacements("Deep Seek and Q Wen", glossary) == "DeepSeek and Qwen"
    assert apply_heard_as_replacements("nothing here", None) == "nothing here"


async def test_clean_prompt_carries_vocabulary_and_pre_fixed_text(director_settings: Settings):
    set_runtime_settings(director_settings)
    models_cfg, _ = load_runtime_config(director_settings)
    seen: list[str] = []
    set_model_override(_echo_clean_factory(seen))
    await run_clean_transcript(
        RAW_NOTE,
        models_cfg,
        glossary=load_default_glossary(),
        project_context="Script of the video being reviewed:\n" + SCRIPT_TEXT,
    )
    assert len(seen) == 1
    prompt = seen[0]
    # The deterministic replacement happened BEFORE the model call.
    assert "Engram reads its memory" in prompt
    assert "in Graham" not in prompt
    # The glossary terms in force, with their heard_as lists, are in the prompt.
    engram_line = "- Engram (also heard as: n-gram, Ingram, in graham, n graham, engram, E N gram)"
    assert engram_line in prompt
    # The reviewed script rides along as context.
    assert "An n-gram table is a different thing" in prompt


def _seed_project(conn, pid: str, title: str, now) -> None:
    conn.execute(
        text(
            "INSERT INTO project (id, slug, title, goal, state, status_line, needs_you, "
            "created_at, updated_at) VALUES (:id, :slug, :title, 'G', 'producing', "
            "'', false, :now, :now)"
        ),
        {"id": pid, "slug": f"vocab-{pid[:8]}", "title": title, "now": now},
    )


async def test_review_note_cleanup_uses_the_reviewed_script(director_settings: Settings):
    set_runtime_settings(director_settings)
    seen: list[str] = []
    set_model_override(_echo_clean_factory(seen))
    eng = get_sync_engine(director_settings.database_url)
    now = utcnow()
    pid, cap_id, mid = (str(uuid.uuid4()) for _ in range(3))
    cand_id, rev_id = str(uuid.uuid4()), str(uuid.uuid4())
    with eng.begin() as conn:
        _seed_project(conn, pid, "Engram memory", now)
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position) "
                "VALUES (:id, :pid, 'Engram memory', 'I', 0)"
            ),
            {"id": cand_id, "pid": pid},
        )
        conn.execute(
            text(
                "INSERT INTO revision (id, candidate_id, project_id, number, state, title, "
                "script_text) VALUES (:id, :cand, :pid, 1, 'ready', 'Engram memory', :script)"
            ),
            {"id": rev_id, "cand": cand_id, "pid": pid, "script": SCRIPT_TEXT},
        )
        conn.execute(
            text(
                "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
                "last_activity_at, finalized_at, saved_through_ms) "
                "VALUES (:id, :clid, 'review', 'finalized', 'audio/webm', :now, :now, :now, 20000)"
            ),
            {"id": cap_id, "clid": str(uuid.uuid4()), "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO message (id, role, text, capture_id, created_at) "
                "VALUES (:id, 'owner', '', :cid, :now)"
            ),
            {"id": mid, "cid": cap_id, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO capture_event (id, capture_id, client_seq, at_ms, type, payload) "
                "VALUES (:id, :cid, 0, 12000, 'playhead', CAST(:payload AS jsonb))"
            ),
            {
                "id": str(uuid.uuid4()),
                "cid": cap_id,
                "payload": json.dumps({"revision_id": rev_id, "at_ms": 12000}),
            },
        )

    out = json.loads(await step_clean_and_interpret(cap_id, mid, RAW_NOTE))
    prompt = seen[0]
    # The reviewed video's script is the context for this review note.
    assert 'Script of the video being reviewed ("Engram memory"):' in prompt
    assert "An n-gram table is a different thing" in prompt
    # The deterministic fix flowed through to the stored cleaned transcript.
    assert out["cleaned_text"] == "When it says Engram reads its memory at one or two layers"
    with eng.connect() as conn:
        stored = conn.execute(
            text("SELECT text FROM transcript WHERE capture_id = :cid AND variant = 'cleaned'"),
            {"cid": cap_id},
        ).scalar()
    assert stored == out["cleaned_text"]


async def test_guidance_glossary_merges_over_the_default(director_settings: Settings):
    """The owner-accepted pronunciation glossary is part of the vocabulary in force."""
    set_runtime_settings(director_settings)
    eng = get_sync_engine(director_settings.database_url)
    now = utcnow()
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO guidance_version (id, version, teaching_guide, visual_guide, "
                "pronunciation_glossary, accepted_at, created_at) "
                "VALUES (:id, 1, '', '', CAST(:g AS jsonb), :now, :now)"
            ),
            {
                "id": str(uuid.uuid4()),
                "g": json.dumps({"vLLM": "vee L L M"}),
                "now": now,
            },
        )
    cap_id = uuid.uuid4()
    glossary, context = _load_clean_vocabulary(director_settings.database_url, cap_id)
    assert glossary.entry_for_written("vLLM") is not None
    assert glossary.entry_for_written("vLLM").spoken == "vee L L M"
    # Default terms survive the merge; nothing else becomes context.
    assert glossary.entry_for_written("Engram") is not None
    assert context == ""


async def test_note_without_revision_still_cleans_with_project_context(
    director_settings: Settings,
):
    set_runtime_settings(director_settings)
    seen: list[str] = []
    set_model_override(_echo_clean_factory(seen))
    eng = get_sync_engine(director_settings.database_url)
    now = utcnow()
    pid, cap_id, mid = (str(uuid.uuid4()) for _ in range(3))
    claim_text = "Engram reads its memory at one or two layers per model."
    with eng.begin() as conn:
        _seed_project(conn, pid, "Engram memory", now)
        conn.execute(
            text(
                "INSERT INTO claim (id, project_id, text, status, created_at) "
                "VALUES (:id, :pid, :text, 'assumed', :now)"
            ),
            {"id": str(uuid.uuid4()), "pid": pid, "text": claim_text, "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
                "last_activity_at, finalized_at, saved_through_ms) "
                "VALUES (:id, :clid, 'note', 'finalized', 'audio/webm', :now, :now, :now, 9000)"
            ),
            {"id": cap_id, "clid": str(uuid.uuid4()), "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO message (id, role, text, capture_id, created_at) "
                "VALUES (:id, 'owner', '', :cid, :now)"
            ),
            {"id": mid, "cid": cap_id, "now": now},
        )
        # A non-playhead event with no revision_id: still no video context.
        conn.execute(
            text(
                "INSERT INTO capture_event (id, capture_id, client_seq, at_ms, type, payload) "
                "VALUES (:id, :cid, 0, 1000, 'card', CAST(:payload AS jsonb))"
            ),
            {"id": str(uuid.uuid4()), "cid": cap_id, "payload": json.dumps({"card_id": "x"})},
        )

    out = json.loads(await step_clean_and_interpret(cap_id, mid, RAW_NOTE))
    prompt = seen[0]
    assert "Raw voice transcript:" in prompt
    assert "Engram reads its memory" in prompt  # deterministic fix
    assert "in Graham" not in prompt
    # No revision: the project title and recent claims stand in for the script.
    assert "Projects in the studio (most recent first):" in prompt
    assert "- Engram memory" in prompt
    assert claim_text in prompt
    assert out["cleaned_text"] == "When it says Engram reads its memory at one or two layers"


async def test_note_with_no_projects_still_cleans(director_settings: Settings):
    set_runtime_settings(director_settings)
    seen: list[str] = []
    set_model_override(_echo_clean_factory(seen))
    eng = get_sync_engine(director_settings.database_url)
    now = utcnow()
    cap_id, mid = (str(uuid.uuid4()) for _ in range(2))
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO capture (id, client_id, kind, state, mime_type, started_at, "
                "last_activity_at, finalized_at, saved_through_ms) "
                "VALUES (:id, :clid, 'note', 'finalized', 'audio/webm', :now, :now, :now, 9000)"
            ),
            {"id": cap_id, "clid": str(uuid.uuid4()), "now": now},
        )
        conn.execute(
            text(
                "INSERT INTO message (id, role, text, capture_id, created_at) "
                "VALUES (:id, 'owner', '', :cid, :now)"
            ),
            {"id": mid, "cid": cap_id, "now": now},
        )

    out = json.loads(await step_clean_and_interpret(cap_id, mid, RAW_NOTE))
    prompt = seen[0]
    # Glossary still rides along; no project context exists to add.
    engram_line = "- Engram (also heard as: n-gram, Ingram, in graham, n graham, engram, E N gram)"
    assert engram_line in prompt
    assert "Projects in the studio" not in prompt
    assert out["cleaned_text"] == "When it says Engram reads its memory at one or two layers"
    with eng.connect() as conn:
        state = conn.execute(
            text("SELECT transcription_state FROM message WHERE id = :id"), {"id": mid}
        ).scalar()
    assert state == "done"
