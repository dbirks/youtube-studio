"""Verification of expected spoken text against ASR transcripts."""

import pytest

from studio.voice.verify import verify

EXPECTED = "The model is small and fast."


def test_identical_text_is_ok():
    report = verify(EXPECTED, "The model is small and fast.")
    assert report.ok
    assert report.matched_tokens == report.expected_tokens


def test_omitted_word_detected_with_position():
    report = verify("The model is small.", "The model small.")
    assert not report.ok
    assert len(report.omitted) == 1
    omitted = report.omitted[0]
    assert omitted.expected_surface == "is"
    assert omitted.expected_index == 2  # position in normalized expected tokens
    assert omitted.asr_index is None


def test_added_word_detected_with_position():
    report = verify("The model is small.", "The model is very small.")
    assert not report.ok
    assert len(report.added) == 1
    added = report.added[0]
    assert added.asr_surface == "very"
    assert added.asr_index == 3
    assert added.expected_index is None


def test_substituted_word_detected_with_positions():
    report = verify("The model is small.", "The model is tiny.")
    assert not report.ok
    assert len(report.substituted) == 1
    sub = report.substituted[0]
    assert sub.expected_surface == "small."  # surface keeps punctuation
    assert sub.asr_surface == "tiny."
    assert sub.expected_index == sub.asr_index == 3


def test_omitted_and_added_together():
    report = verify("The model is small.", "The model is big and.")
    assert not report.ok
    # "small" substituted by "big"; "and" added.
    assert len(report.substituted) == 1
    assert report.substituted[0].expected_surface == "small."
    assert report.substituted[0].asr_surface == "big"
    assert [d.asr_surface for d in report.added] == ["and."]


def test_number_substitution_detected():
    report = verify("It uses 2.5 GB of memory.", "It uses 3.5 GB of memory.")
    assert not report.ok
    assert len(report.substituted) == 1
    assert report.substituted[0].expected_canonical == "2.5"
    assert report.substituted[0].asr_canonical == "3.5"


def test_spelled_letter_substitution_detected():
    report = verify("The P L E model.", "The P L A model.")
    assert not report.ok
    assert report.substituted[0].expected_canonical == "ple"
    assert report.substituted[0].asr_canonical == "pla"


def test_empty_transcript_reports_every_word_omitted():
    report = verify(EXPECTED, "")
    assert not report.ok
    assert len(report.omitted) == report.expected_tokens
    assert report.matched_tokens == 0


def test_report_to_dict_is_json_friendly():
    report = verify("The model is small.", "The model small.")
    data = report.to_dict()
    assert data["ok"] is False
    assert isinstance(data["omitted"], list)
    assert "is" in data["omitted"][0]


def test_glossary_expands_written_expectation():
    from studio.voice.glossary import Glossary

    glossary = Glossary.from_pairs([("PLE", "P L E")])
    report = verify(
        "The PLE weights are small.",
        "The P L E weights are small.",
        glossary=glossary,
    )
    assert report.ok


def test_transcription_hallucination_not_blindly_accepted():
    # A wildly different transcript must not come back as ok.
    report = verify(EXPECTED, "Thank you for watching.")
    assert not report.ok
    assert report.matched_tokens < 3


# --- fatal differences and reviewed heard_as ------------------------------------

from studio.voice.glossary import Glossary, GlossaryEntry  # noqa: E402
from studio.voice.verify import NEGATIONS, is_fatal, reviewed_heard_as  # noqa: E402


def test_negation_set():
    assert NEGATIONS == frozenset({"not", "no", "never"})


def _report(expected: str, heard: str):
    return verify(expected, heard)


@pytest.mark.parametrize(
    ("expected", "heard", "fatal"),
    [
        # dropped / added negations
        ("it does not move", "it does move", True),
        ("it does move", "it does not move", True),
        ("there is no cache", "there is cache", True),
        ("there is cache", "there is no cache", True),
        ("it will never fit", "it will fit", True),
        ("it will fit", "it will never fit", True),
        # different numbers
        ("2.5", "3.5", True),
        ("two", "three", True),
        # non-fatal differences
        ("the model is small", "the model is tiny", False),
        ("the model is small", "the model", False),  # omitted "small"
        ("the model", "the small model", False),  # added "small"
        ("layers one and two", "layers 1 and 2", False),  # equal after norm -> no diff
    ],
)
def test_is_fatal(expected, heard, fatal):
    report = _report(expected, heard)
    diffs = report.omitted + report.added + report.substituted
    if fatal:
        assert diffs, (expected, heard)
        assert any(is_fatal(d) for d in diffs), (expected, heard, [d.describe() for d in diffs])
    else:
        assert not any(is_fatal(d) for d in diffs), (expected, heard, [d.describe() for d in diffs])


