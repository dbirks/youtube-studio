"""Scripted tests for the claim support check.

A quote standing in the source only says the quote is there, not that it
shows the claim. These tests cover: a quote that shows everything (kept),
a quote about the wrong subject (reduced or assumed), a comparison whose
second side is found in another stored source (kept with two evidence
quotes), a comparison whose second side is not found (only the shown side
remains), and the correction sync onto stored claim proposals.
"""

from __future__ import annotations

import json

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from studio.config import Settings
from studio.director.claim_support import (
    apply_support_corrections,
    run_claim_support_check,
    step_claim_support,
)
from studio.director.config import set_model_override
from studio.director.explore_steps import set_runtime_settings
from studio.director.schemas import ClaimProposal

SOURCE_A_URL = "https://example.org/modelx4-card"
SOURCE_A_TEXT = (
    "# ModelX4\n"
    "ModelX4 stores learned vectors for short phrases in an external table "
    "indexed by local token hashes.\n"
    "ModelX4 reads one row per phrase at inference time.\n"
)
SOURCE_B_URL = "https://example.org/other-notes"
SOURCE_B_TEXT = (
    "# Other system notes\n"
    "Other ties token embeddings to the output head instead of separate tables.\n"
    "Other has no lookup table of its own.\n"
)
QUOTE_A = (
    "ModelX4 stores learned vectors for short phrases in an external table "
    "indexed by local token hashes."
)
QUOTE_B = "Other ties token embeddings to the output head instead of separate tables."


def _sources() -> list[dict]:
    return [
        {"url": SOURCE_A_URL, "title": "ModelX4 card", "content_text": SOURCE_A_TEXT},
        {"url": SOURCE_B_URL, "title": "Other system notes", "content_text": SOURCE_B_TEXT},
    ]


def _fact(
    text: str,
    *,
    status: str = "sourced",
    quote: str | None = QUOTE_A,
    source_url: str | None = SOURCE_A_URL,
) -> dict:
    return {
        "id": "C1",
        "text": text,
        "status": status,
        "quote": quote,
        "locator": "line 2",
        "source_url": source_url,
    }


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
                asked = sum(1 for role, _ in scenario["captured"] if role == "claim_support")
                again = scenario.get("support_after_hunt")
                payload = again if again and asked > 1 else scenario["support"]
            elif role_hint == "claim_evidence":
                payload = scenario["evidence"]
            else:
                return ModelResponse(parts=[TextPart("ok")])
            return ModelResponse(parts=[ToolCallPart(tname, payload)])

        return FunctionModel(respond)

    return make


async def test_quote_that_shows_everything_is_untouched(director_settings: Settings):
    set_runtime_settings(director_settings)
    scenario = {
        "support": {"missing": [], "proven": "ModelX4 indexes phrases by hashes."},
        "evidence": {"found": False},
    }
    set_model_override(_factory(scenario))
    fact = _fact("ModelX4 indexes short phrases by local token hashes.")
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[fact], sources=_sources()
    )
    assert corrected[0]["text"] == fact["text"]
    assert corrected[0]["status"] == "sourced"
    assert logs[0]["outcome"] == "untouched"
    # The support call saw the statement, the source url/title, and its model.
    support_user = scenario["captured"][0][1]
    assert SOURCE_A_URL in support_user
    assert "ModelX4 card" in support_user
    assert "Source is of: ModelX4" in support_user


async def test_wrong_subject_quote_becomes_assumed(director_settings: Settings):
    set_runtime_settings(director_settings)
    scenario = {
        "support": {"missing": ["what SystemB stores"], "proven": ""},
        "evidence": {"found": False, "source_url": "", "quote": ""},
    }
    set_model_override(_factory(scenario))
    fact = _fact("SystemB stores learned vectors in a warm cache.")
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[fact], sources=_sources()
    )
    # The cited passage is about ModelX4; nothing useful is shown for SystemB.
    assert corrected[0]["status"] == "assumed"
    assert corrected[0]["text"] == fact["text"]  # never dropped, text kept
    assert "does not show a useful part" in corrected[0]["support_reason"]
    assert logs[0]["outcome"] == "assumed"
    # The claim carried a quote about the wrong subject: the hunt looked for
    # the part's subject and found no quote.
    assert logs[0]["evidence_found"] == []


