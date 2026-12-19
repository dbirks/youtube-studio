"""Offline tests for the script-quality pipeline (orchestrator method).

Every model call is a deterministic FunctionModel dispatched by role hint, so
the suite never touches the network. The tests pin the method decided at
07:40 and simplified at 12:52: the division's idea, facts and title, five
concurrent free drafts, one truth-only check per draft with ONE rewrite only
where a draft has faults, one pick among the finished texts, one replacement
call for the sentences the pick still calls false, a word-preserving split
where a line without a claim is normal, and the 429 retry ladder.
"""

from __future__ import annotations

import asyncio

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

import studio.director.config  # noqa: F401  (director must initialise first)
from studio.director.config import RuntimeModels, set_model_override
from studio.production.creative.schemas import ScreenScript
from studio.production.creative.scripting import retry as retry_mod
from studio.production.creative.scripting.divide import divide_project
from studio.production.creative.scripting.prompts import (
    CHECK_PROMPT,
    EXAMPLE_AS_CLAIM_INSTRUCTION,
    build_divided_note,
    build_note,
)
from studio.production.creative.scripting.retry import retry_call
from studio.production.creative.scripting.rules import (
    as_heard,
    classify_form_error,
    cut_to_lines,
    distinctness_report,
    form_error_buckets,
    homophone_pair_faults,
    marks_comparison,
    split_sentences,
    ungrounded_numbers,
    validate_quality,
)
from studio.production.creative.scripting.set_check import (
    SetScriptRecord,
    check_script_set,
    repick_from_finished_drafts,
)
from studio.production.creative.scripting.writer import (
    DraftFailed,
    _spoken_answer,
    apply_code_replacements,
    revise_script_words,
    run_check,
    split_commitment,
    split_text,
    write_script,
)

LEDGER = {
    "cnext": {
        "id": "cnext",
        "status": "sourced",
        "text": "A language model turns tokens into the next token.",
    },
    "c24": {
        "id": "c24",
        "status": "sourced",
        "text": "A lookup reads 24 rows; three orders times eight heads make 24 shards.",
    },
    "cwindow": {
        "id": "cwindow",
        "status": "sourced",
        "text": "A longer token window reads more rows per lookup.",
    },
    "cdeep": {
        "id": "cdeep",
        "status": "sourced",
        "text": "DeepSeek places its lookup tables at two fixed layers.",
    },
    "cqwen": {
        "id": "cqwen",
        "status": "sourced",
        "text": "Qwen places its table near the bottom layers and can offload it to host memory.",
    },
    "cgate": {
        "id": "cgate",
        "status": "sourced",
        "text": "A gate compares the retrieved row with the current context and can suppress it.",
    },
}

#: The rewritten text the split must preserve, word for word.
T1_SENTENCES = [
    "Why does a model spend early layers rebuilding a name it has read before?",
    "The answer is a lookup table, a bank of rows read by the last few tokens.",
    "Each token window hashes to one row, and New York City hashes as a single window.",
    "One lookup reads about 24 rows, because three orders times eight heads read a row.",
    "DeepSeek places its lookup tables at two fixed layers, counted from the bottom.",
    "Qwen places its table near the bottom and can move it to host memory.",
    "A gate, the part that compares the row with the current context, suppresses noise.",
    "New York City keeps appearing, and the same rows serve every phrase that shares it.",
    "So you can predict: a longer token window reads more rows, not slower ones.",
]
T1 = " ".join(T1_SENTENCES)

LINE_CLAIMS = [
    ("s1", "a", T1_SENTENCES[0], ["cnext"]),
    ("s2", "a", T1_SENTENCES[1], ["cwindow"]),
    ("s3", "a", T1_SENTENCES[2], ["cwindow"]),
    ("s4", "b", T1_SENTENCES[3], ["c24"]),
    ("s5", "b", T1_SENTENCES[4], ["cdeep"]),
    ("s6", "b", T1_SENTENCES[5], ["cqwen"]),
    ("s7", "c", T1_SENTENCES[6], ["cgate"]),
    ("s8", "c", T1_SENTENCES[7], ["cwindow"]),
    ("s9", "c", T1_SENTENCES[8], ["c24", "cwindow"]),
]


def fixture_screen() -> dict:
    scene_defs = [
        {"id": "a", "title": "The problem", "showing": "One name card", "simplifies": "Stack math"},
        {"id": "b", "title": "The lookup", "showing": "Row card moves", "simplifies": "Hashing"},
        {"id": "c", "title": "Two labs", "showing": "Two stacks", "simplifies": "Sizes"},
    ]
    return {
        "language": "en",
        "title": "The lookup table beside the stack",
        "scenes": scene_defs,
        "lines": [
            {"id": lid, "scene_id": sid, "text": text, "claim_ids": claims}
            for lid, sid, text, claims in LINE_CLAIMS
        ],
        "markers": [
            {"name": "example", "line_id": "s3", "phrase": "New York City"},
            {"name": "gate", "line_id": "s7", "phrase": "suppresses noise"},
        ],
    }


def split_answer(n: int, claims: list[list[str]] | None = None) -> dict:
    """A valid SplitAnswer for ``n`` numbered lines, scenes of at most 3."""
    scenes = [
        {
            "shown": f"The one object on screen, part {start}",
            "simplifies": "The detail the abstraction hides",
            "line_numbers": list(range(start, min(start + 3, n + 1))),
        }
        for start in range(1, n + 1, 3)
    ]
    if claims is None:
        base = [entry[3] for entry in LINE_CLAIMS]
        claims = base + [["cnext"]] * max(0, n - len(base))
    return {
        "scenes": scenes,
        "line_claims": [
            {"line_number": index + 1, "claim_ids": claim_ids}
            for index, claim_ids in enumerate(claims)
        ],
    }


def count_prompt_lines(prompt: str) -> int:
    import re

    return len(re.findall(r"^\d+\. ", prompt, re.M))


DRAFT_TEXTS = [
    "Draft one speaks about the table in its own first words.",
    "Draft two speaks about the rows in its own second words.",
    "Draft three speaks about the gate in its own third words.",
    "Draft four speaks about the window in its own fourth words.",
    "Draft five speaks about the address in its own fifth words.",
]

#: The default check finds one fault, so every draft gets its one rewrite.
CHECK_FAULTY = {
    "faults": [
        {
            "kind": "A",
            "quote": "a bank of rows read by the last few tokens",
            "correction": "say what the bank holds in plain words",
        }
    ]
}
CHECK_CLEAN = {"faults": []}


def models() -> RuntimeModels:
    return RuntimeModels(
        director_model="m",
        image_model="m",
        task_model="m",
        asr_model="m",
        asr_word_model="m",
        base_url=None,
        api_key=None,
    )


def last_prompt(messages: list[ModelMessage]) -> str:
    """The user-visible text of a call: user prompts (and any plain text)."""
    texts: list[str] = []
    for message in messages:
        for part in message.parts:
            if isinstance(part, UserPromptPart):
                content = part.content
                if isinstance(content, str):
                    texts.append(content)
                elif isinstance(content, list):
                    texts.append("\n".join(str(item.get("text", item)) for item in content))
            elif isinstance(part, TextPart):
                texts.append(part.content)
    return "\n".join(texts)


class Harness:
    """Role-hint dispatch with a call log; structured roles answer ToolCallPart."""

    def __init__(self, responders: dict[str, object]) -> None:
        self.calls: list[tuple[str, str]] = []
        self.responders = responders
        self.state: dict[str, int] = {}

    def install(self) -> None:
        def override(model_name: str, role_hint: str):
            return FunctionModel(self.respond(role_hint))

        set_model_override(override)

    def uninstall(self) -> None:
        set_model_override(None)

    def roles(self, name: str) -> list[str]:
        return [role for role, _ in self.calls if role.endswith(name)]

    def prompts_for(self, name: str) -> list[str]:
        return [prompt for role, prompt in self.calls if role.endswith(name)]

    def respond(self, role_hint: str):
        def handler(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            prompt = last_prompt(messages)
            self.calls.append((role_hint, prompt))
            key = role_hint.rsplit("scripting_", 1)[-1]
            responder = self.responders.get(key)
            if responder is None:
                raise AssertionError(f"unexpected role {role_hint}")
            if isinstance(responder, Exception):
                raise responder
            count = self.state.get(key, 0)
            self.state[key] = count + 1
            if isinstance(responder, list):  # stateful: one response per attempt
                responder = responder[min(count, len(responder) - 1)]
            if callable(responder):
                responder = responder(count, prompt)
            if key.startswith("draft") or key in ("rewrite", "set_one_idea"):
                return ModelResponse(parts=[TextPart(responder)])
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, responder)])

        return handler