def test_real_dropped_not_is_fatal():
    report = _report(
        "The model does not recompute old tokens.", "The model does recompute old tokens."
    )
    assert not report.ok
    omitted_not = [d for d in report.omitted if d.expected_canonical == "not"]
    assert len(omitted_not) == 1
    assert is_fatal(omitted_not[0])


def test_same_number_is_not_fatal():
    report = _report("uses 2.5", "uses 2.5")
    assert report.ok


HEARD_GLOSSARY = Glossary(
    [
        GlossaryEntry(written="Engram", spoken="En-gram", heard_as=("n-gram",)),
        GlossaryEntry(written="KV", spoken="K V", heard_as=("KV",)),
    ]
)


def test_reviewed_heard_as_matches():
    report = verify("En-gram", "n-gram")
    sub = report.substituted[0]
    assert reviewed_heard_as(sub, HEARD_GLOSSARY) == "n-gram"


def test_reviewed_heard_as_via_written_form():
    # Expected written as "Engram" (glossary expands to "En-gram").
    report = verify("Engram", "n-gram", glossary=HEARD_GLOSSARY)
    assert report.substituted[0].expected_canonical == "engram"
    assert reviewed_heard_as(report.substituted[0], HEARD_GLOSSARY) == "n-gram"


def test_reviewed_heard_as_no_match_is_none():
    report = verify("En-gram", "ingram")
    assert reviewed_heard_as(report.substituted[0], HEARD_GLOSSARY) is None


def test_reviewed_heard_as_needs_glossary():
    report = verify("En-gram", "n-gram")
    assert reviewed_heard_as(report.substituted[0], None) is None


# --- possessive/plural heard_as matching and recogniser spellings -----------------

from studio.voice.textnorm import normalize  # noqa: E402
from studio.voice.verify import is_recogniser_spelling, reviewed_match  # noqa: E402

QWEN_GLOSSARY = Glossary(
    [
        GlossaryEntry(written="Qwen", spoken="Q WEN", heard_as=("QN", "QWN", "Q Wen")),
        GlossaryEntry(written="Engram", spoken="En-gram", heard_as=("n-gram",)),
    ]
)


def _keys(text: str) -> list[str]:
    return [token.canonical for token in normalize(text)]


def test_reviewed_heard_as_matches_possessive_written_form():
    # The glossary now says "Qwen's" as "Q WEN's"; heard "QN" is the reviewed
    # spelling of that spoken span, so every difference is reviewed.
    spoken = QWEN_GLOSSARY.expand("Now, Qwen's system called n-gram").spoken_text
    assert spoken == "Now, Q WEN's system called n-gram"
    report = verify(spoken, "Now, QN system called n gram")
    match = reviewed_match(report.substituted[0], QWEN_GLOSSARY, _keys(spoken))
    assert match is not None
    assert match.spelling == "QN"


@pytest.mark.parametrize(
    ("heard", "heard_canonical"),
    [
        ("Now, QN system called n gram P L E", "qn"),
        ("Now, QN's system called n gram P L E", "qn's"),
    ],
)
def test_reviewed_heard_as_matches_possessive_spoken_form_span(heard, heard_canonical):
    # Spoken "Q WEN's" heard as "QN"/"QN's": the term spans two expected
    # tokens, so the difference carries the term's expected span.
    expected = "Now, Q WEN's system called n gram P L E"
    report = verify(expected, heard)
    sub = report.substituted[0]
    assert (sub.expected_canonical, sub.asr_canonical) == ("q", heard_canonical)
    match = reviewed_match(sub, QWEN_GLOSSARY, _keys(expected))
    assert match is not None
    assert match.spelling == "QN"
    assert match.expected_span == (1, 3)
    # The omitted tail of the term has no heard side of its own; second_opinion
    # groups it into the same reviewed span.
    omitted = report.omitted[0]
    assert omitted.expected_canonical == "wen's"
    assert reviewed_match(omitted, QWEN_GLOSSARY, _keys(expected)) is None


