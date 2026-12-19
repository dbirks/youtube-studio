"""The claim-scope deterministic pre-check (claim-scope task).

A sentence with a number whose cited claim records an exact subject must
name that subject (or a listed alias), or carry it with a pronoun from the
previous line, which names it; otherwise it is flagged. The live examples
from the fact-check2 report (2026-12-19): "Qwen activates only about six
billion parameters per token" attaches Qwen3.8-Flash-Next's numbers to Qwen
in general and must be flagged; the correctly scoped sentence passes; old
unscoped claims (no recorded subject) still load and are never flagged.
"""

from __future__ import annotations

from studio.production.creative.claims import (
    has_number,
    ledger_prompt,
    subject_aliases,
    text_mentions,
    validate_screen_script,
)
from studio.production.creative.schemas import ScreenScript

SUBJECT = "Qwen3.8-Flash-Next (arXiv:2608.30320v1)"

LEDGER_SCOPED = {
    "c6b": {
        "id": "c6b",
        "status": "sourced",
        "text": (
            "Qwen3.8-Flash-Next activates 6B parameters per token and holds "
            "51B n-gram parameters off the accelerator."
        ),
        "subject": SUBJECT,
        "unit": "parameters",
    },
}
LEDGER_UNSCOPED = {
    "crows": {
        "id": "crows",
        "status": "sourced",
        "text": "The table holds 24 rows and 8 heads.",
    },
}


def _screen(lines: list[tuple[str, str, list[str]]]) -> ScreenScript:
    return ScreenScript.model_validate(
        {
            "title": "T",
            "scenes": [{"id": "a", "title": "A", "showing": "x", "simplifies": "y"}],
            "lines": [
                {"id": lid, "scene_id": "a", "text": text, "claim_ids": cids}
                for lid, text, cids in lines
            ],
        }
    )


def test_scoped_number_without_the_subject_is_flagged():
    # The live error: Qwen3.8-Flash-Next's 6B/51B figures said of "Qwen".
    screen = _screen(
        [
            (
                "s1",
                "Qwen activates only about six billion parameters per token.",
                ["c6b"],
            ),
        ]
    )
    errors = validate_screen_script(screen, LEDGER_SCOPED)
    assert any("never names that subject" in e and SUBJECT in e for e in errors), errors


def test_correctly_scoped_sentence_passes():
    screen = _screen(
        [
            (
                "s1",
                "Qwen3.8-Flash-Next activates about six billion parameters per token.",
                ["c6b"],
            ),
        ]
    )
    errors = validate_screen_script(screen, LEDGER_SCOPED)
    assert not any("never names that subject" in e for e in errors), errors
    # Naming the cited claim's own subject version is allowed, not a
    # "long model-version string" fault.
    assert not any("long model-version string" in e for e in errors), errors


def test_pronoun_from_a_line_that_names_the_subject_passes():
    screen = _screen(
        [
            (
                "s1",
                "Qwen3.8-Flash-Next activates about six billion parameters per token.",
                ["c6b"],
            ),
            (
                "s2",
                "It holds another fifty-one billion parameters beside the backbone.",
                ["c6b"],
            ),
        ]
    )
    errors = validate_screen_script(screen, LEDGER_SCOPED)
    assert not any("never names that subject" in e for e in errors), errors


def test_pronoun_without_the_subject_in_the_previous_line_is_flagged():
    screen = _screen(
        [
            ("s1", "The table sits in host memory beside the accelerator.", ["c6b"]),
            (
                "s2",
                "It holds another fifty-one billion parameters beside the backbone.",
                ["c6b"],
            ),
        ]
    )
    errors = validate_screen_script(screen, LEDGER_SCOPED)
    assert any("never names that subject" in e and "s2" in e for e in errors), errors


def test_unscoped_old_claim_is_never_flagged():
    # Old claims without a recorded subject load as "unscoped": no scope rule.
    screen = _screen([("s1", "One lookup reads 24 rows from the table in host memory.", ["crows"])])
    errors = validate_screen_script(screen, LEDGER_UNSCOPED)
    assert not any("never names that subject" in e for e in errors), errors
    assert "subject: unscoped" in ledger_prompt(LEDGER_UNSCOPED)


def test_another_models_version_string_is_still_rejected():
    screen = _screen(
        [
            (
                "s1",
                "Qwen4-35B-A3B activates three billion parameters per token.",
                ["c6b"],
            ),
        ]
    )
    errors = validate_screen_script(screen, LEDGER_SCOPED)
    assert any("long model-version string" in e for e in errors), errors
    assert any("never names that subject" in e for e in errors), errors


def test_alias_without_parenthetical_and_spelled_variants_pass():
    ledger = {
        "ceng": {
            "id": "ceng",
            "status": "sourced",
            "text": "Engram reads 2 rows per token through hashed lookups.",
            "subject": "Engram (arXiv:2601.07372v2)",
            "unit": "row lookups",
        },
    }
    assert subject_aliases("Engram (arXiv:2601.07372v2)") == [
        "Engram (arXiv:2601.07372v2)",
        "Engram",
    ]
    # The bare alias matches; the arXiv identifier is not required in the line.
    assert text_mentions("Engram reads 2 rows per token.", "Engram")
    assert not text_mentions("Engram reads 2 rows per token.", "Engram (arXiv:2601.07372v2)")
    # Spaced instead of hyphenated, and the arXiv id is not required.
    screen = _screen([("s1", "Engram reads 2 rows per token.", ["ceng"])])
    errors = validate_screen_script(screen, ledger)
    assert not any("never names that subject" in e for e in errors), errors
    assert not any("long model-version string" in e for e in errors), errors


def test_number_words_count_as_numbers():
    assert has_number("six billion parameters")
    assert has_number("24 rows")
    assert has_number("fifty-one billion")
    assert not has_number("the table sits in memory")


def test_ledger_prompt_shows_subject_unit_and_unscoped():
    text = ledger_prompt({**LEDGER_SCOPED, **LEDGER_UNSCOPED})
    assert f"subject: {SUBJECT}; unit: parameters" in text
    assert "subject: unscoped (no recorded subject or unit)" in text
    # The scripted test parsers match the "- id:" lines only; the scope line
    # never disturbs them.
    assert "- id: c6b [sourced]" in text