BASE_RESPONDERS = {
    **{f"draft_draft-{index}": text for index, text in enumerate(DRAFT_TEXTS, start=1)},
    "pick": {"choice": 2, "still_false": []},
    "check": CHECK_FAULTY,
    "rewrite": T1,
    "split": lambda count, prompt: split_answer(count_prompt_lines(prompt)),
    "replace_false": {"replacements": []},
    "revise_words": {"replacements": []},
    "set_repick": {"choice": 1, "still_false": []},
    "set_check": {"findings": []},
    "set_one_idea": "the derived one idea",
}


def run_write(**overrides) -> dict:
    responders = {**BASE_RESPONDERS, **overrides.pop("responders", {})}
    harness = Harness(responders)
    harness.install()
    try:
        return asyncio.run(
            write_script(
                title="Lookup tables explainer",
                goal="Explain lookup tables.",
                mental_object={"object": "row card"},
                treatment={
                    "title": "rails",
                    "angle": "the model works out again who New York City is",
                },
                ledger=LEDGER,
                models_cfg=models(),
                **overrides,
            )
        )
    finally:
        harness.uninstall()


# ---------------------------------------------------------------- rule tests


def test_as_heard_keeps_engram_and_ngram_apart_and_still_drops_the_id_plural():
    # 2026-12-19 voice lab: both recognisers hear "EN gram" and "n gram"
    # distinctly (8/8 runs each), so the written terms no longer collapse
    # into one "engram"; the reviewed confusion that stays is the dropped
    # plural of "ID".
    assert as_heard("An n-gram lookup, Engram style") == "An n-gram lookup, Engram style"
    assert as_heard("The token ids hash to rows") == "The token id hash to rows"


def test_a_spoken_engram_or_ngram_passes_the_gate():
    # The ban was retired 2026-12-19 (docs/research/2026-12-19-engram-vs-
    # ngram-speech.md): a script that speaks either term passes; the
    # qualified-pair rule is the surviving check. Each line keeps 10+ words
    # because the form gate also checks line length.
    screen = ScreenScript.model_validate(fixture_screen())
    qualified = "DeepSeek's Engram reads an n-gram table, a bank of rows read by tokens."
    screen.lines[1].text = qualified
    assert validate_quality(screen, LEDGER) == []
    bare = ScreenScript.model_validate(fixture_screen())
    bare.lines[1].text = "The answer is Engram, a bank of rows read by the last few tokens."
    assert validate_quality(bare, LEDGER) == []


# ------------------------------------------------------- homophone pair rule


def test_homophone_pair_flags_a_sentence_naming_both_terms_bare():
    sentence = "Both Engram and n-gram store patterns at every layer."
    faults = homophone_pair_faults(sentence)
    assert len(faults) == 1
    assert sentence.startswith(faults[0].quote.strip())
    assert "Engram stands bare" in faults[0].correction
    assert "n-gram stands bare" in faults[0].correction
    assert "DeepSeek's Engram" in faults[0].correction


def test_homophone_pair_passes_the_qualified_forms():
    # The task's passing sentence, plus the other qualified spellings.
    assert homophone_pair_faults("DeepSeek's Engram uses an n-gram table.") == []
    assert homophone_pair_faults("The Engram module and an n-gram lookup read rows.") == []
    assert homophone_pair_faults("DeepSeek\u2019s Engram beats the n-gram baseline.") == []
    assert homophone_pair_faults("The n-gram counting and the lookup differ.") == []


def test_homophone_pair_leaves_single_term_sentences_alone():
    # The rule is about a sentence naming BOTH terms; one term is the
    # glossary's business.
    assert homophone_pair_faults("The Engram stores patterns at every layer.") == []
    assert homophone_pair_faults("A plain n-gram counts recent words.") == []
    assert homophone_pair_faults("No terms at all here.") == []


def test_validate_quality_is_form_and_claims_only():
    # 2026-12-19: the sound-rule refusal is retired; the gate is form and
    # claims (the pair rule repairs upstream in the truth check).
    screen = ScreenScript.model_validate(fixture_screen())
    assert validate_quality(screen, LEDGER) == []


def test_cut_to_lines_keeps_every_word_in_order():
    lines = cut_to_lines(T1)
    # Character-exact: joining the lines reproduces the stripped text.
    assert "".join(lines) == T1.strip()
    assert lines and all(len(line.split()) >= 10 for line in lines)


def test_cut_to_lines_keeps_sentences_whole_and_join_is_exact():
    long_sentence = (
        "The model reads the last few tokens and hashes them to a row, and the "
        "row comes back with a learned vector that the layers add to the stream."
    )
    lines = cut_to_lines(long_sentence)
    # A line is a complete sentence: a comma does not cut it into a fragment
    # that begins mid-sentence (orchestrator 10:30).
    assert lines == [long_sentence]
    assert "".join(lines) == long_sentence

    text = "First sentence here. Second, longer sentence with a comma. Third one."
    lines = cut_to_lines(text)
    # The invariant is the characters: the joined lines are the input again.
    assert "".join(lines) == text
    # No line begins in the middle of a sentence: each line ends one.
    for line in lines:
        assert line.strip()[-1] in ".!?\"'"


def test_cut_to_lines_only_chunks_an_absurd_sentence_at_spaces():
    absurd = "word " * 80  # 80 words, one "sentence": past 2x the line limit.
    lines = cut_to_lines(absurd.strip())
    assert len(lines) > 1
    assert "".join(lines) == absurd.strip()


def test_cut_to_lines_keeps_every_line_within_the_schema_limit():
    # A sentence past the schema's 220-character line limit is the one thing
    # cut at spaces, so no ScriptLine can ever be refused for length.
    long_sentence = (
        "The deeper layers take the retrieved vector and keep reading, and the "
        "same row comes back for every phrase that shares the last few tokens, "
        "so the lookup repeats itself across the whole sentence without ever "
        "tiring, and the layers never know that they are reading a table."
    )
    assert len(long_sentence) > 220
    lines = cut_to_lines(long_sentence)
    assert len(lines) > 1
    assert all(len(line) <= 220 for line in lines)
    assert "".join(lines) == long_sentence


def test_split_sentences_is_character_exact_and_version_safe():
    text = (
        'DeepSeek V4.1 Flash is newer. He read "Diana, Princess of Wales." '
        "Without help, the early layers spend most of their time. Wait... then. "
        "24 tokens arrive each time."
    )
    sentences = split_sentences(text)
    assert "".join(sentences) == text
    # Never inside a number or version.
    assert any("V4.1" in sentence for sentence in sentences)
    assert not any(sentence.endswith("V4.") for sentence in sentences)
    # A quote ending in a full stop splits after the quote: no loose mark.
    assert any(sentence.startswith("Without help") for sentence in sentences)
    assert not any(
        sentence.strip().endswith('"') and len(sentence.split()) < 4 for sentence in sentences
    )
    # A digit can start a sentence.
    assert any(sentence.startswith("24 tokens") for sentence in sentences)


def test_cut_to_lines_never_cuts_at_dashes():
    text = (
        "One object changes: a table \u2014 groups of two and three tokens, "
        "and in one model also four."
    )
    lines = cut_to_lines(text)
    assert "".join(lines) == text
    assert not any(line.lstrip().startswith("\u2014") for line in lines)


def test_distinctness_report_flags_the_same_script():
    findings = distinctness_report([("a", T1), ("b", T1.replace("lookup table", "table"))])
    assert findings and findings[0].overlap >= 0.9
    assert distinctness_report([("a", T1), ("b", "Different words entirely." * 8)]) == []


def test_build_note_carries_owner_words_facts_and_angle():
    note = build_note(
        owner_words="Why look something up?",
        facts=[("f1", "The key is the last few tokens.")],
        angle="an open-book exam",
    )
    assert "Why look something up?" in note
    assert "[f1] The key is the last few tokens." in note
    assert "Angle for this video: an open-book exam" in note
    # One video is one idea (11:52): the idea is assigned by the division, so
    # the note no longer asks for a commitment line.
    assert "One video is one idea." in note
    assert "After this video the viewer understands why" not in note
    # The opening is one short line, not a list of rules.
    assert "Open with something concrete that happens" in note
    # Without siblings, nothing is marked as told elsewhere.
    assert "do not tell them here" not in note


def test_build_note_lists_sibling_videos_as_told_elsewhere():
    note = build_note(
        owner_words="Why?",
        facts=[("f1", "A fact.")],
        angle="my angle",
        sibling_videos=["Video one — its idea", "Video two — its idea"],
    )
    assert "do not tell them here" in note
    assert "Video one — its idea" in note
    assert "Video two — its idea" in note


def test_retry_call_retries_then_succeeds(monkeypatch):
    monkeypatch.setattr(retry_mod, "RETRY_DELAYS_S", (0.01, 0.02, 0.03))
    monkeypatch.setattr(retry_mod, "JITTER_S", 0.0)
    attempts = {"n": 0}

    async def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ConnectionError("backend at capacity")
        return "ok"

    assert asyncio.run(retry_call(flaky, label="test")) == "ok"
    assert attempts["n"] == 3


