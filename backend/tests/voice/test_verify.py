"""Verification of expected spoken text against ASR transcripts."""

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
