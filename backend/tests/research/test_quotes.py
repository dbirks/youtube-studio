"""find_quote: accept/reject table plus locator correctness."""

from __future__ import annotations

import pytest

from studio.research.quotes import find_quote

SAMPLE = """# Engram conditional memory

Engram retains only 29–44% of the original performance, not full performance.
The ﬁndings show that ngram_size matters.

## Details

The model is not perfect. It retains
81–93% on reading tasks.

He said, “the ﬁndings are café-quality.”
"""


# (name, text, quote, expected_found)
CASES: list[tuple[str, str, str, bool]] = [
    # --- accept: real matches after normalization ---
    ("exact", SAMPLE, "retains only 29–44% of the original performance", True),
    ("en-dash to hyphen", SAMPLE, "retains only 29-44% of the original performance", True),
    ("curly quotes to straight", SAMPLE, 'He said, "the findings are café-quality."', True),
    ("ligature fi", SAMPLE, "The findings show that ngram_size matters.", True),
    ("case differences", SAMPLE, "RETAINS ONLY 29", True),
    ("case differences 2", SAMPLE, "THE FINDINGS SHOW", True),
    ("whitespace and newline collapse", SAMPLE, "It retains 81-93% on reading tasks.", True),
    ("multiple spaces", "the  quick   brown\tfox", "the quick brown fox", True),
    ("non-breaking space", "retains\u00a0only 29", "retains only 29", True),
    ("fullwidth digits (NFKC)", "score ２９ percent", "score 29 percent", True),
    ("zero-width chars in text", "retains\u200b only 29", "retains only 29", True),
    ("accent fold", SAMPLE, "the findings are cafe-quality.", True),
    ("eszett to ss", "Straße von Paris", "Strasse von Paris", True),
    ("match inside heading line", SAMPLE, "conditional memory", True),
    ("match at very start", "first words of the document", "first words", True),
    ("match at very end", SAMPLE, "café-quality.", True),
    ("ligature ffi and fl", "oﬃce and the ﬂow", "office and the flow", True),
    ("em-dash equals en-dash", "from 29—44 percent", "from 29-44 percent", True),
    ("hyphen in text, hyphen in quote", "ngram_size", "ngram_size", True),
    # --- reject: paraphrases, changed numbers, missing/added "not" ---
    ("paraphrase", SAMPLE, "retains about 30% of the original performance", False),
    ("changed number", SAMPLE, "retains only 29-45% of the original performance", False),
    ("changed number 2", SAMPLE, "retains only 30–44% of the original performance", False),
    ("missing not (negation flipped)", SAMPLE, "The model is perfect.", False),
    ("added not", SAMPLE, "The model is not perfect but it retains 99%.", False),
    ("reordered words", SAMPLE, "the original performance of only 29–44%", False),
    ("empty quote", SAMPLE, "", False),
    ("whitespace-only quote", SAMPLE, "   \n ", False),
    ("absent quote", SAMPLE, "Engram forgets everything after training.", False),
    ("near-miss substring of a word", "ngram_size matters", "ngram sizes matter", False),
    ("punctuation swap for words", "from 29–44 percent", "from 29 to 44 percent", False),
    ("number cut short", "It reads 4,096 bytes each time.", "It reads 4", False),
    ("decimal cut off", "an accuracy of 60.4 percent", "an accuracy of 60", False),
    ("decimal start cut off", "2.5 GB of memory", "5 GB of memory", False),
    ("minus sign dropped", "a change of -3 points", "3 points", False),
    ("power read as digits", "about 10⁹ rows in use", "about 109 rows", False),
    ("part of a word", "This is unstable here.", "stable here.", False),
    ("too short to prove anything", "a table", "a", False),
    ("word broken over lines", "allo-\ncated in host memory", "allocated in host memory", True),
    ("hyphen at line end", "a per-\nlayer table here", "a per-layer table", True),
    ("later clean match wins", "60.4 percent, then 60 percent", "60 percent", True),
    ("letter O for zero", "retains 29%", "retains 2O%", False),
    (
        "added trailing words",
        SAMPLE,
        "retains only 29–44% of the original performance figures",
        False,
    ),
]


@pytest.mark.parametrize(("name", "text", "quote", "expected"), CASES, ids=[c[0] for c in CASES])
def test_quote_table(name: str, text: str, quote: str, expected: bool) -> None:
    locator = find_quote(text, quote)
    if expected:
        assert locator is not None, f"{name}: expected a match"
        assert find_quote(text, locator.quote) is not None  # stable round-trip
    else:
        assert locator is None, f"{name}: expected no match"


def test_locator_line_and_heading() -> None:
    locator = find_quote(SAMPLE, "ngram_size matters")
    assert locator is not None
    assert locator.line == 4  # "The ﬁndings show that ngram_size matters."
    assert locator.heading == "# Engram conditional memory"
    locator2 = find_quote(SAMPLE, "It retains")
    assert locator2 is not None
    assert locator2.heading == "## Details"
    assert locator2.line == 8


def test_locator_quote_span_is_original_text() -> None:
    locator = find_quote(SAMPLE, "The findings show that ngram_size matters.")
    assert locator is not None
    assert locator.quote.startswith("The \ufb01ndings")  # original ligature kept


def test_page_locator_for_pdf_text() -> None:
    text = "page one says hello\fpage two says hello again"
    assert find_quote(text, "page two says hello again").page == 2
    assert find_quote(text, "page one says hello").page == 1
    assert find_quote(SAMPLE, "ngram_size").page is None  # no \f: not paginated


def test_empty_text() -> None:
    assert find_quote("", "anything") is None


def test_negation_just_before_the_quote_is_flagged() -> None:
    text = "Adding the table does not improve accuracy. It does improve speed here."
    assert find_quote(text, "improve accuracy").negation_before is True
    assert find_quote(text, "improve speed here").negation_before is False