def test_retry_call_gives_up_after_the_budget(monkeypatch):
    monkeypatch.setattr(retry_mod, "RETRY_DELAYS_S", (0.01,))
    monkeypatch.setattr(retry_mod, "JITTER_S", 0.0)
    monkeypatch.setattr(retry_mod, "MAX_RETRY_S", 0.05)

    async def always():
        raise ConnectionError("backend at capacity")

    with pytest.raises(RuntimeError, match="kept failing"):
        asyncio.run(retry_call(always, label="test"))


def test_apply_code_replacements_fixes_what_the_rules_name():
    text, count = apply_code_replacements(
        "DeepSeek injects at layer 2 and Qwen inserts a table. "
        "DeepSeek-V4.1-Flash is newer than before. "
        "The tables inject and injected at two layers."
    )
    assert "DeepSeek places at layer 2" in text
    assert "Qwen places a table" in text
    assert "DeepSeek-V4.1-Flash" not in text
    # The ambiguous verb is replaced wherever it stands, not only after a
    # model name (round 10 left "and injects at two layers" in the text).
    assert "inject" not in text.lower()
    assert "The tables places and placed at two layers." in text
    assert count >= 5


def test_speakability_faults_name_the_unspeakable_words():
    from studio.production.creative.scripting.rules import speakability_faults

    faults = speakability_faults(
        "The model has 384,006,168 rows. DeepSeek injects at layer 2. "
        "The token ids hash to rows. An n-gram lookup reads them."
    )
    quotes = [fault.quote for fault in faults]
    assert any("384,006,168" in quote for quote in quotes)
    assert any("injects" in quote for quote in quotes)
    assert any("ids" in quote for quote in quotes)
    # 2026-12-19: the n-gram ban is retired - "n gram" is a measured spoken
    # form the recognisers hear distinctly; it is no longer a fault.
    assert not any("n-gram" in quote for quote in quotes)


# ------------------------------------------------------- write_script tests


def test_write_script_end_to_end_returns_the_payload(monkeypatch):
    # The pick shows the drafts in random order; pin the shuffle so the
    # choice maps to a known draft.
    monkeypatch.setattr("random.shuffle", lambda items: None)
    payload = run_write()
    assert set(payload) >= {
        "screen",
        "critique",
        "usages",
        "drafts",
        "pick",
        "checks",
        "split",
        "quality",
    }
    assert len(payload["drafts"]) == 5  # five free drafts (12:52 step 1)
    assert payload["pick"]["label"] == "draft-2"
    assert payload["split"]["grouping_fallback"] is False
    assert payload["split"]["lines"] == 9
    assert payload["quality"]["form_passed"] is True
    # Every draft was rewritten once (the check found faults); the pick chose.
    for draft in payload["drafts"]:
        assert draft["text"] != draft["finished"]
        assert draft["finished"] == T1
    assert payload["checks"]["draft-1"]["faults"]
    spoken = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert spoken.split() == T1.split()


def test_five_drafts_run_before_the_pick():
    harness = Harness(BASE_RESPONDERS)
    harness.install()
    try:
        asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "a"},
                ledger=LEDGER,
                models_cfg=models(),
            )
        )
    finally:
        harness.uninstall()
    draft_indexes = [
        i for i, (role, _) in enumerate(harness.calls) if role.startswith("scripting_draft")
    ]
    check_indexes = [i for i, (role, _) in enumerate(harness.calls) if role.endswith("check")]
    pick_indexes = [i for i, (role, _) in enumerate(harness.calls) if role.endswith("pick")]
    assert len(draft_indexes) == 5
    # Each draft is checked on its own; the pick comes after every check.
    assert len(check_indexes) == 5
    assert pick_indexes and min(pick_indexes) > max(check_indexes)


def test_one_failing_draft_leaves_the_other_four(monkeypatch):
    # The failing draft goes through the central model-call wrapper, which waits
    # out capacity errors on a backoff ladder (10..160 s); make the waits instant
    # here so the ladder is exhausted without real sleeping.
    async def instant_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", instant_sleep)
    payload = run_write(responders={"draft_draft-3": ConnectionError("backend at capacity")})
    assert len(payload["drafts"]) == 4
    assert len(payload["draft_failures"]) == 1
    assert payload["quality"]["form_passed"] is True


def test_no_faults_means_the_draft_stays_word_for_word(monkeypatch):
    monkeypatch.setattr("random.shuffle", lambda items: None)
    harness = Harness({**BASE_RESPONDERS, "check": CHECK_CLEAN})
    harness.install()
    try:
        payload = asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "a"},
                ledger=LEDGER,
                models_cfg=models(),
            )
        )
    finally:
        harness.uninstall()
    # No faults: no rewrite at all, and the picked draft is the raw words.
    assert harness.prompts_for("rewrite") == []
    spoken = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert spoken == DRAFT_TEXTS[1]  # the pick chose draft 2


def test_the_pair_rule_joins_the_check_so_the_rewrite_fixes_it(monkeypatch):
    # 2026-12-19: a draft naming both terms bare gets the deterministic
    # fault merged into the (clean) truth check, so the ONE rewrite repairs
    # it before narration.
    monkeypatch.setattr("random.shuffle", lambda items: None)
    pair_draft = (
        "Draft two speaks about the rows in its own second words. "
        "Both Engram and n-gram store patterns at every layer."
    )
    harness = Harness(
        {**BASE_RESPONDERS, "check": CHECK_CLEAN, "draft_draft-2": pair_draft, "rewrite": T1}
    )
    harness.install()
    try:
        payload = asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "a"},
                ledger=LEDGER,
                models_cfg=models(),
            )
        )
    finally:
        harness.uninstall()
    # Only the pair-violating draft rewrote, and the rewrite saw the rule.
    rewrites = harness.prompts_for("rewrite")
    assert len(rewrites) == 1
    assert "Both Engram and n-gram" in rewrites[0]
    assert "DeepSeek's Engram" in rewrites[0]
    assert "n-gram table" in rewrites[0]
    spoken = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert "Engram" not in spoken and "n-gram" not in spoken  # the rewrite's T1


def test_the_check_asks_only_truth_questions_against_all_facts():
    # 12:52 step 2: the check asks ONLY which sentence is false, gives a
    # reason the facts do not give, or gives one model's fact to another.
    # 13:42 point 4: and names a passage that explains another video's idea
    # for more than one sentence, so the one rewrite takes it out.
    assert "say something the facts do not say" in CHECK_PROMPT
    assert "reason or motive the facts do not give" in CHECK_PROMPT
    assert "give a fact of one model to another model" in CHECK_PROMPT
    assert "more than one sentence" in CHECK_PROMPT
    assert "told in another video" in CHECK_PROMPT
    harness = Harness(BASE_RESPONDERS)
    harness.install()
    try:
        asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "a"},
                ledger=LEDGER,
                models_cfg=models(),
            )
        )
    finally:
        harness.uninstall()
    for prompt in harness.prompts_for("check"):
        for claim in LEDGER.values():
            assert claim["text"] in prompt  # checked against ALL facts
        assert EXAMPLE_AS_CLAIM_INSTRUCTION in prompt


def test_the_one_rewrite_carries_the_faults_and_the_length():
    harness = Harness(BASE_RESPONDERS)
    harness.install()
    try:
        asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "a"},
                ledger=LEDGER,
                models_cfg=models(),
            )
        )
    finally:
        harness.uninstall()
    rewrite_prompts = harness.prompts_for("rewrite")
    assert len(rewrite_prompts) == 5  # one rewrite per draft that has faults
    assert "a bank of rows read by the last few tokens" in rewrite_prompts[0]
    assert "must have 130 to 190" in rewrite_prompts[0]
    assert "it has 11 words" in rewrite_prompts[0]  # the draft's own length


def test_pick_uses_the_model_number(monkeypatch):
    monkeypatch.setattr("random.shuffle", lambda items: None)
    payload = run_write(responders={"pick": {"choice": 3, "still_false": []}})
    assert payload["pick"]["label"] == "draft-3"


def test_pick_sees_the_owner_words_the_idea_and_all_facts():
    harness = Harness(BASE_RESPONDERS)
    harness.install()
    try:
        asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "a"},
                ledger=LEDGER,
                models_cfg=models(),
                owner_words="Why look something up?",
                idea="the table saves the early layers from rebuilding a name",
                fact_ids=["cnext"],
            )
        )
    finally:
        harness.uninstall()
    prompt = harness.prompts_for("pick")[0]
    assert "Why look something up?" in prompt
    assert "the table saves the early layers from rebuilding a name" in prompt
    for claim in LEDGER.values():
        assert claim["text"] in prompt  # ALL facts, not only the video's own