async def test_partially_shown_claim_is_reduced_to_proven(director_settings: Settings):
    set_runtime_settings(director_settings)
    scenario = {
        "support": {
            "missing": ["what SystemB does"],
            "proven": "ModelX4 indexes short phrases by local token hashes.",
        },
        "evidence": {"found": False, "source_url": "", "quote": ""},
    }
    set_model_override(_factory(scenario))
    fact = _fact(
        "ModelX4 indexes short phrases by hashes, and SystemB warms its cache from the same table."
    )
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[fact], sources=_sources()
    )
    # Only the shown side remains; the proven part came from the same call.
    assert corrected[0]["text"] == "ModelX4 indexes short phrases by local token hashes."
    assert corrected[0]["status"] == "sourced"
    assert logs[0]["outcome"] == "reduced"
    roles = [role for role, _ in scenario["captured"]]
    assert roles == ["claim_support", "claim_evidence"]


async def test_comparison_second_side_found_in_another_source(director_settings: Settings):
    set_runtime_settings(director_settings)
    scenario = {
        "support": {
            "missing": ["what Other does"],
            "proven": "ModelX4 indexes short phrases by local token hashes.",
        },
        "support_after_hunt": {"missing": [], "proven": "both"},
        "evidence": {
            "found": True,
            "source_url": SOURCE_B_URL,
            "quote": QUOTE_B,
        },
    }
    set_model_override(_factory(scenario))
    fact = _fact(
        "ModelX4 indexes short phrases by local token hashes, while Other "
        "ties embeddings to the output head."
    )
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[fact], sources=_sources()
    )
    # Both sides shown: text untouched, two evidence quotes, one per side.
    assert corrected[0]["text"] == fact["text"]
    assert corrected[0]["status"] == "sourced"
    evidence = corrected[0]["evidence"]
    assert [e["quote"] for e in evidence] == [QUOTE_A, QUOTE_B]
    assert evidence[1]["source_url"] == SOURCE_B_URL
    assert evidence[1]["locator"]  # a real locator from the stored source
    assert logs[0]["outcome"] == "untouched"


async def test_comparison_second_side_not_found_keeps_shown_side(
    director_settings: Settings,
):
    set_runtime_settings(director_settings)
    scenario = {
        "support": {
            "missing": ["what Other does"],
            "proven": "ModelX4 indexes short phrases by local token hashes.",
        },
        "evidence": {"found": False, "source_url": "", "quote": ""},
    }
    set_model_override(_factory(scenario))
    fact = _fact(
        "ModelX4 indexes short phrases by local token hashes, while Other "
        "ties embeddings to the output head."
    )
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[fact], sources=_sources()
    )
    # Only the shown side remains: no false difference to the other system.
    assert corrected[0]["text"] == "ModelX4 indexes short phrases by local token hashes."
    assert len(corrected[0]["evidence"]) == 1
    assert logs[0]["outcome"] == "reduced"


async def test_non_sourced_claims_pass_through(director_settings: Settings):
    set_runtime_settings(director_settings)
    scenario = {"support": {"missing": [], "proven": ""}, "evidence": {"found": False}}
    set_model_override(_factory(scenario))
    facts = [
        _fact("An assumed thought.", status="assumed", quote=None, source_url=None),
    ]
    corrected, logs, _usages, _secs = await run_claim_support_check(facts=facts, sources=_sources())
    assert corrected == facts
    assert logs == []
    assert scenario.get("captured", []) == []  # no model call was made


