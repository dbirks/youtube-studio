"""Second opinion: confirmed / recogniser / unclear and overall pass/warn/fail.

Uses a mock HTTP transport whose /audio/transcriptions response depends on the
requested model, plus a real (tone) WAV so the region cut goes through the
real ffmpeg decode path.
"""

import io
import wave

import httpx
import numpy as np
import pytest

from studio.voice import audio
from studio.voice.align import AsrWord
from studio.voice.client import InferenceClient
from studio.voice.glossary import Glossary, GlossaryEntry
from studio.voice.second_opinion import (
    CONFIRMED,
    RECOGNISER,
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_WARN,
    UNCLEAR,
    other_recogniser,
    resolve_differences,
)
from studio.voice.verify import verify

RATE = 16000

EXPECTED = "The model does not recompute old tokens."
# Canonical tokens: the, model, does, not, recompute, old, tokens
TIMING_WORDS = [
    AsrWord(text="The", start_s=0.0, end_s=0.2),
    AsrWord(text="model", start_s=0.3, end_s=0.7),
    AsrWord(text="does", start_s=0.8, end_s=1.0),
    AsrWord(text="not", start_s=1.05, end_s=1.2),
    AsrWord(text="recompute", start_s=1.3, end_s=1.8),
    AsrWord(text="old", start_s=1.9, end_s=2.1),
    AsrWord(text="tokens", start_s=2.2, end_s=2.5),
]


def _tone_wav(duration_s: float, rate: int = RATE) -> bytes:
    samples = int(round(duration_s * rate))
    t = np.arange(samples) / rate
    pcm = (np.sin(2 * np.pi * 220 * t) * 4000).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())
    return buffer.getvalue()