def test_pick_still_false_sentences_get_one_replacement_call():
    old = T1_SENTENCES[3]
    new = "One lookup reads a few rows for every token."
    harness = Harness(
        {
            **BASE_RESPONDERS,
            "pick": {"choice": 1, "still_false": [old]},
            "replace_false": {"replacements": [{"old_sentence": old, "new_sentence": new}]},
        }
    )
    harness.install()
    try:
        payload = asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "a"},
                ledger=LEDGER,
                models_cfg=models(),
            )
        )
    finally:
        harness.uninstall()
    assert len(harness.prompts_for("replace_false")) == 1
    assert old in harness.prompts_for("replace_false")[0]
    spoken = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert old not in spoken
    assert new in spoken
    # Everything else stays word for word.
    for sentence in T1_SENTENCES:
        if sentence != old:
            assert sentence in spoken
    # Nothing after the replacement call touches the text but the split.
    replace_index = next(
        i for i, (role, _) in enumerate(harness.calls) if role.endswith("replace_false")
    )
    later = [role for role, _ in harness.calls[replace_index + 1 :]]
    assert all(role.endswith("split") for role in later)


def test_a_replacement_with_no_exact_match_keeps_the_sentence_and_warns():
    payload = run_write(
        responders={
            "pick": {"choice": 1, "still_false": ["a sentence that is not in the text"]},
            "replace_false": {
                "replacements": [
                    {"old_sentence": "a sentence that is not in the text", "new_sentence": "x"}
                ]
            },
        }
    )
    assert any("no exact match" in warning for warning in payload["quality"]["warnings"])
    spoken = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert spoken.split() == T1.split()


def test_style_faults_never_end_in_no_script():
    style_only = {
        "faults": [
            {"kind": "B", "quote": "bank of rows", "correction": "plain words"},
            {"kind": "C", "quote": "so you can predict", "correction": "make the link"},
            {"kind": "D", "quote": "the closing question", "correction": "answerable"},
            {"kind": "E", "quote": "owner asked", "correction": "answered"},
        ]
    }
    payload = run_write(responders={"check": style_only})
    assert payload["screen"]["lines"]  # a script still exists
    assert payload["quality"]["form_passed"] is True


def test_split_invalid_grouping_retries_then_passes():
    bad = {
        "scenes": [{"shown": "a", "simplifies": "b", "line_numbers": [1]}],
        "line_claims": [{"line_number": 1, "claim_ids": ["cnext"]}],
    }
    payload = run_write(responders={"split": [bad, split_answer(9)]})
    assert payload["split"]["grouping_fallback"] is False
    assert len(payload["screen"]["lines"]) == 9


def test_split_grouping_invalid_twice_falls_back_to_code_groups():
    bad = {
        "scenes": [{"shown": "a", "simplifies": "b", "line_numbers": [1, 1]}],
        "line_claims": [{"line_number": 1, "claim_ids": ["cnext"]}],
    }
    payload = run_write(responders={"split": bad})
    assert payload["split"]["grouping_fallback"] is True
    assert len(payload["screen"]["lines"]) == 9
    spoken = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert spoken.split() == T1.split()  # the code cut, so words cannot change


def test_split_enforces_text_order_so_lines_never_scramble():
    # Scenes that cover every line but out of order are invalid: the code falls
    # back to groups of 2-3, and the joined lines stay the text in order.
    scenes = [
        {"shown": "x", "simplifies": "y", "line_numbers": [4, 5, 6]},
        {"shown": "x", "simplifies": "y", "line_numbers": [1, 2, 3]},
        {"shown": "x", "simplifies": "y", "line_numbers": [7, 8, 9]},
    ]
    claims = [{"line_number": i, "claim_ids": ["cnext"]} for i in range(1, 10)]
    payload = run_write(responders={"split": {"scenes": scenes, "line_claims": claims}})
    assert payload["split"]["grouping_fallback"] is True
    lines = payload["screen"]["lines"]
    assert [line["id"] for line in lines] == [f"l{i}" for i in range(1, len(lines) + 1)]
    spoken = " ".join(line["text"] for line in lines)
    assert spoken.split() == T1.split()  # the code cut, so words cannot change


def test_a_line_without_a_claim_is_normal_and_never_removed():
    # 12:52 step 5: a transition, a question or an opening may have no claim.
    # It stays; the closest fact is attached; a fact-line without a claim is
    # a warning, never a removal.
    claims = []
    for number in range(1, 10):
        entry = {"line_number": number, "claim_ids": [], "states_fact": False}
        if number == 2:
            entry["states_fact"] = True  # states a fact, no claim: a warning
        elif number > 2:
            entry["claim_ids"] = ["cnext"]
        claims.append(entry)
    payload = run_write(
        responders={"split": {"scenes": split_answer(9)["scenes"], "line_claims": claims}}
    )
    lines = payload["screen"]["lines"]
    assert len(lines) == 9  # nothing removed
    assert all(line["claim_ids"] for line in lines)  # the closest fact attached
    assert any("line 2 states a fact" in warning for warning in payload["quality"]["warnings"])


def test_sound_findings_are_warnings_and_never_repair_the_text():
    # 2026-12-19: the Engram/n-gram ban is retired - a script that speaks
    # either term is not a sound finding at all and stays word for word; a
    # speakability finding is still only a stored warning (12:52 step 4).
    engram_t1 = T1.replace("The answer is a lookup table", "DeepSeek's Engram is a lookup table")
    harness = Harness({**BASE_RESPONDERS, "rewrite": engram_t1, "split": split_answer(9)})
    harness.install()
    try:
        payload = asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "a"},
                ledger=LEDGER,
                models_cfg=models(),
            )
        )
    finally:
        harness.uninstall()
    # The model repair for sound/speakability is gone (12:52 step 4): the
    # finding is stored as a warning and the words stay.
    assert not any("repair" in role for role, _ in harness.calls)
    spoken = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert "Engram" in spoken
    assert not any(
        "mishear" in warning or "collides" in warning for warning in payload["quality"]["warnings"]
    )


def test_a_bare_pair_that_survives_to_the_end_warns_but_stays_spoken(monkeypatch):
    # 2026-12-19: the ban is gone; a bare pair the one rewrite did not fix
    # is stored as a warning and never refuses or repairs the text
    # (orchestrator 09:10: no pronunciation finding ends in "no script").
    monkeypatch.setattr("random.shuffle", lambda items: None)
    pair_text = (
        "Draft two speaks about the rows in its own second words. "
        "Both Engram and n-gram store patterns at every layer."
    )
    harness = Harness(
        {
            **BASE_RESPONDERS,
            "check": CHECK_CLEAN,
            "draft_draft-2": pair_text,
            "rewrite": pair_text,
        }
    )
    harness.install()
    try:
        payload = asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "a"},
                ledger=LEDGER,
                models_cfg=models(),
            )
        )
    finally:
        harness.uninstall()
    # The pair fault joined the clean check, so draft 2 rewrote once; the
    # rewrite kept the bare pair, so it survives as a stored warning.
    assert len(harness.prompts_for("rewrite")) == 1
    spoken = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert "Both Engram and n-gram" in spoken
    assert any("near-homophone pair collides" in w for w in payload["quality"]["warnings"])


# ------------------------------------------- 11:52/12:52: commitment, divide

COMMITMENT = "After this video the viewer understands why the table exists."


def test_split_commitment_is_kept_apart_from_the_spoken_script(monkeypatch):
    monkeypatch.setattr("random.shuffle", lambda items: None)
    draft2 = COMMITMENT + "\n\n" + T1
    payload = run_write(responders={"draft_draft-2": draft2})
    assert payload["one_idea"] == COMMITMENT
    spoken = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert "After this video the viewer understands why" not in spoken


def test_split_commitment_without_a_commitment_line_leaves_the_idea_empty():
    idea, spoken = split_commitment(T1)
    assert idea == ""
    assert spoken == T1


def test_a_commitment_only_draft_is_a_failure_not_script():
    payload = run_write(responders={"draft_draft-1": COMMITMENT})
    assert len(payload["drafts"]) == 4  # the other four survive
    assert any("commitment" in failure for failure in payload["draft_failures"])
    final = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert "After this video" not in final


def test_spoken_answer_helpers_treat_a_commitment_only_line_as_failure():
    idea, rest = split_commitment(COMMITMENT)
    assert idea == COMMITMENT
    assert rest == ""  # never the commitment as script
    with pytest.raises(RuntimeError):
        _spoken_answer(COMMITMENT)
    assert _spoken_answer(COMMITMENT + "\n\nReal words.") == "Real words."


def test_every_spoken_path_never_speaks_the_commitment_line():
    # A scripted model that answers with the commitment line on every spoken
    # path (drafts, the rewrite, and the replacement call): the final spoken
    # text must not contain it (the guard strips it or keeps the old words).
    spoken = COMMITMENT + "\n\n" + T1
    overrides: dict[str, object] = {
        role: spoken for role in [f"draft_draft-{index}" for index in range(1, 6)] + ["rewrite"]
    }
    old = T1_SENTENCES[0]
    overrides["pick"] = {"choice": 1, "still_false": [old]}
    overrides["replace_false"] = {
        "replacements": [{"old_sentence": old, "new_sentence": COMMITMENT}]
    }
    payload = run_write(responders=overrides)
    final = " ".join(line["text"] for line in payload["screen"]["lines"])
    assert "After this video" not in final
    # The replacement never entered: the old sentence is still there.
    assert old in final


