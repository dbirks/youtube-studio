"""Regression: a written word ending in punctuation must never fail a video.

Live failure (Docker app, real Kokoro + real ASR alignment): round-2 video
"Key From Recent Tokens" (revision f1b19298-0c4d-5852-a808-4b3f38d795b1)
failed after narration with

    IndexError: written span references spoken tokens missing from the
    alignment (span 'up?' -> 225:226)

raised by ``project_to_written``. The script's standalone ``—`` tokens (lines
l3/l15) are dropped by the canonical tokenizer, so the written word ``up?`` -
the very last word of the narration - sat at raw surface index 225 while the
alignment only carried canonical source indices 0..224. The span builder and
the aligner must agree on token indices, and projection must degrade to the
nearest aligned neighbour instead of raising.
"""

from pathlib import Path

from studio.voice.align import (
    AsrWord,
    SegmentSpan,
    align,
    align_segments,
    project_to_written,
)
from studio.voice.glossary import WrittenSpan, load_default_glossary
from studio.voice.textnorm import normalize

# The exact narration lines of the live revision (script_draft artifact of
# revision f1b19298-0c4d-5852-a808-4b3f38d795b1, "Key From Recent Tokens").
LIVE_LINES = [
    'The phrase "New York" is two tokens in the model\'s vocabulary. ',
    "But the model's layers have to figure out those two words mean one place "
    "before they can use it. ",
    "That costs computation — attention heads matching words across positions, "
    "stacking up meaning layer by layer. ",
    "So why store a pre-built vector for the pair and just look it up? ",
    "Because the last few tokens tell you almost everything about what comes next. ",
    'If the recent text is "New York," the next word is likely "city," "based," or a colon. ',
    "That's a local pattern. ",
    "The model doesn't need to compute it from scratch; it can look it up from a "
    "pre-stored table. ",
    "So both DeepSeek and Qwen hash the last two or three tokens into an address, "
    "fetch one pre-stored vector from a huge table, and hand it to the token "
    "before computation starts. ",
    "The difference is depth. ",
    "DeepSeek's Engram reads at two specific layers, one early and one late. ",
    "Qwen uses just one. ",
    "And Qwen's gate blends the retrieved vector using the current hidden state, "
    "while Engram uses a single scalar multiplier. ",
    "So same table, different ways of deciding how much to trust what you found. ",
    "Next time a model predicts the end of a familiar phrase instantly — can you "
    "guess whether it computed that or simply looked it up?",
]


def _perfect_asr(spoken_texts: list[str], *, step_s: float = 0.25, lead_s: float = 0.3):
    """ASR words that match every canonical token, plus segment spans.

    A stand-in for real ASR that heard the narration perfectly: every expected
    canonical token matches one ASR word, laid end to end with short pauses.
    """
    words: list[AsrWord] = []
    spans: list[SegmentSpan] = []
    cursor = lead_s
    for index, spoken in enumerate(spoken_texts):
        tokens = normalize(spoken)
        start = cursor
        for position, token in enumerate(tokens):
            words.append(
                AsrWord(
                    text=token.canonical,
                    start_s=start + position * step_s,
                    end_s=start + (position + 1) * step_s,
                )
            )
        end = start + len(tokens) * step_s
        spans.append(SegmentSpan(f"s{index}", start, end))
        cursor = end + 0.25
    return words, spans, cursor + 0.9


def _project_live():
    """Run the live script through the real production span builder + aligner."""
    from studio.production.media.narration import SegmentNarration, SegmentWordCheck
    from studio.production.media.timing import global_written_spans

    glossary = load_default_glossary()
    segments = []
    for index, text in enumerate(LIVE_LINES):
        expansion = glossary.expand(text)
        segments.append(
            SegmentNarration(
                id=f"l{index + 1}",
                written=text,
                spoken=expansion.spoken_text,
                expansion=expansion,
                wav_path=Path("narration.wav"),
                start_sample=0,
                end_sample=0,
                start_s=0.0,
                end_s=0.0,
                pause_after_ms=250,
                check=SegmentWordCheck(
                    id=f"l{index + 1}",
                    status="pass",
                    ok=True,
                    heard="",
                    differences=[],
                    second_opinion=None,
                    attempts=[],
                    failures=[],
                ),
            )
        )
    asr_words, audio_spans, duration_s = _perfect_asr([s.spoken for s in segments])
    expected_segments = [
        (segment.spoken, span) for segment, span in zip(segments, audio_spans, strict=True)
    ]
    report = align_segments(expected_segments, asr_words, duration_s=duration_s)
    spans = global_written_spans(segments)
    projected = project_to_written(report, spans)
    return report, spans, projected, duration_s


def test_live_key_from_recent_tokens_projects_without_raising():
    """The exact live script: pre-fix this raised IndexError at span 'up?' 225:226."""
    report, spans, projected, duration_s = _project_live()
    assert report.matched_tokens == report.expected_tokens
    # One timed word per written span, including the final "up?".
    assert len(projected) == len(spans)
    assert spans[-1].written_surface == "up?"
    last = projected[-1]
    assert last.surface == "up?"
    assert last.matched_any
    assert 0.0 <= last.start_s <= last.end_s <= duration_s
    # Every projected word keeps its written surface in order.
    assert [word.surface for word in projected] == [span.written_surface for span in spans]
    # Times stay inside the audio (a silent token borrows its neighbour's
    # time, so strict monotonicity does not hold across fallback words).
    assert all(0.0 <= word.start_s <= word.end_s <= duration_s for word in projected)


