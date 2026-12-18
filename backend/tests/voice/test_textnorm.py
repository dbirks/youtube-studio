"""Normalization rules and the guarantee that no rule hides a substitution."""

import pytest

from studio.voice.textnorm import canonical_text, normalize, parse_number_words, tokenize


def test_tokenize_drops_punctuation_only_tokens():
    assert tokenize("hello, world! ... 42") == ["hello,", "world!", "42"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("The P L E weights are small.", "the ple weights are small"),
        ("P L E", "ple"),
        ("K V cache", "kv cache"),
        ("I am here", "i am here"),  # lone single letter stays alone
        ("262,144", "262144"),
        ("2.5", "2.5"),
        ("2.5 GB vs 3.5 GB", "2.5 gb vs 3.5 gb"),
        ("It uses 2.5 GB of memory.", "it uses 2.5 gb of memory"),
        ("two hundred sixty-two thousand, one hundred forty-four", "262144"),
        ("two point five", "2.5"),
        ("twenty-six", "26"),
        ("two thousand and five", "2005"),
        ("n-gram", "ngram"),
        ("n gram", "ngram"),
        ("per-layer", "perlayer"),
        ("per layer", "perlayer"),
        ("softmax", "softmax"),
        ("soft max", "softmax"),
        ("F P eight", "fp8"),
        ("FP8", "fp8"),
        ("I N T four", "int4"),
        ("Gemma 3n", "gemma 3n"),
        ("Gemma 3 n", "gemma 3n"),
        ("don't", "do not"),
        ("cannot", "can not"),
        ("can not", "can not"),
        # Hyphen joining spans possessives: "En-gram's" used to be dropped.
        ("En-gram's", "engram's"),
        ("Engram's", "engram's"),
        ("e-mail", "email"),
        ("email", "email"),
        # Digit + scale folds to the same numeral as the number words.
        ("384 million", "384000000"),
        ("three hundred eighty-four million", "384000000"),
        ("1.5 billion", "1500000000"),
        ("one point five billion", "1500000000"),
        ("24 thousand", "24000"),
        ("twenty-four thousand", "24000"),
        ("2 thousand and 5", "2005"),
        ("two thousand and five", "2005"),
        ("2 million and 300 thousand", "2300000"),
        # British/American spelling variants (explicit table + inflections).
        ("neighbours", "neighbors"),
        ("neighbors", "neighbors"),
        ("neighbour", "neighbor"),
        ("colour", "color"),
        ("modelling", "modeling"),
        ("centre", "center"),
        ("grey", "gray"),
        ("analyse", "analyze"),
        ("travelling", "traveling"),
    ],
)
def test_equivalences(text: str, expected: str):
    assert canonical_text(text) == expected


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("cat", "dog"),
        ("the cat", "the dog"),
        ("2.5", "3.5"),
        ("262,144", "262,145"),
        ("two point five", "two point six"),
        ("P L E", "P L A"),
        ("K V", "K B"),
        ("to", "two"),
        ("n-gram", "engram"),
        ("per-layer", "peer-layer"),
        ("don't", "doesn't"),
        ("FP8", "FP9"),
        ("Gemma 3n", "Gemma 3m"),
        ("softmax", "soft max plus"),
        ("I N T four", "I N T five"),
        ("it's", "its"),  # contraction expands; bare "its" must stay different
        # Tonight's word-check false alarms, reversed: near misses must differ.
        ("En-gram's", "Graham's"),  # joining must not merge real names
        ("384 million", "384 thousand"),  # a different scale is a different number
        ("1.5 billion", "1.5 million"),
        ("two thousand and five", "2 thousand and 6"),
        ("neighbours", "neighbor"),  # plural stays plural; only spelling joins
        ("colour", "collar"),  # unlisted words are never touched
    ],
)
def test_substitutions_are_never_hidden(left: str, right: str):
    assert canonical_text(left) != canonical_text(right)


def test_ain_not_is_not_expanded():
    assert canonical_text("ain't") == "ain't"


def test_spelling_table_does_not_touch_unlisted_words():
    # The table is explicit data: words that only look similar keep their form.
    assert canonical_text("collar") == "collar"
    assert canonical_text("collars") == "collars"
    # Unlisted derived forms are not joined either (the table is reviewed data).
    assert canonical_text("colourful") == "colourful"


def test_number_word_parser_rejects_non_numbers():
    numeral, consumed = parse_number_words(["the", "cat"])
    assert numeral is None and consumed == 0


def test_source_provenance_points_at_surface_tokens():
    tokens = normalize("The P L E weights")
    ple = next(token for token in tokens if token.canonical == "ple")
    assert ple.surfaces == ("P", "L", "E")
    assert ple.source_indices == (1, 2, 3)
