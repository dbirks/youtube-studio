"""Triage listens: questions only when needed, owner addressed as 'you', style wishes kept."""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from tests.director.scripted_models import (
    ScriptedResearchProvider,
    _fake_resolve,
    _make_fake_fetch_transport,
    make_scripted_model_factory,
)
from tests.director.test_workflows_scripted import _wait_until  # noqa: F401  (helper reuse)

from studio.app import create_app
from studio.config import Settings
from studio.director.agents import run_triage
from studio.director.config import load_runtime_config, set_model_override
from studio.director.db import get_sync_engine
from studio.director.explore_steps import set_research_test_hooks
from studio.director.intake import DirectorWorker
from studio.director.policy import (
    depersonalize_owner,
    extract_style_wishes,
    find_owner_name_refs,
)
from studio.director.schemas import TriagePlan
from studio.director.triage_steps import _collect_style_wishes, gate_questions

STYLE_NOTE = (
    "Explain KV cache paging. "
    "I'd like a short video that makes it click for me. "
    "Don't just read me a spec sheet. "
    "Also start a project on MoE routers."
)


def test_extract_style_wishes_keeps_verbatim_sentences():
    wishes = extract_style_wishes(STYLE_NOTE)
    assert wishes == [
        "I'd like a short video that makes it click for me.",
        "Don't just read me a spec sheet.",
    ]
    # Verbatim: every wish is an exact substring of the note.
    for w in wishes:
        assert w in STYLE_NOTE
    # Non-wish sentences are not turned into wishes.
    assert "Explain KV cache paging." not in wishes


def test_owner_name_detection_and_scrub():
    assert find_owner_name_refs("David wants a video") == ["David"]
    assert find_owner_name_refs("nothing here") == []
    assert "David" not in depersonalize_owner("the names David is referring to")
    assert depersonalize_owner("David's project") == "your project"


async def test_triage_repairs_owner_name_out_of_reply(director_settings: Settings):
    models_cfg, _ = load_runtime_config(director_settings)
    set_model_override(make_scripted_model_factory("owner_name_once"))
    plan, _ = await run_triage(
        ["Please explain PLE weights"],
        "Cleaned note:\nPlease explain PLE weights\n",
        models_cfg,
    )
    assert find_owner_name_refs(plan.reply_text) == []
    assert "Starting research on PLE weights." == plan.reply_text


async def test_gate_questions_drops_what_the_note_answers(director_settings: Settings):
    models_cfg, _ = load_runtime_config(director_settings)
    set_model_override(make_scripted_model_factory("triage_listens"))
    plan = TriagePlan.model_validate(
        {
            "items": [
                {
                    "kind": "new_project",
                    "quote": "What is actually in the table?",
                    "title": "T",
                    "goal": "G",
                    "unclear": True,
                    "assumption": "Keep the assumption.",
                    "question": {
                        "prompt": "Which scope should the first draft cover?",
                        "choices": [],
                        "assumption_so_far": "Cover everything.",
                    },
                },
                {
                    "kind": "new_project",
                    "quote": "Something else",
                    "title": "T2",
                    "goal": "G2",
                    "unclear": True,
                    "assumption": "A2",
                    "question": {
                        "prompt": "[NEEDS-QUESTION] Which part first?",
                        "choices": [],
                        "assumption_so_far": "None yet.",
                    },
                },
            ],
            "reply_text": "R",
        }
    )
    out = await gate_questions(plan, "What is actually in the table?", models_cfg)
    dropped, kept = out.items
    assert dropped.question is None
    assert dropped.unclear is False
    assert dropped.assumption == "Keep the assumption."
    assert kept.question is not None
    assert kept.unclear is True


def test_collect_style_wishes_requires_verbatim_in_note():
    plan = TriagePlan.model_validate(
        {
            "items": [
                {"kind": "remark", "quote": "Nice", "short": "Nice"},
            ],
            "reply_text": "R",
            "style_wishes": [
                "Make it click for me.",  # not in the note: dropped
                "Don't just read me a spec sheet.",  # in the note: kept
            ],
        }
    )
    wishes = _collect_style_wishes(plan, [STYLE_NOTE])
    # The model's non-verbatim wish is dropped; the code backstop keeps the
    # note's own sentences verbatim (model wishes first, then new ones).
    assert wishes == [
        "Don't just read me a spec sheet.",
        "I'd like a short video that makes it click for me.",
    ]


async def test_workflow_keeps_wishes_and_asks_nothing(
    director_settings: Settings, dbos_schema: str
):
    """End-to-end text note: answered questions ask nothing, wishes stored verbatim."""
    set_model_override(make_scripted_model_factory("triage_listens"))
    set_research_test_hooks(
        search_providers=[ScriptedResearchProvider()],
        fetch_transport=_make_fake_fetch_transport(),
        fetch_resolver=_fake_resolve,
    )
    app = create_app(director_settings)
    worker = DirectorWorker(
        director_settings, executor_id="listens-fast", dbos_schema=dbos_schema, poll_interval_s=0.05
    )
    await worker.start()
    transport = ASGITransport(app=app)
    eng = get_sync_engine(director_settings.database_url)
    note = (
        "What is actually in the table? "
        "I'd like a short video that makes it click for me. "
        "Don't just read me a spec sheet."
    )
    try:
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            resp = await client.post("/api/messages", json={"text": note})
            assert resp.status_code == 201, resp.text
            await _wait_until(
                lambda: (
                    _count(eng, "SELECT count(*) FROM message WHERE role = 'director'") >= 1
                    and _count(eng, "SELECT count(*) FROM artifact WHERE kind = 'triage'") >= 1
                ),
                timeout_s=30.0,
            )
            with eng.connect() as conn:
                reply = conn.execute(
                    text("SELECT text FROM message WHERE role = 'director'")
                ).scalar_one()
                open_questions = conn.execute(
                    text("SELECT count(*) FROM card WHERE kind = 'question'")
                ).scalar_one()
                wishes_rows = (
                    conn.execute(text("SELECT content FROM artifact WHERE kind = 'style_wishes'"))
                    .scalars()
                    .all()
                )
                triage_art = conn.execute(
                    text("SELECT content FROM artifact WHERE kind = 'triage'")
                ).scalar_one()
            assert "David" not in reply
            assert "you" in reply.lower()
            assert open_questions == 0
            assert len(wishes_rows) == 1
            assert wishes_rows[0]["wishes"] == [
                "I'd like a short video that makes it click for me.",
                "Don't just read me a spec sheet.",
            ]
            assert triage_art["style_wishes"] == wishes_rows[0]["wishes"]
            # unclear=True without an explicit question never creates a card.
            assert triage_art["items"][0]["question"] is None
            assert triage_art["items"][0]["unclear"] is True
    finally:
        await worker.stop(destroy_dbos=True)
        await app.state.engine.dispose()


def _count(eng, sql: str, **params) -> int:
    with eng.connect() as conn:
        return int(conn.execute(text(sql), params).scalar_one())


def test_a_researcher_with_the_same_first_name_keeps_the_name():
    from studio.director.policy import depersonalize_owner

    assert depersonalize_owner("David Silver's lecture") == "David Silver's lecture"
    assert depersonalize_owner("I asked David about David's note") == "I asked you about your note"
