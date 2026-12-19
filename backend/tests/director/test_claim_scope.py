"""Claim scope: a number is never attached to the wrong model.

The claim support check is asked explicitly whether the statement's subject,
unit and scope match what the cited source covers (the fact-check2 report of
2026-12-19 found live claims marked "sourced" that attached Qwen3.8-Flash-
Next's numbers to "Qwen" in general, called 51B parameters "rows", and gave
one paper's ablation to another model's config). A mismatch makes the claim
disputed, never sourced, with the reason, and the repair fixes it. These
tests use scripted model replies for the live examples, check a correctly
scoped claim passes, and that old unscoped claims still load.
"""

from __future__ import annotations

import uuid

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text

from studio.config import Settings
from studio.director.claim_support import (
    apply_support_corrections,
    run_claim_support_check,
)
from studio.director.claims import verify_and_store_claims
from studio.director.config import set_model_override
from studio.director.db import get_sync_engine, utcnow
from studio.director.db_work import save_source
from studio.director.explore_steps import set_runtime_settings
from studio.director.schemas import ClaimProposal

SOURCE_URL = "https://example.org/lookup-table-notes"
SOURCE_TITLE = "Lookup table notes"
SOURCE_TEXT = (
    "# Lookup table notes\n"
    "Qwen3.8-Flash-Next is a sparse mixture-of-experts model with 125B "
    "parameters, 6B activated per token, and additional 51B parameters of "
    "n-gram embedding tables held off the accelerator.\n"
    "A single N-gram embedding layer is sufficient; it is placed at Layer 2, "
    "allowing host-memory prefetching.\n"
)
QUOTE = (
    "Qwen3.8-Flash-Next is a sparse mixture-of-experts model with 125B "
    "parameters, 6B activated per token, and additional 51B parameters of "
    "n-gram embedding tables held off the accelerator."
)
SUBJECT = "Qwen3.8-Flash-Next (arXiv:2608.30320v1)"


def _sources() -> list[dict]:
    return [{"url": SOURCE_URL, "title": SOURCE_TITLE, "content_text": SOURCE_TEXT}]


def _fact(
    statement: str,
    *,
    subject: str = "",
    unit: str = "",
    status: str = "sourced",
) -> dict:
    fact = {
        "id": "C1",
        "text": statement,
        "status": status,
        "quote": QUOTE,
        "locator": "line 2",
        "source_url": SOURCE_URL,
    }
    if subject:
        fact["subject"] = subject
    if unit:
        fact["unit"] = unit
    return fact