def _fake_client(texts: dict[str, str]) -> InferenceClient:
    """Transcriptions respond per requested model; anything else errors."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content
        for model, text in texts.items():
            if model.encode() in body:
                return httpx.Response(200, json={"text": text})
        return httpx.Response(400, json={"error": {"message": "unexpected model"}})

    return InferenceClient(
        "https://example.test/v1", api_key="***", transport=httpx.MockTransport(handler)
    )


@pytest.fixture
def joined_wav(tmp_path):
    path = tmp_path / "narration.wav"
    audio.write_wav(path, np.zeros(int(4.0 * RATE), dtype="<i2"), RATE)
    return path


def _dropped_not_report():
    # Audio spoken without the negation; verify against the script.
    return verify(EXPECTED, "The model does recompute old tokens.")


def test_other_recogniser_pairs_and_rejects_unknown():
    assert other_recogniser("qwen3-asr-1-7b") == "nemotron-3-5-asr-0-6b"
    assert other_recogniser("nemotron-3-5-asr-0-6b") == "qwen3-asr-1-7b"
    with pytest.raises(ValueError):
        other_recogniser("some-other-model")


async def test_clean_transcript_passes_without_calls(joined_wav):
    report = verify(EXPECTED, EXPECTED)
    client = _fake_client({"nemotron-3-5-asr-0-6b": "should not be requested"})
    opinion = await resolve_differences(
        client,
        joined_wav,
        EXPECTED,
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=TIMING_WORDS,
    )
    assert opinion.status == STATUS_PASS
    assert opinion.differences == []


async def test_dropped_not_is_fatal_confirmed_and_fails(joined_wav):
    report = _dropped_not_report()
    assert not report.ok
    # The second recogniser also hears no negation: confirmed -> fail.
    client = _fake_client({"nemotron-3-5-asr-0-6b": "The model does recompute old tokens."})
    opinion = await resolve_differences(
        client,
        joined_wav,
        EXPECTED,
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=TIMING_WORDS,
    )
    assert len(opinion.differences) == 1
    resolved = opinion.differences[0]
    assert resolved.diff.kind == "omitted"
    assert resolved.diff.expected_canonical == "not"
    assert resolved.fatal is True
    assert resolved.status == CONFIRMED
    assert opinion.status == STATUS_FAIL


async def test_dropped_not_rescued_by_second_recogniser_is_not_fail(joined_wav):
    report = _dropped_not_report()
    # The second recogniser hears the script's words exactly: recogniser.
    client = _fake_client({"nemotron-3-5-asr-0-6b": "The model does not recompute old tokens."})
    opinion = await resolve_differences(
        client,
        joined_wav,
        EXPECTED,
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=TIMING_WORDS,
    )
    resolved = opinion.differences[0]
    assert resolved.fatal is True
    assert resolved.status == RECOGNISER
    assert opinion.status == STATUS_WARN  # differences remain, but none fail


async def test_non_fatal_confirmed_difference_fails(joined_wav):
    report = verify("The model is small.", "The model is tiny.")
    client = _fake_client({"nemotron-3-5-asr-0-6b": "The model is tiny."})
    opinion = await resolve_differences(
        client,
        joined_wav,
        "The model is small.",
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=[
            AsrWord(text="The", start_s=0.0, end_s=0.2),
            AsrWord(text="model", start_s=0.3, end_s=0.6),
            AsrWord(text="is", start_s=0.7, end_s=0.8),
            AsrWord(text="tiny", start_s=0.9, end_s=1.2),
        ],
    )
    assert opinion.differences[0].status == CONFIRMED
    assert opinion.differences[0].fatal is False
    assert opinion.status == STATUS_FAIL


async def test_without_timing_words_everything_is_unclear(joined_wav):
    report = _dropped_not_report()
    client = _fake_client({"nemotron-3-5-asr-0-6b": "anything"})
    opinion = await resolve_differences(
        client, joined_wav, EXPECTED, report, first_model="qwen3-asr-1-7b", timing_words=None
    )
    assert opinion.differences[0].status == UNCLEAR
    # Fatal + unclear: not rescued -> fail.
    assert opinion.status == STATUS_FAIL


async def test_non_fatal_unclear_is_warn(joined_wav):
    report = verify("The model is small.", "The model is tiny.")
    client = _fake_client({"nemotron-3-5-asr-0-6b": "anything"})
    opinion = await resolve_differences(
        client, joined_wav, "The model is small.", report, first_model="qwen3-asr-1-7b"
    )
    assert opinion.differences[0].status == UNCLEAR
    assert opinion.status == STATUS_WARN


async def test_second_recogniser_failure_is_unclear(joined_wav):
    report = _dropped_not_report()
    # No handler matches the second model's name: the request errors.
    client = _fake_client({"some-unrelated-model": "x"})
    opinion = await resolve_differences(
        client,
        joined_wav,
        EXPECTED,
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=TIMING_WORDS,
    )
    assert opinion.differences[0].status == UNCLEAR
    assert "failed" in opinion.differences[0].note


async def test_number_difference_is_fatal(joined_wav):
    report = verify("It uses 2.5 GB of memory.", "It uses 3.5 GB of memory.")
    assert not report.ok
    from studio.voice.verify import is_fatal

    assert is_fatal(report.substituted[0])
    client = _fake_client({"nemotron-3-5-asr-0-6b": "It uses 3.5 GB of memory."})
    opinion = await resolve_differences(
        client,
        joined_wav,
        "It uses 2.5 GB of memory.",
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=[
            AsrWord(text="It", start_s=0.0, end_s=0.2),
            AsrWord(text="uses", start_s=0.3, end_s=0.5),
            AsrWord(text="3.5", start_s=0.6, end_s=0.9),
            AsrWord(text="GB", start_s=1.0, end_s=1.3),
            AsrWord(text="of", start_s=1.4, end_s=1.5),
            AsrWord(text="memory", start_s=1.6, end_s=1.9),
        ],
    )
    assert opinion.differences[0].fatal is True
    assert opinion.differences[0].status == CONFIRMED
    assert opinion.status == STATUS_FAIL


async def test_reviewed_heard_as_is_warn_never_pass_or_fail(joined_wav):
    glossary = Glossary([GlossaryEntry(written="Engram", spoken="En-gram", heard_as=("n-gram",))])
    # Both recognisers hear "n-gram" for the spoken "En-gram".
    report = verify("En-gram", "n-gram", glossary=glossary)
    assert not report.ok
    client = _fake_client({"nemotron-3-5-asr-0-6b": "n-gram"})
    opinion = await resolve_differences(
        client,
        joined_wav,
        "En-gram",
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=[AsrWord(text="n-gram", start_s=0.0, end_s=0.5)],
        glossary=glossary,
    )
    resolved = opinion.differences[0]
    assert resolved.reviewed_heard_as == "n-gram"
    assert resolved.status == CONFIRMED  # both hear n-gram...
    assert opinion.status == STATUS_WARN  # ...but it is a reviewed spelling: warn.


async def test_added_negation_is_fatal(joined_wav):
    from studio.voice.verify import is_fatal

    report = verify("The model is small.", "The model is not small.")
    assert not report.ok
    added = report.added[0]
    assert added.asr_canonical == "not"
    assert is_fatal(added)


# --- real cases: reviewed possessive/plural heard_as, recogniser spellings --------

QWEN_GLOSSARY = Glossary(
    [GlossaryEntry(written="Qwen", spoken="Q WEN", heard_as=("QN", "QWN", "Q Wen"))]
)
ENGRAM_GLOSSARY = Glossary(
    [GlossaryEntry(written="Engram", spoken="En-gram", heard_as=("n-gram",))]
)


def _timing(words: list[str], step: float = 0.4) -> list:
    return [
        AsrWord(text=word, start_s=index * step, end_s=index * step + 0.25)
        for index, word in enumerate(words)
    ]


@pytest.mark.parametrize(
    ("spoken", "heard"),
    [
        # Script "Now, Qwen's system called n-gram PLE ...", spoken via the
        # glossary as "Q WEN's"; both recognisers hear "QN" for the term.
        (
            "Now, Q WEN's system called n gram P L E is fast.",
            "Now, QN system called ngram P L E is fast.",
        ),
        # Possessive on the heard side too.
        (
            "Now, Q WEN's system called n gram P L E is fast.",
            "Now, QN's system called ngram P L E is fast.",
        ),
        # Plural heard spelling for the bare term.
        (
            "Now, Q WEN system called n gram P L E is fast.",
            "Now, QNs system called ngram P L E is fast.",
        ),
    ],
)
async def test_reviewed_qwen_possessive_and_plural_is_warn(joined_wav, spoken, heard):
    report = verify(spoken, heard)
    assert not report.ok
    client = _fake_client({"nemotron-3-5-asr-0-6b": heard})
    opinion = await resolve_differences(
        client,
        joined_wav,
        spoken,
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=_timing(["Now", "Q", "WEN", "system", "called", "ngram", "ple", "is", "fast"]),
        glossary=QWEN_GLOSSARY,
    )
    assert opinion.status == STATUS_WARN
    assert len(opinion.differences) == 2  # substitution + omitted term tail
    for resolved in opinion.differences:
        assert not resolved.fatal
        assert resolved.reviewed_heard_as == "QN"
    assert any("part of the reviewed term" in d.note for d in opinion.differences)


async def test_unlisted_qn_spelling_still_fails(joined_wav):
    # Without "QN" in heard_as, the same hearing is a failure again.
    glossary = Glossary([GlossaryEntry(written="Qwen", spoken="Q WEN")])
    spoken = "Now, Q WEN's system called n gram P L E is fast."
    heard = "Now, QN system called ngram P L E is fast."
    report = verify(spoken, heard)
    client = _fake_client({"nemotron-3-5-asr-0-6b": heard})
    opinion = await resolve_differences(
        client,
        joined_wav,
        spoken,
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=_timing(["Now", "Q", "WEN", "system", "called", "ngram", "ple", "is", "fast"]),
        glossary=glossary,
    )
    assert opinion.status == STATUS_FAIL
    assert all(d.reviewed_heard_as is None for d in opinion.differences)


async def test_scalar_scaler_both_recognisers_agree_is_warn(joined_wav):
    # Script "... with Engram's single scalar, ..." heard "single scaler,"
    # by both: same sound, different spelling of an unstressed ending.
    spoken = "We trained it with En-gram's single scalar value."
    heard = "We trained it with En-gram's single scaler value."
    report = verify(spoken, heard)
    assert len(report.substituted) == 1
    client = _fake_client({"nemotron-3-5-asr-0-6b": heard})
    opinion = await resolve_differences(
        client,
        joined_wav,
        spoken,
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=_timing(
            ["We", "trained", "it", "with", "En-gram's", "single", "scalar", "value"]
        ),
        glossary=ENGRAM_GLOSSARY,
    )
    resolved = opinion.differences[0]
    assert resolved.status == CONFIRMED
    assert resolved.recogniser_spelling is True
    assert not resolved.fatal
    assert opinion.status == STATUS_WARN


async def test_scalar_scaler_without_second_agreement_still_fails(joined_wav):
    # The second recogniser hears yet another word: not a shared spelling.
    spoken = "We trained it with En-gram's single scalar value."
    heard = "We trained it with En-gram's single scaler value."
    report = verify(spoken, heard)
    client = _fake_client(
        {"nemotron-3-5-asr-0-6b": "We trained it with En-gram's single scholar value."}
    )
    opinion = await resolve_differences(
        client,
        joined_wav,
        spoken,
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=_timing(
            ["We", "trained", "it", "with", "En-gram's", "single", "scalar", "value"]
        ),
        glossary=ENGRAM_GLOSSARY,
    )
    assert opinion.differences[0].recogniser_spelling is False
    assert opinion.status == STATUS_FAIL


async def test_grahams_for_engrams_still_fails(joined_wav):
    spoken = "We spoke with En-gram's team."
    heard = "We spoke with Graham's team."
    report = verify(spoken, heard)
    client = _fake_client({"nemotron-3-5-asr-0-6b": heard})
    opinion = await resolve_differences(
        client,
        joined_wav,
        spoken,
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=_timing(["We", "spoke", "with", "En-gram's", "team"]),
        glossary=ENGRAM_GLOSSARY,
    )
    assert opinion.differences[0].recogniser_spelling is False
    assert opinion.status == STATUS_FAIL


async def test_two_for_three_still_fails(joined_wav):
    spoken = "There are three layers."
    heard = "There are two layers."
    report = verify(spoken, heard)
    client = _fake_client({"nemotron-3-5-asr-0-6b": heard})
    opinion = await resolve_differences(
        client,
        joined_wav,
        spoken,
        report,
        first_model="qwen3-asr-1-7b",
        timing_words=_timing(["There", "are", "three", "layers"]),
    )
    assert opinion.differences[0].fatal is True
    assert opinion.differences[0].recogniser_spelling is False
    assert opinion.status == STATUS_FAIL


async def test_can_for_cant_still_fails(joined_wav):
    spoken = "It can fail safely."
    heard = "It can't fail safely."
    report = verify(spoken, heard)
    assert report.substituted == []  # it is an added negation, not a spelling
    client = _fake_client({"nemotron-3-5-asr-0-6b": "It cannot fail safely."})
    opinion = await resolve_differences(
        client, joined_wav, spoken, report, first_model="qwen3-asr-1-7b"
    )
    assert opinion.status == STATUS_FAIL