def test_divided_writer_gets_its_idea_its_facts_and_the_others_as_also_true():
    harness = Harness({**BASE_RESPONDERS})
    harness.install()
    try:
        asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "my angle"},
                ledger=LEDGER,
                models_cfg=models(),
                owner_words="Why?",
                idea="the table saves the early layers from rebuilding a name",
                fact_ids=["cnext"],
                other_ideas=["idea of video one", "idea of video two"],
            )
        )
    finally:
        harness.uninstall()
    prompt = harness.prompts_for("draft_draft-1")[0]
    assert "This video's one idea: the table saves the early layers" in prompt
    assert "[cnext]" in prompt  # its own facts
    # 12:52 step 1: ALL other facts ride along as "also true, only if you
    # need it" — too few facts made the writer invent.
    assert "Also true, only if you need it" in prompt
    assert "[c24]" in prompt
    assert "do not mention them" in prompt
    assert "idea of video one" in prompt
    assert "After this video the viewer understands why" not in prompt


def test_divided_note_lists_the_other_facts_as_also_true():
    note = build_divided_note(
        owner_words="Why?",
        idea="one idea",
        facts=[("f1", "A fact.")],
        other_facts=[("f2", "Another fact.")],
        other_ideas=["other idea"],
    )
    assert "This video's one idea: one idea" in note
    assert "[f1] A fact." in note
    assert "Also true, only if you need it" in note
    assert "[f2] Another fact." in note
    assert "other idea" in note
    assert "After this video" not in note


def test_the_also_true_block_leaves_out_the_other_videos_facts():
    """13:42 point 3: the writer's "also true, only if you need it" block
    leaves out the facts that belong to another video of the division; the
    check and the pick still see all facts."""
    harness = Harness({**BASE_RESPONDERS})
    harness.install()
    try:
        asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "my angle"},
                ledger=LEDGER,
                models_cfg=models(),
                owner_words="Why?",
                idea="the table saves the early layers from rebuilding a name",
                fact_ids=["cnext"],
                other_fact_ids=["c24", "cgate"],
            )
        )
    finally:
        harness.uninstall()
    prompt = harness.prompts_for("draft_draft-1")[0]
    assert "[cnext]" in prompt  # its own facts
    # c24 and cgate belong to another video: not in the also-true block.
    assert "[c24]" not in prompt
    assert "[cgate]" not in prompt
    # Unassigned facts still ride along as "also true".
    assert "[cwindow]" in prompt
    # The check still sees ALL facts, including another video's facts.
    check_prompts = harness.prompts_for("check")
    assert check_prompts
    assert "[c24]" in check_prompts[0]
    assert "Checked facts (all of them)" in check_prompts[0]


def test_the_told_elsewhere_note_says_do_not_mention_the_other_videos():
    # A video never speaks of the other videos or of itself (12:25 fault 1).
    divided = build_divided_note(
        owner_words="Why?", idea="idea", facts=[("f1", "A.")], other_ideas=["B"]
    )
    assert "do not mention them" in divided
    standalone = build_note(
        owner_words="Why?", facts=[("f1", "A.")], angle="a", sibling_videos=["B"]
    )
    assert "do not mention them" in standalone


def test_divide_project_returns_five_divisions_and_one_pick():
    """13:42 point 2: five divisions in parallel, then one pick that also
    sees each division's questions; the code checks the questions for shape."""
    answer = {
        "questions": [
            {"question": "Why look something up?", "video": 1},
            {"question": "Do the two models do it the same way?", "video": 2},
        ],
        "items": [
            {
                "title": "The lookup table",
                "idea": "idea one",
                "claim_ids": ["cnext"],
                "owner_question": "Why look something up?",
            },
            {
                "title": "Why the gate is there",
                "idea": "idea two",
                "claim_ids": ["c24"],
                "owner_question": "Do the two models do it the same way?",
            },
        ],
    }
    harness = Harness({"divide": answer, "divide_pick": {"choice": 1, "reason": "best fit"}})
    harness.install()
    try:
        plan, _usage = asyncio.run(
            divide_project(
                owner_words="Why? Do they do it the same way?",
                facts=[("cnext", "fact"), ("c24", "fact")],
                angles=["angle one", "angle two"],
                models_cfg=models(),
                model_name="qwen",
            )
        )
    finally:
        harness.uninstall()
    assert len(harness.roles("divide")) == 5  # five in parallel
    assert len(harness.roles("divide_pick")) == 1  # one pick
    assert len(plan.items) == 2
    assert plan.items[0].title == "The lookup table"
    assert plan.items[0].idea == "idea one"
    assert plan.items[1].title == "Why the gate is there"
    assert plan.items[1].claim_ids == ["c24"]
    # 13:42 point 1: the owner's questions come first, each with its video.
    assert [q.question for q in plan.questions] == [
        "Why look something up?",
        "Do the two models do it the same way?",
    ]
    assert [q.video for q in plan.questions] == [1, 2]
    # The pick prompt lists every division's questions (point 2).
    pick_prompt = harness.prompts_for("divide_pick")[0]
    assert "Division 1" in pick_prompt
    assert "Questions:" in pick_prompt
    assert "Why look something up? -> video 1" in pick_prompt


def test_divide_project_without_two_divisions_is_a_structural_failure():
    # Only structural refusals: when fewer than two divisions come back there
    # is no usable answer at all.
    harness = Harness({"divide": RuntimeError("backend down"), "divide_pick": {"choice": 1}})
    harness.install()
    try:
        with pytest.raises(DraftFailed, match="divisions"):
            asyncio.run(
                divide_project(
                    owner_words="Why?",
                    facts=[("cnext", "fact")],
                    angles=["angle one"],
                    models_cfg=models(),
                    model_name="qwen",
                )
            )
    finally:
        harness.uninstall()


def test_divide_project_a_failed_pick_keeps_the_first_division():
    answer = {
        "questions": [{"question": "Why?", "video": 1}],
        "items": [
            {
                "title": "The table",
                "idea": "idea one",
                "claim_ids": ["cnext"],
                "owner_question": "Why?",
            }
        ],
    }
    harness = Harness({"divide": answer, "divide_pick": RuntimeError("pick down")})
    harness.install()
    try:
        plan, _usage = asyncio.run(
            divide_project(
                owner_words="Why?",
                facts=[("cnext", "fact")],
                angles=["angle one"],
                models_cfg=models(),
                model_name="qwen",
            )
        )
    finally:
        harness.uninstall()
    assert plan.items[0].title == "The table"
    assert len(harness.roles("divide")) == 5


def test_divide_project_retries_no_style_only_shape():
    """13:42 point 2: no ModelRetry for style, only for shape. A division
    whose title is empty is one of the five the pick judges, not a retry;
    a division whose questions point at no video is dropped."""
    style_ok = {
        "questions": [{"question": "Why?", "video": 1}],
        "items": [
            {"title": "", "idea": "idea one", "claim_ids": ["cnext"], "owner_question": "Why?"}
        ],
    }
    harness = Harness({"divide": style_ok, "divide_pick": {"choice": 1, "reason": "only one"}})
    harness.install()
    try:
        plan, _usage = asyncio.run(
            divide_project(
                owner_words="Why?",
                facts=[("cnext", "fact")],
                angles=["angle one"],
                models_cfg=models(),
                model_name="qwen",
            )
        )
    finally:
        harness.uninstall()
    assert plan.items[0].title == ""  # an empty title is not a refusal
    assert len(harness.roles("divide")) == 5  # no shape retry burned


def test_divide_project_drops_a_division_whose_questions_point_nowhere():
    # Shape: every question must point at a video that exists.
    bad = {
        "questions": [{"question": "Why?", "video": 9}],
        "items": [
            {
                "title": "The table",
                "idea": "idea one",
                "claim_ids": ["cnext"],
                "owner_question": "Why?",
            }
        ],
    }
    harness = Harness({"divide": bad, "divide_pick": {"choice": 1, "reason": "only one"}})
    harness.install()
    try:
        with pytest.raises(DraftFailed, match="divisions"):
            asyncio.run(
                divide_project(
                    owner_words="Why?",
                    facts=[("cnext", "fact")],
                    angles=["angle one"],
                    models_cfg=models(),
                    model_name="qwen",
                )
            )
    finally:
        harness.uninstall()


# ------------------------------------------------------- 14:15: numbers, comparison


def test_ungrounded_numbers_lists_numbers_in_no_fact():
    # 14:15 point 1: digits and number words (also "four or five") that stand
    # in no fact; grounded numbers, quoted examples and "one" are left out.
    facts = [("f1", "The tables take about 200 GB. Only 24 rows per layer are read.")]
    text = (
        "One video is one idea. "
        "It reads three tokens and four or five layers. "
        "The table is 200 gigabytes and 24 rows are read. "
        'Say "New" and "York" — that is two tokens.'
    )
    listed = ungrounded_numbers(text, facts)
    assert "three" in listed
    assert "four or five" in listed
    assert "200" not in listed  # grounded by the fact's 200
    assert "24" not in listed  # grounded by the fact's 24
    assert "two" not in listed  # the text counts its own two quoted words
    assert "one" not in listed  # "one" is a pronoun in speech