def _factory(scenario: dict):
    """A model factory answering each support role from the scenario dict."""

    def make(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            tname = info.output_tools[0].name if info.output_tools else "final_result"
            user = "\n".join(
                str(getattr(p, "content", ""))
                for m in messages
                for p in getattr(m, "parts", [])
                if getattr(p, "part_kind", "") == "user-prompt"
            )
            scenario.setdefault("captured", []).append((role_hint, user))
            if role_hint == "claim_support":
                payload = scenario["support"]
            elif role_hint == "claim_evidence":
                payload = scenario.get("evidence", {"found": False})
            else:
                return ModelResponse(parts=[TextPart("ok")])
            return ModelResponse(parts=[ToolCallPart(tname, payload)])

        return FunctionModel(respond)

    return make


#: The live errors from the fact-check2 report (2026-12-19), each as a claim
#: the app once marked "sourced": a scripted support reply reports the scope
#: mismatch and the claim must become disputed with the reason.
LIVE_MISMATCHES = [
    (
        "Qwen activates only about six billion parameters per token, yet it "
        "holds another fifty-one billion parameters in massive lookup tables "
        "beside the backbone.",
        SUBJECT,
        "parameters",
        "the statement attaches the 6B activated and 51B figures to Qwen in "
        "general; the cited source covers Qwen3.8-Flash-Next only",
    ),
    (
        "The lookup table holds fifty-one billion rows of n-gram embeddings.",
        SUBJECT,
        "parameters",
        "the 51B figure is a parameter count; the statement says rows",
    ),
    (
        "Qwen's released model uses the N-gram PLE paper's per-channel hidden-state gate.",
        SUBJECT,
        "",
        "the per-channel hidden-state gate is the N-gram PLE paper's proposed "
        "method (arXiv:2612.13575); the cited Qwen3.8-Flash-Next report does "
        "not specify it",
    ),
    (
        "DeepSeek-V4.1-Flash-1214's config follows the Engram paper's layer 2 "
        "and layer 6 ablation.",
        "DeepSeek-V4.1-Flash-1214 (config 1589eba)",
        "zero-based layer index",
        "the layer 2 and 6 ablation is the Engram paper's experimental "
        "result; DeepSeek-V4.1-Flash-1214's config uses its own layer ids",
    ),
    (
        "The lookup needs one address and one read.",
        "Engram (arXiv:2601.07372v2)",
        "row lookups",
        "the design reads several hashed rows per lookup through multi-head "
        "hashing; one address and one read is not the described mechanism",
    ),
]


async def test_live_examples_with_scope_mismatch_are_disputed(director_settings: Settings):
    set_runtime_settings(director_settings)
    for statement, subject, unit, reason in LIVE_MISMATCHES:
        scenario = {
            "support": {"missing": [], "proven": "", "scope_mismatch": reason},
        }
        set_model_override(_factory(scenario))
        corrected, logs, _usages, _secs = await run_claim_support_check(
            facts=[_fact(statement, subject=subject, unit=unit)], sources=_sources()
        )
        claim = corrected[0]
        assert claim["status"] == "disputed", statement
        assert claim["support_reason"] == reason
        # The text and the quote stay: the repair sees what the source says.
        assert claim["text"] == statement
        assert claim["quote"] == QUOTE
        log = logs[0]
        assert log["outcome"] == "disputed"
        assert log["after_status"] == "disputed"
        assert log["reason"] == reason
        # The support call was asked about the recorded subject and unit.
        support_user = scenario["captured"][0][1]
        assert f"Recorded subject: {subject}" in support_user
        assert f"Recorded unit: {unit or '(none recorded)'}" in support_user


async def test_correctly_scoped_claim_passes(director_settings: Settings):
    set_runtime_settings(director_settings)
    scenario = {
        "support": {
            "missing": [],
            "proven": "Qwen3.8-Flash-Next activates 6B parameters per token.",
            "scope_mismatch": "",
        },
    }
    set_model_override(_factory(scenario))
    statement = "Qwen3.8-Flash-Next activates about six billion parameters per token."
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[_fact(statement, subject=SUBJECT, unit="parameters")], sources=_sources()
    )
    assert corrected[0]["status"] == "sourced"
    assert corrected[0]["text"] == statement
    assert logs[0]["outcome"] == "untouched"
    support_user = scenario["captured"][0][1]
    assert f"Recorded subject: {SUBJECT}" in support_user
    assert "Recorded unit: parameters" in support_user


async def test_scope_mismatch_after_hunt_is_disputed(director_settings: Settings):
    set_runtime_settings(director_settings)
    # The first reply has no mismatch, so the hunt runs; the second reply
    # reports the mismatch and the claim is disputed.
    replies = iter(
        [
            {"missing": ["the year"], "proven": "", "scope_mismatch": ""},
            {
                "missing": [],
                "proven": "",
                "scope_mismatch": "the statement's subject does not match the source",
            },
        ]
    )
    captured: list[str] = []

    def make(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            tname = info.output_tools[0].name if info.output_tools else "final_result"
            captured.append(role_hint)
            if role_hint == "claim_support":
                payload = next(replies)
            elif role_hint == "claim_evidence":
                payload = {"found": True, "source_url": SOURCE_URL, "quote": QUOTE}
            else:
                return ModelResponse(parts=[TextPart("ok")])
            return ModelResponse(parts=[ToolCallPart(tname, payload)])

        return FunctionModel(respond)

    set_model_override(make)
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[_fact("Qwen activates six billion parameters.", subject=SUBJECT)],
        sources=_sources(),
    )
    assert corrected[0]["status"] == "disputed"
    assert logs[0]["outcome"] == "disputed"
    assert captured.count("claim_evidence") == 1