def test_reviewed_heard_as_matches_plural_heard_form():
    # Script "Qwen" (spoken "Q WEN"), heard "QNs": the plural still matches.
    expected = "Now, Q WEN system called n gram P L E"
    report = verify(expected, "Now, QNs system called n gram P L E")
    sub = report.substituted[0]
    match = reviewed_match(sub, QWEN_GLOSSARY, _keys(expected))
    assert match is not None
    assert match.spelling == "QN"
    assert match.expected_span == (1, 3)


def test_reviewed_heard_as_unlisted_spelling_is_not_reviewed():
    # "QN" is only reviewed when the glossary entry lists it.
    glossary = Glossary([GlossaryEntry(written="Qwen", spoken="Q WEN")])
    expected = "Now, Q WEN's system called n gram"
    report = verify(expected, "Now, QN system called n gram")
    sub = report.substituted[0]
    assert reviewed_heard_as(sub, glossary, _keys(expected)) is None


def _sub_diff(expected: str, heard: str):
    report = verify(f"the {expected} value", f"the {heard} value")
    assert len(report.substituted) == 1
    return report.substituted[0]


@pytest.mark.parametrize(
    ("expected", "heard"),
    [
        ("scalar", "scaler"),  # -ar/-er
        ("scalar", "scalor"),  # -ar/-or
        ("scaler", "scalor"),  # -er/-or
        ("distant", "distent"),  # -ant/-ent
        ("perseverance", "perseverence"),  # -ance/-ence
        ("scalable", "scalible"),  # -able/-ible
    ],
)
def test_is_recogniser_spelling_accepts_unstressed_ending_variants(expected, heard):
    assert is_recogniser_spelling(_sub_diff(expected, heard))


@pytest.mark.parametrize(
    ("expected", "heard"),
    [
        ("porter", "parter"),  # one vowel letter, but not a word-final ending
        ("calar", "celar"),  # the vowel is not part of a listed ending
        ("scalar", "scalter"),  # more than one letter differs
        ("er", "or"),  # shorter than five letters
    ],
)
def test_is_recogniser_spelling_rejects_other_differences(expected, heard):
    assert not is_recogniser_spelling(_sub_diff(expected, heard))


def test_is_recogniser_spelling_never_numbers():
    report = verify("uses 2.5 GB", "uses 3.5 GB")
    sub = report.substituted[0]
    assert is_fatal(sub)
    assert not is_recogniser_spelling(sub)
    report = verify("there are three layers", "there are two layers")
    assert is_fatal(report.substituted[0])
    assert not is_recogniser_spelling(report.substituted[0])


def test_is_recogniser_spelling_never_negations():
    # "can" for "can't" is an added negation, not a substitution.
    report = verify("it can run", "it can't run")
    assert report.substituted == []
    added_not = [d for d in report.added if d.asr_canonical == "not"]
    assert len(added_not) == 1
    assert is_fatal(added_not[0])
    assert not any(is_recogniser_spelling(d) for d in report.added + report.substituted)


def test_grahams_for_engrams_is_not_a_recogniser_spelling():
    report = verify("we spoke with En-gram's team", "we spoke with Graham's team")
    sub = report.substituted[0]
    assert sub.expected_canonical == "engram's"
    assert sub.asr_canonical == "graham's"
    assert not is_recogniser_spelling(sub)


def test_glossary_names_are_never_recogniser_spellings():
    glossary = Glossary([GlossaryEntry(written="Scaler", spoken="Scaler")])
    diff = _sub_diff("scalar", "scaler")
    assert is_recogniser_spelling(diff)  # no glossary: a spelling variant
    assert not is_recogniser_spelling(diff, glossary)  # a glossary term: never


def test_omitted_words_are_never_recogniser_spellings():
    report = verify("the scalar value", "the value")
    omitted = report.omitted[0]
    assert omitted.expected_canonical == "scalar"
    assert not is_recogniser_spelling(omitted)