def test_ungrounded_numbers_keeps_a_range_whose_ends_are_all_in_a_fact():
    facts = [("f1", "The key is the current token with the one, two or three before it.")]
    assert ungrounded_numbers("It reads two or three tokens.", facts) == []


def test_the_check_gets_the_number_hint():
    # The hint rides into the ONE check that exists; it is never a refusal.
    harness = Harness({**BASE_RESPONDERS})
    harness.install()
    try:
        asyncio.run(
            run_check(
                note="note",
                text="It reads three tokens and four or five layers.",
                models_cfg=models(),
                model_name="qwen",
                all_facts=[("f1", "Early layers spend their work on rebuilding fixed things.")],
            )
        )
    finally:
        harness.uninstall()
    prompt = harness.prompts_for("check")[0]
    assert "These numbers are in no fact" in prompt
    assert "three" in prompt
    assert "four or five" in prompt


def test_the_check_asks_about_ungrounded_comparisons_and_moved_facts():
    # 14:15 point 2 and 3: a comparison of size, speed or price the facts do
    # not make, and a fact moved to a place it does not give (the example is
    # on another subject).
    assert "comparison of size, speed or price" in CHECK_PROMPT
    assert "postmark" in CHECK_PROMPT
    assert "counter" in CHECK_PROMPT


def test_the_comparison_video_gets_its_one_line():
    # 14:15 point 3: when the division marks a video as THE comparison, the
    # note says in one sentence how to tell it without inventing a trade-off.
    note = build_divided_note(owner_words="Why?", idea="i", facts=[("f1", "A.")], comparison=True)
    assert "This video is the comparison" in note
    assert "tell what is the same and what differs" in note
    assert "only if a fact says so" in note
    plain = build_divided_note(owner_words="Why?", idea="i", facts=[("f1", "A.")])
    assert "the comparison" not in plain


def test_marks_comparison_reads_the_division_questions():
    questions = [
        {"question": "Why look something up?", "video": 1},
        {"question": "Do the two models do it the same way or not?", "video": 2},
    ]
    assert marks_comparison(questions, 0) is False
    assert marks_comparison(questions, 1) is True
    assert marks_comparison([], 0) is False
    assert marks_comparison([{"question": "Why?", "video": 1}], 0) is False


def test_check_sees_both_sides_when_a_sentence_says_both():
    harness = Harness({**BASE_RESPONDERS})
    harness.install()
    try:
        asyncio.run(
            run_check(
                note="note",
                text="The gate sits at the second layer in both DeepSeek and Qwen.",
                models_cfg=models(),
                model_name="qwen",
                all_facts=[("f1", "DeepSeek uses two layers."), ("f2", "Qwen uses one.")],
            )
        )
    finally:
        harness.uninstall()
    prompt = harness.prompts_for("check")[0]
    assert "facts of both sides" in prompt
    assert "DeepSeek uses two layers." in prompt


def test_write_script_passes_sibling_videos_into_the_note():
    harness = Harness({**BASE_RESPONDERS})
    harness.install()
    try:
        asyncio.run(
            write_script(
                title="t",
                goal="g",
                mental_object={},
                treatment={"angle": "my angle"},
                ledger=LEDGER,
                models_cfg=models(),
                owner_words="Why?",
                sibling_videos=["Video one — its idea", "Video two — its idea"],
            )
        )
    finally:
        harness.uninstall()
    draft_prompts = harness.prompts_for("draft_draft-1")
    assert "do not tell them here" in draft_prompts[0]
    assert "Video one — its idea" in draft_prompts[0]
    assert "Video two — its idea" in draft_prompts[0]


def test_owner_words_default_to_the_goal():
    payload = run_write()
    assert "Explain lookup tables." in payload["note"]
    assert "Angle for this video: the model works out again who New York City is" in payload["note"]


# ------------------------------------------------------- the set check (10:30)


def test_set_check_flags_a_swappable_pair_and_names_the_weaker():
    records = [
        SetScriptRecord(label="video-a", one_idea="idea a", spoken_text=T1),
        SetScriptRecord(label="video-b", one_idea="idea b", spoken_text=T1),
    ]
    answer = {
        "findings": [{"labels": ["video-a", "video-b"], "weaker": "video-b", "reason": "same idea"}]
    }
    harness = Harness({"set_check": answer})
    harness.install()
    try:
        findings, _usages = asyncio.run(
            check_script_set(records=records, models_cfg=models(), model_name="qwen")
        )
    finally:
        harness.uninstall()
    assert len(findings) == 1
    assert findings[0].weaker == "video-b"
    assert set(findings[0].labels) == {"video-a", "video-b"}


def test_set_check_drops_a_finding_that_names_unknown_labels():
    records = [
        SetScriptRecord(label="video-a", one_idea="idea a", spoken_text=T1),
        SetScriptRecord(label="video-b", one_idea="idea b", spoken_text=T1),
    ]
    answer = {"findings": [{"labels": ["video-a", "video-z"], "weaker": "video-z"}]}
    harness = Harness({"set_check": answer})
    harness.install()
    try:
        findings, _usages = asyncio.run(
            check_script_set(records=records, models_cfg=models(), model_name="qwen")
        )
    finally:
        harness.uninstall()
    assert findings == []


def test_repick_is_a_pick_among_the_other_finished_drafts_not_a_rewrite():
    # 12:52 step 7: the weaker video gets at most one new pick from its OTHER
    # finished drafts, with the sibling's text as already told.
    alternative = "A different finished draft that speaks of the window instead."
    harness = Harness({"set_repick": {"choice": 2, "still_false": []}})
    harness.install()
    try:
        label, reason, _usage = asyncio.run(
            repick_from_finished_drafts(
                one_idea="idea b",
                already_told=T1,
                alternatives=[("draft-1", T1), ("draft-2", alternative)],
                models_cfg=models(),
                model_name="qwen",
            )
        )
    finally:
        harness.uninstall()
    assert label == "draft-2"
    prompt = harness.prompts_for("set_repick")[0]
    assert "already tells this" in prompt
    assert T1 in prompt
    assert alternative in prompt
    assert reason == "Re-pick chose draft-2."


def test_repick_with_one_alternative_keeps_it_without_a_call():
    harness = Harness({"set_repick": {"choice": 1, "still_false": []}})
    harness.install()
    try:
        label, reason, _usage = asyncio.run(
            repick_from_finished_drafts(
                one_idea="idea b",
                already_told=T1,
                alternatives=[("draft-1", T1)],
                models_cfg=models(),
                model_name="qwen",
            )
        )
    finally:
        harness.uninstall()
    assert label == "draft-1"
    assert "No other finished draft" in reason
    assert harness.calls == []


# ------------------------------------------------------- revise (09:35/12:52)


def test_revise_script_words_changes_only_what_the_remark_asks():
    screen = ScreenScript.model_validate(fixture_screen())
    old = T1_SENTENCES[3]
    harness = Harness(
        {
            **BASE_RESPONDERS,
            "revise_words": {"replacements": [{"old_sentence": old, "new_sentence": ""}]},
            "split": split_answer(8),
        }
    )
    harness.install()
    try:
        result = asyncio.run(
            revise_script_words(
                screen=screen,
                requests=[{"quote": "leave out the part about the rows one lookup reads"}],
                ledger=LEDGER,
                models_cfg=models(),
            )
        )
    finally:
        harness.uninstall()
    prompts = harness.prompts_for("revise_words")
    assert len(prompts) == 1
    assert "leave out the part about the rows one lookup reads" in prompts[0]
    assert "Change no other word" in prompts[0]
    spoken = " ".join(line["text"] for line in result["screen"]["lines"])
    assert old not in spoken
    assert "New York City" in spoken  # the rest of the text is untouched


def test_revise_words_commitment_only_replacement_keeps_the_previous_text():
    screen = ScreenScript.model_validate(fixture_screen())
    harness = Harness(
        {
            **BASE_RESPONDERS,
            "revise_words": {
                "replacements": [{"old_sentence": T1_SENTENCES[0], "new_sentence": COMMITMENT}]
            },
            "split": split_answer(9),
        }
    )
    harness.install()
    try:
        result = asyncio.run(
            revise_script_words(
                screen=screen,
                requests=[{"quote": "leave out the part about memory"}],
                ledger=LEDGER,
                models_cfg=models(),
            )
        )
    finally:
        harness.uninstall()
    spoken = " ".join(line["text"] for line in result["screen"]["lines"])
    assert "After this video" not in spoken
    assert T1_SENTENCES[0] in spoken  # the previous text is kept