async def test_unscoped_old_claim_still_loads_and_is_checked(director_settings: Settings):
    set_runtime_settings(director_settings)
    scenario = {"support": {"missing": [], "proven": "ModelX4 indexes phrases."}}
    set_model_override(_factory(scenario))
    # An old claim without subject/unit keys loads and is checked as unscoped.
    fact = {
        "id": "C1",
        "text": "The table holds 51B parameters.",
        "status": "sourced",
        "quote": QUOTE,
        "locator": "line 2",
        "source_url": SOURCE_URL,
    }
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[fact], sources=_sources()
    )
    assert corrected[0]["status"] == "sourced"
    assert logs[0]["outcome"] == "untouched"
    support_user = scenario["captured"][0][1]
    assert "Recorded subject: (unscoped" in support_user
    assert "Recorded unit: (none recorded)" in support_user
    # A proposal without the new fields keeps loading with empty defaults.
    prop = ClaimProposal(text="Old claim.", quote=QUOTE, source_url=SOURCE_URL)
    assert prop.subject == ""
    assert prop.unit == ""
    assert prop.scope_dispute == ""


async def test_scope_dispute_syncs_onto_the_proposal(director_settings: Settings):
    set_runtime_settings(director_settings)
    reason = "the 6B figure is Qwen3.8-Flash-Next's, not Qwen's"
    fact = _fact(
        "Qwen activates about six billion parameters per token.",
        subject=SUBJECT,
        unit="parameters",
    )
    fact["status"] = "disputed"
    fact["support_reason"] = reason
    fact["evidence"] = [{"source_url": SOURCE_URL, "quote": QUOTE, "locator": "line 2"}]
    prop = ClaimProposal(text=fact["text"], quote=QUOTE, source_url=SOURCE_URL)
    apply_support_corrections([fact], [prop])
    assert prop.scope_dispute == reason
    assert prop.support_note == reason
    # The quote and the source are real: they stay for the repair.
    assert prop.quote == QUOTE
    assert prop.source_url == SOURCE_URL


def test_stored_claims_carry_scope_and_unscoped_loads(director_settings: Settings):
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
    save_source(
        director_settings.database_url,
        project_id=pid,
        title=SOURCE_TITLE,
        url=SOURCE_URL,
        content_text=SOURCE_TEXT,
        sha256="abc",
    )
    proposals = [
        ClaimProposal(
            text="Qwen3.8-Flash-Next activates about 6B parameters per token.",
            source_url=SOURCE_URL,
            quote=QUOTE,
            subject=SUBJECT,
            unit="parameters",
        ),
        ClaimProposal(
            # An old claim without subject/unit: stored unscoped, still loads.
            text="The table holds 51B parameters.",
            source_url=SOURCE_URL,
            quote=QUOTE,
        ),
        ClaimProposal(
            text="Qwen activates about six billion parameters per token.",
            source_url=SOURCE_URL,
            quote=QUOTE,
            subject=SUBJECT,
            scope_dispute="the 6B figure is Qwen3.8-Flash-Next's, not Qwen's",
        ),
    ]
    rows = verify_and_store_claims(
        director_settings.database_url,
        run_id=rid,
        project_id=pid,
        proposals=proposals,
    )
    assert [r["status"] for r in rows] == ["sourced", "sourced", "disputed"]
    assert rows[0]["subject"] == SUBJECT
    assert rows[0]["unit"] == "parameters"
    assert rows[1]["subject"] == ""
    assert rows[1]["unit"] == ""
    assert rows[2]["quote_verified"] is True
    assert "scope_dispute" in rows[2]["locator"]
    # The production ledger loader reads the scope columns; old NULL rows load
    # as unscoped ("").
    from studio.production.creative.db import _load_claims

    with eng.connect() as conn:
        ledger = _load_claims(conn, pid)
    by_text = {row["text"]: row for row in ledger.values()}
    scoped = by_text["Qwen3.8-Flash-Next activates about 6B parameters per token."]
    assert scoped["subject"] == SUBJECT
    assert scoped["unit"] == "parameters"
    unscoped = by_text["The table holds 51B parameters."]
    assert unscoped["subject"] == ""
    assert unscoped["unit"] == ""
    disputed = by_text["Qwen activates about six billion parameters per token."]
    assert disputed["status"] == "disputed"