def test_span_at_very_end_of_narration_gets_the_last_time():
    glossary = load_default_glossary()
    written = "It stacks up meaning and then it simply looks it up?"
    spoken = glossary.expand(written).spoken_text
    asr_words, audio_spans, duration_s = _perfect_asr([spoken])
    report = align(
        spoken,
        asr_words,
        duration_s=duration_s,
    )
    spans = glossary.expand(written).spans
    projected = project_to_written(report, spans)
    assert len(projected) == len(spans)
    assert projected[-1].surface == "up?"
    assert projected[-1].matched_any
    assert projected[-1].end_s <= duration_s
    # The final written word takes the final aligned word's time.
    assert projected[-1].start_s == report.words[-1].start_s
    assert projected[-1].end_s == report.words[-1].end_s


def _project_sentence(written: str):
    """Expand -> align (perfect ASR) -> project for one sentence; returns all."""
    glossary = load_default_glossary()
    expansion = glossary.expand(written)
    asr_words, _audio_spans, duration_s = _perfect_asr([expansion.spoken_text])
    report = align(expansion.spoken_text, asr_words, duration_s=duration_s)
    return expansion, project_to_written(report, expansion.spans), report, duration_s


def test_sentence_ending_in_question_mark():
    expansion, projected, _report, _duration = _project_sentence(
        "Can you guess whether it looked it up?"
    )
    assert projected[-1].surface == "up?"
    assert projected[-1].matched_any
    assert len(projected) == len(expansion.spans)


def test_sentence_ending_in_ellipsis_keeps_every_word():
    # The trailing "…" is a standalone token normalization drops: the written
    # word gets a zero-width span and the projection must not fail.
    expansion, projected, _report, _duration = _project_sentence("And then it waits …")
    written_count = len("And then it waits …".split())
    assert len(projected) == len(expansion.spans) == written_count
    assert projected[-1].surface == "…"
    assert not projected[-1].matched_any
    assert 0.0 <= projected[-1].start_s <= projected[-1].end_s


def test_sentence_ending_in_em_dash_keeps_every_word():
    expansion, projected, _report, _duration = _project_sentence("It stacks the meaning —")
    written_count = len("It stacks the meaning —".split())
    assert len(projected) == len(expansion.spans) == written_count
    assert projected[-1].surface == "—"
    assert not projected[-1].matched_any
    # It takes its neighbour's time instead of failing the video.
    assert projected[-1].start_s == projected[-2].start_s
    assert projected[-1].end_s == projected[-2].end_s


def test_quoted_question_projects():
    expansion, projected, _report, _duration = _project_sentence('The model asks "is it up?"')
    assert projected[-1].surface == 'up?"'
    assert projected[-1].matched_any
    assert len(projected) == len(expansion.spans)


def test_missing_span_token_falls_back_to_nearest_neighbour(caplog):
    # A hand-built span pointing at a spoken token the alignment never saw:
    # projection takes the nearest aligned neighbour's time and warns, instead
    # of raising IndexError.
    import logging

    # Test-infrastructure quirk: the session's alembic migration runs
    # fileConfig(..., disable_existing_loggers=True), which disables loggers
    # that already exist at that moment (this module's import). Re-enable the
    # one we assert on; production never disables it.
    align_logger = logging.getLogger("studio.voice.align")
    align_logger.disabled = False
    report = align(
        "the cat sat", [AsrWord("the", 0.0, 0.2), AsrWord("cat", 0.3, 0.6)], duration_s=1.0
    )
    spans = [
        WrittenSpan(0, "the", 0, 1),
        WrittenSpan(1, "cat", 1, 2),
        WrittenSpan(2, "sat", 2, 3),
        WrittenSpan(3, "up?", 99, 100),  # token 99 does not exist
    ]
    with caplog.at_level(logging.WARNING, logger="studio.voice.align"):
        projected = project_to_written(report, spans)
    assert len(projected) == 4  # no span is dropped
    fallback = projected[3]
    assert fallback.surface == "up?"
    assert not fallback.matched_any
    # Token 99 does not exist; the nearest aligned source index is 2 ("sat",
    # interpolated), so the fallback takes that word's time.
    nearest = report.words[-1]
    assert (fallback.start_s, fallback.end_s) == (nearest.start_s, nearest.end_s)
    assert "up?" in caplog.text


def test_contraction_span_covers_both_canonical_words():
    # "doesn't" normalizes to "do not" sharing one source index; the written
    # word must take the whole spoken span, not just the first half.
    glossary = load_default_glossary()
    written = "The model doesn't need it."
    expansion = glossary.expand(written)
    asr_words, _audio_spans, duration_s = _perfect_asr([expansion.spoken_text])
    report = align(expansion.spoken_text, asr_words, duration_s=duration_s)
    projected = project_to_written(report, expansion.spans)
    does = report.words[2]
    not_ = report.words[3]
    span = projected[2]
    assert span.surface == "doesn't"
    assert span.start_s == does.start_s
    assert span.end_s == not_.end_s