# ------------------------------------------------------------- database tests


def test_apply_candidate_titles_stores_the_title_where_the_app_reads_it(database_url):
    """The division's title lands in candidate.title (12:38 fault 1).

    Division items are positional (one per video, in angle order), so each
    item titles the project's candidate at that position - read from the
    stored rows, never a recomputed id (a second research round adds its own
    candidates with run-scoped ids; tests/production_creative/
    test_round_two_titles.py and tests/director/test_round_two_candidates.py
    cover that)."""
    import uuid

    from sqlalchemy import text

    from studio.director.db import get_sync_engine, utcnow
    from studio.production.creative.scripting.owner import apply_candidate_titles

    from .helpers import seed_base

    seeded = seed_base(database_url)
    project_id = uuid.UUID(seeded["project_id"])
    first_id = uuid.UUID(seeded["candidate_id"])
    second_id = uuid.uuid4()
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position, created_at, "
                "updated_at) VALUES (:id, :pid, :title, :idea, :pos, :now, :now)"
            ),
            {
                "id": second_id,
                "pid": project_id,
                "title": "Old title",
                "idea": "idea",
                "pos": 1,
                "now": utcnow(),
            },
        )
    apply_candidate_titles(
        database_url,
        project_id,
        {"items": [{"title": "The table beside the stack"}, {"title": "The conveyor"}]},
    )
    with eng.begin() as conn:
        rows = dict(
            conn.execute(
                text("SELECT id, title FROM candidate WHERE project_id = :pid"),
                {"pid": project_id},
            ).all()
        )
    assert rows[first_id] == "The table beside the stack"
    assert rows[second_id] == "The conveyor"


def test_load_sibling_videos_lists_the_other_candidates(database_url):
    """The other videos of the project are already candidates (10:30)."""
    import uuid

    from sqlalchemy import text

    from studio.director.db import get_sync_engine, utcnow
    from studio.production.creative.scripting.owner import load_sibling_videos

    from .helpers import seed_base

    seeded = seed_base(database_url)
    project_id = uuid.UUID(seeded["project_id"])
    first = uuid.UUID(seeded["candidate_id"])
    second = uuid.uuid4()
    eng = get_sync_engine(database_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO candidate (id, project_id, title, idea, position, created_at, "
                "updated_at) VALUES (:id, :pid, :title, :idea, :pos, :now, :now)"
            ),
            {
                "id": second,
                "pid": project_id,
                "title": "The open-book exam",
                "idea": "What you remember against what is there.",
                "pos": 1,
                "now": utcnow(),
            },
        )
    siblings = load_sibling_videos(database_url, project_id, first)
    assert siblings == ["The open-book exam — What you remember against what is there."]
    # Excluding the second candidate leaves the first one.
    other_way = load_sibling_videos(database_url, project_id, second)
    assert other_way == ["Stack with side tables — Mental model: vertical stack with side tables."]


def test_two_videos_that_start_together_use_one_division(database_url):
    """Both made a division; the first stored one counts for both."""
    import uuid

    from studio.production.creative.scripting import load_division, save_division

    from .helpers import seed_base

    project_id = uuid.UUID(seed_base(database_url)["project_id"])
    first = {"items": [{"idea": "first"}]}
    late = {"items": [{"idea": "late"}]}
    assert save_division(database_url, project_id, first) == first
    assert save_division(database_url, project_id, late) == first
    assert load_division(database_url, project_id) == first


# ------------------------------------------------------------- whole step test


def test_whole_script_step_uses_the_new_writer(database_url, tmp_path, dbos_schema, monkeypatch):
    """The produce workflow's script step, scripted end to end (09:35/12:52):
    the step calls write_script with the owner's words, and the payload it
    stores has a real screen."""
    import json
    import uuid

    from studio.production.creative import workflows_produce as wp

    monkeypatch.setattr(wp, "workdir_for", lambda revision_id: tmp_path / revision_id)
    monkeypatch.setattr(wp, "transition_revision", lambda *args, **kwargs: None)
    monkeypatch.setattr(wp, "save_creative_artifact", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        wp,
        "load_owner_words",
        lambda *args, **kwargs: "Why look something up? Goal: explain lookup tables.",
    )
    monkeypatch.setattr(
        wp,
        "load_sibling_videos",
        lambda *args, **kwargs: ["The open-book exam — memory against what"],
    )
    harness = Harness(BASE_RESPONDERS)
    harness.install()
    try:
        revision_id = str(uuid.uuid4())
        start = json.dumps(
            {
                "input": {
                    "project_id": str(uuid.uuid4()),
                    "candidate_id": str(uuid.uuid4()),
                    "project_title": "Lookup tables",
                    "project_goal": "Explain lookup tables.",
                    "mental_object": {"object": "row card"},
                    "treatment": {"angle": "the model works out again who New York City is"},
                    "claims": LEDGER,
                }
            }
        )
        result = json.loads(asyncio.run(wp.step_script_write(revision_id, start, None)))
        assert result["screen"]["lines"]
        assert any(role.startswith("scripting_draft") for role, _ in harness.calls)
        assert any(role.endswith("pick") for role, _ in harness.calls)
        # The other videos of the project are told elsewhere, not here (10:30).
        draft_prompts = harness.prompts_for("draft_draft-1")
        assert "do not tell them here" in draft_prompts[0]
        assert "The open-book exam — memory against what" in draft_prompts[0]
        checkpoint = json.loads(
            (tmp_path / revision_id / "checkpoints" / "script.json").read_text()
        )
        assert checkpoint["screen"]["lines"]
        assert checkpoint["critique"]
        assert checkpoint["usages"]
    finally:
        harness.uninstall()


def test_whole_script_step_uses_the_division_ideas_not_the_angles(
    database_url, tmp_path, dbos_schema, monkeypatch
):
    """13:42 point 3: "told elsewhere" are the IDEAS OF THE OTHER ITEMS OF THE
    DIVISION (not the old angles); the angle drops out of the writer's note;
    the "also true" block leaves out the other videos' facts."""
    import json
    import uuid

    from studio.production.creative import workflows_produce as wp

    monkeypatch.setattr(wp, "workdir_for", lambda revision_id: tmp_path / revision_id)
    monkeypatch.setattr(wp, "transition_revision", lambda *args, **kwargs: None)
    monkeypatch.setattr(wp, "save_creative_artifact", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        wp,
        "load_owner_words",
        lambda *args, **kwargs: "Why look something up? Do the two models do it the same way?",
    )
    monkeypatch.setattr(
        wp, "load_project_angles", lambda *args, **kwargs: ["angle one", "angle two"]
    )
    monkeypatch.setattr(wp, "load_division", lambda *args, **kwargs: None)
    monkeypatch.setattr(wp, "load_candidate_index", lambda *args, **kwargs: 0)
    monkeypatch.setattr(wp, "apply_candidate_titles", lambda *args, **kwargs: None)
    monkeypatch.setattr(wp, "save_division", lambda _url, _pid, plan: plan)
    division = {
        "questions": [{"question": "Do the two models do it the same way?", "video": 2}],
        "items": [
            {
                "title": "The table that saves layers",
                "idea": "the table saves the early layers from rebuilding a fixed phrase",
                "claim_ids": ["cnext"],
                "owner_question": "Why look something up?",
            },
            {
                "title": "Same words, different places",
                "idea": "DeepSeek places its tables at two fixed layers, Qwen near the bottom",
                "claim_ids": ["c24", "cdeep", "cqwen"],
                "owner_question": "Do the two models do it the same way?",
            },
        ],
    }
    responders = {
        **BASE_RESPONDERS,
        "divide": division,
        "divide_pick": {"choice": 1, "reason": "every question answered"},
    }
    harness = Harness(responders)
    harness.install()
    try:
        revision_id = str(uuid.uuid4())
        start = json.dumps(
            {
                "input": {
                    "project_id": str(uuid.uuid4()),
                    "candidate_id": str(uuid.uuid4()),
                    "project_title": "Lookup tables",
                    "project_goal": "Explain lookup tables.",
                    "mental_object": {"object": "row card"},
                    "treatment": {"angle": "the model works out again who New York City is"},
                    "claims": LEDGER,
                }
            }
        )
        result = json.loads(asyncio.run(wp.step_script_write(revision_id, start, None)))
        assert result["screen"]["lines"]
        prompt = harness.prompts_for("draft_draft-1")[0]
        # Its own idea, assigned by the division.
        assert "This video's one idea: the table saves the early layers" in prompt
        # The OTHER ITEMS' IDEAS are told elsewhere — not the angles.
        assert "DeepSeek places its tables at two fixed layers" in prompt
        assert "angle one" not in prompt
        assert "angle two" not in prompt
        assert "the model works out again who New York City is" not in prompt
        # The other videos' facts are out of the also-true block.
        assert "[c24]" not in prompt
        assert "[cdeep]" not in prompt
        assert "[cwindow]" in prompt  # unassigned facts still ride along
        # This candidate's video is not the comparison (the comparison
        # question is mapped to video 2): no comparison line in the note.
        assert "This video is the comparison" not in prompt
    finally:
        harness.uninstall()