async def test_step_wrapper_and_correction_sync(director_settings: Settings):
    set_runtime_settings(director_settings)
    scenario = {
        "support": {"missing": ["what Other does"], "proven": "ModelX4 indexes hashes."},
        "evidence": {
            "found": True,
            "source_url": SOURCE_B_URL,
            "quote": QUOTE_B,
        },
    }
    set_model_override(_factory(scenario))
    ledger = [
        _fact(
            "ModelX4 indexes short phrases by hashes, while Other ties "
            "embeddings to the output head."
        )
    ]
    payload = json.dumps({"ledger": ledger, "sources": _sources()})
    raw = json.loads(await step_claim_support(payload))
    assert raw["seconds"] >= 0
    # present fields keep working; the evidence list rides along
    prop = ClaimProposal(text="x", quote=QUOTE_A, source_url=SOURCE_A_URL)
    apply_support_corrections(raw["ledger"], [prop])
    assert len(prop.evidence) == 2
    assert prop.evidence[0].quote == QUOTE_A
    assert prop.evidence[1].quote == QUOTE_B


async def test_demotion_sync_clears_the_quote(director_settings: Settings):
    set_runtime_settings(director_settings)
    scenario = {
        "support": {"missing": ["everything about the claim"], "proven": ""},
        "evidence": {"found": False, "source_url": "", "quote": ""},
    }
    set_model_override(_factory(scenario))
    fact = _fact("SystemB stores learned vectors in a warm cache.")
    payload = json.dumps({"ledger": [fact], "sources": _sources()})
    raw = json.loads(await step_claim_support(payload))
    assert raw["ledger"][0]["status"] == "assumed"
    prop = ClaimProposal(text=fact["text"], quote=QUOTE_A, source_url=SOURCE_A_URL)
    apply_support_corrections(raw["ledger"], [prop])
    # Stored verification must agree with the demotion: no quote left to
    # re-verify as sourced, and the reason recorded.
    assert prop.quote is None
    assert prop.source_url is None
    assert prop.support_note


async def test_duplicate_evidence_is_deduped(director_settings: Settings):
    set_runtime_settings(director_settings)
    scenario = {
        "support": {
            "missing": ["a first missing part", "a second missing part"],
            "proven": "ModelX4 indexes short phrases by hashes.",
        },
        # Every hunt answer is a span of the claim's own quote's source that
        # contains the quote itself.
        "evidence": {
            "found": True,
            "source_url": SOURCE_A_URL,
            "quote": QUOTE_A + "\nModelX4 reads one row per phrase at inference time.",
        },
    }
    set_model_override(_factory(scenario))
    fact = _fact("ModelX4 indexes short phrases by hashes.")
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[fact], sources=_sources()
    )
    # The same quote never rides twice, and a span contained in the original
    # (or vice versa) leaves one entry: the original quote first.
    assert len(corrected[0]["evidence"]) == 1
    assert corrected[0]["evidence"][0]["quote"] == QUOTE_A
    assert logs[0]["outcome"] == "reduced"


async def test_what_was_found_stays_when_another_part_is_still_missing(director_settings: Settings):
    set_runtime_settings(director_settings)
    both = "ModelX4 indexes phrases by hashes; Other ties embeddings to the output head."
    scenario = {
        "support": {"missing": ["what Other does", "the year"], "proven": "ModelX4 hashes."},
        "support_after_hunt": {"missing": ["the year"], "proven": both},
        "evidence": {"found": True, "source_url": SOURCE_B_URL, "quote": QUOTE_B},
    }
    set_model_override(_factory(scenario))
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[_fact(both + " Both since 2019.")], sources=_sources()
    )
    assert corrected[0]["text"] == both
    assert [e["quote"] for e in corrected[0]["evidence"]] == [QUOTE_A, QUOTE_B]
    assert logs[0]["outcome"] == "reduced"
    second = [user for role, user in scenario["captured"] if role == "claim_support"][1]
    assert QUOTE_A in second and QUOTE_B in second


async def test_a_claim_nobody_could_check_is_not_called_sourced(director_settings: Settings):
    set_runtime_settings(director_settings)
    set_model_override(_factory({}))  # the model call fails
    corrected, logs, _usages, _secs = await run_claim_support_check(
        facts=[_fact("ModelX4 indexes short phrases by hashes.")], sources=_sources()
    )
    assert corrected[0]["status"] == "assumed"
    assert corrected[0]["support_reason"]
    assert logs[0]["outcome"] == "assumed"