def test_whole_script_step_gives_the_comparison_video_its_line(
    database_url, tmp_path, dbos_schema, monkeypatch
):
    """14:15 point 3, positive path: the candidate whose video the division
    maps the comparison question to gets the comparison line in its note."""
    import json
    import uuid

    from studio.production.creative import workflows_produce as wp

    monkeypatch.setattr(wp, "workdir_for", lambda revision_id: tmp_path / revision_id)
    monkeypatch.setattr(wp, "transition_revision", lambda *args, **kwargs: None)
    monkeypatch.setattr(wp, "save_creative_artifact", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        wp,
        "load_owner_words",
        lambda *args, **kwargs: "Why look something up? Do the two models do it the same way?",
    )
    monkeypatch.setattr(
        wp, "load_project_angles", lambda *args, **kwargs: ["angle one", "angle two"]
    )
    monkeypatch.setattr(wp, "load_division", lambda *args, **kwargs: None)
    monkeypatch.setattr(wp, "load_candidate_index", lambda *args, **kwargs: 1)
    monkeypatch.setattr(wp, "apply_candidate_titles", lambda *args, **kwargs: None)
    monkeypatch.setattr(wp, "save_division", lambda _url, _pid, plan: plan)
    division = {
        "questions": [{"question": "Do the two models do it the same way?", "video": 2}],
        "items": [
            {
                "title": "The table that saves layers",
                "idea": "the table saves the early layers from rebuilding a fixed phrase",
                "claim_ids": ["cnext"],
                "owner_question": "Why look something up?",
            },
            {
                "title": "Same words, different places",
                "idea": "DeepSeek places its tables at two fixed layers, Qwen near the bottom",
                "claim_ids": ["c24", "cdeep", "cqwen"],
                "owner_question": "Do the two models do it the same way?",
            },
        ],
    }
    responders = {
        **BASE_RESPONDERS,
        "divide": division,
        "divide_pick": {"choice": 1, "reason": "every question answered"},
    }
    harness = Harness(responders)
    harness.install()
    try:
        revision_id = str(uuid.uuid4())
        start = json.dumps(
            {
                "input": {
                    "project_id": str(uuid.uuid4()),
                    "candidate_id": str(uuid.uuid4()),
                    "project_title": "Lookup tables",
                    "project_goal": "Explain lookup tables.",
                    "mental_object": {"object": "row card"},
                    "treatment": {"angle": "the model works out again who New York City is"},
                    "claims": LEDGER,
                }
            }
        )
        result = json.loads(asyncio.run(wp.step_script_write(revision_id, start, None)))
        assert result["screen"]["lines"]
        prompt = harness.prompts_for("draft_draft-1")[0]
        # Candidate index 1: this video IS the comparison.
        assert "This video is the comparison" in prompt
        assert "tell what is the same and what differs" in prompt
        assert "This video's one idea: DeepSeek places its tables" in prompt
    finally:
        harness.uninstall()


# ------------------------------------------------------- refusals and warnings


def test_only_two_structural_refusals_exist():
    # (1) No usable model answer at all: every draft fails.
    with pytest.raises(DraftFailed, match="no draft"):
        run_write(
            responders={
                f"draft_draft-{index}": RuntimeError("backend down") for index in range(1, 6)
            }
        )
    # (2) A finished text with no words has no line to support (12:52 kept
    # the refusal as a safety net; a line without a claim is normal).
    harness = Harness(BASE_RESPONDERS)
    harness.install()
    try:
        with pytest.raises(DraftFailed, match="no line has any claim"):
            asyncio.run(
                split_text(
                    lines=[],
                    title="t",
                    ledger=LEDGER,
                    models_cfg=models(),
                    model_name="qwen",
                )
            )
    finally:
        harness.uninstall()
    # A failed check is a warning, never a refusal: the drafts stay.
    payload = run_write(responders={"check": RuntimeError("checker down")})
    assert payload["screen"]["lines"]
    assert any("did not complete" in warning for warning in payload["quality"]["warnings"])


def test_form_errors_are_warnings_not_refusals():
    payload = run_write(
        responders={
            "rewrite": "A lookup table reads the rows the last tokens hash to. "
            + " ".join(T1_SENTENCES[1:]),
            "split": split_answer(9),
        }
    )
    assert payload["screen"]["lines"]  # a finished script still exists
    assert payload["quality"]["form_passed"] is True
    assert any("first line must open" in warning for warning in payload["quality"]["warnings"])
    assert not any("write exactly one sentence" in w for w in payload["quality"]["warnings"])


def test_form_error_buckets_delete_old_method_line_warnings():
    errors = [
        "line 'l1': write exactly one sentence on this line (one terminal . ? or !); found 2",
        "the script has 18 lines; write 8 to 10 lines (at most 12),",
        "line 'l3' has 30 words; keep lines 14 to 22 words ",
        "the first line must open with the question or a surprising concrete fact",
    ]
    deleted, warnings = form_error_buckets(errors)
    assert len(deleted) == 3  # the old-method line warnings are deleted (09:20)
    assert warnings == [errors[3]]


def test_every_form_message_is_a_repair_or_a_warning_never_a_refusal():
    """Orchestrator 09:10: walk every message of validate_quality and
    validate_screen_script; each is a code repair, a model repair or a
    warning. The only two refusals are structural (no usable answer, no
    words at all) and are tested separately."""
    base = fixture_screen()

    def mutate(change):
        screen = ScreenScript.model_validate({**base, **change})
        return validate_quality(screen, LEDGER)

    scenarios: list[dict] = [
        {"lines": [{**base["lines"][0], "scene_id": "nope"}] + base["lines"][1:]},  # bad scene ref
        {
            "lines": [{**base["lines"][0], "claim_ids": ["unknown"]}] + base["lines"][1:]
        },  # bad claim
        {
            "lines": [
                {**base["lines"][0], "text": base["lines"][0]["text"] + " It reads 999 rows."}
            ]
            + base["lines"][1:]
        },  # uncited number
        {
            "lines": [
                {
                    **base["lines"][0],
                    "text": base["lines"][0]["text"] + " It reads 384,006,168 rows.",
                }
            ]
            + base["lines"][1:]
        },  # raw number
        {
            "lines": [
                {
                    **base["lines"][0],
                    "text": base["lines"][0]["text"] + " DeepSeek-V4.1-Flash is new.",
                }
            ]
            + base["lines"][1:]
        },  # version
        {
            "lines": [{**base["lines"][0], "text": base["lines"][0]["text"] + " The token ids."}]
            + base["lines"][1:]
        },  # IDs
        {
            "lines": [
                {**base["lines"][0], "text": base["lines"][0]["text"] + " About 51 billion rows."}
            ]
            + base["lines"][1:]
        },  # scale word
        {
            "lines": [{**base["lines"][0], "text": base["lines"][0]["text"] + " 40 percent more."}]
            + base["lines"][1:]
        },  # percent
        {
            "lines": [
                {
                    **base["lines"][0],
                    "text": base["lines"][0]["text"] + " DeepSeek injects here.",
                }
            ]
            + base["lines"][1:]
        },  # injects
        {
            "lines": [
                {
                    **base["lines"][0],
                    "text": base["lines"][0]["text"] + " Second sentence on the same line.",
                }
            ]
            + base["lines"][1:]
        },  # two sentences
        {"lines": base["lines"][:1]},  # scenes without lines + few lines + short
        {
            "lines": [{"id": "only", "scene_id": "a", "text": "Hi there.", "claim_ids": ["cnext"]}]
        },  # greeting, hook, duration
        {"markers": [{"name": "m", "line_id": "gone", "phrase": "x"}]},  # marker line ref
        {"markers": [{"name": "m", "line_id": "s1", "phrase": "absent words"}]},  # marker phrase
    ]
    seen_classes: set[str] = set()
    seen_messages = 0
    for change in scenarios:
        for message in mutate(change):
            seen_messages += 1
            klass = classify_form_error(message)
            assert klass in ("code_repair", "model_repair", "warning"), message
            seen_classes.add(klass)
    # The retired sound rule too (2026-12-19): a screen that speaks Engram
    # or n-gram - bare or qualified - produces no gate message any more;
    # the pair rule repairs a bare pair upstream in the truth check and
    # never refuses (orchestrator 09:10). Each line keeps 10+ words.
    for text in (
        "The answer is Engram, a bank of rows read by the last few tokens.",
        "Both Engram and n-gram store patterns at every layer, one bank of rows each.",
        "DeepSeek's Engram reads an n-gram table, a bank of rows read by tokens.",
    ):
        screen = ScreenScript.model_validate(base)
        screen.lines[1].text = text
        assert validate_quality(screen, LEDGER) == []
    assert seen_messages >= 15
    assert seen_classes == {"code_repair", "model_repair", "warning"}
