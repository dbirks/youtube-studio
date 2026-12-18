"""Regression over the narration word-check pairs captured from real runs.

Every (expected spoken text, ASR heard text) pair below comes from a narration
checkpoint on disk (out/production_creative/**/work/*/checkpoints/*narration*.json,
read-only) and passed the word check at capture time. Normalization changes
must keep all of them passing. The last two groups are tonight's word-check
false alarms (they failed the check while the voice said the script) and real
differences that must keep failing.

Source runs (2026-12-17): live/round-1 (97fcfd06, revise 97fcfd06),
scenes/round-1 (9a2198cf, b105b3d8, f90c09cf); scenes/method-2 l7 warning
quotes the failed-segment heard text (run-1937 summary.json).
"""

import pytest

from studio.voice.verify import verify

#: (run/segment, expected spoken text, heard text) -- all passed before the fix.
REAL_DATA_PAIRS = [
    (
        "97fcfd06/s1",
        "What if a transformer looked up token pairs instead of recomputing them every time?",
        "What if a transformer looked up token pairs instead of recomputing them every time?",
    ),
    (
        "97fcfd06/s2",
        "DeepSeek calls that conditional memory, a hashed lookup sitting beside "
        + "mixture-of-experts computation.",
        "DeepSeek calls that conditional memory a hashed lookup, sitting beside "
        + "mixture of experts computation.",
    ),
    (
        "97fcfd06/s3",
        "Each token pair hashes to one row address, and the retrieved vector joins "
        + "the residual stream.",
        "Each token pair hashes to one row address, and the retrieved vector joins "
        + "the residual stream.",
    ),
    (
        "97fcfd06/s4",
        "DeepSeek attaches its En-gram tables to early and mid layers, and those "
        + "destinations never change.",
        "DeepSeek attaches its engram tables to early and mid layers, and those "
        + "destinations never change.",
    ),
    (
        "97fcfd06/s5",
        "Q WEN routes its token-pair table to a single low layer, one static "
        + "injection point in the stack.",
        "Qwen routes its token pair table to a single low layer, one static injection "
        + "point in the stack.",
    ),
    (
        "97fcfd06/s6",
        "Three token-pair orders times 8 hash heads give 24 shards, each shard "
        + "becoming its own table slice.",
        "Three token pair orders times eight hash heads give twenty-four shards. Each "
        + "shard becoming its own table slice.",
    ),
    (
        "97fcfd06/s7",
        "Each retrieved row is small: 264 bytes, being 256 F P eight values plus 8 scale bytes.",
        "Each retrieved row is small, 264 bytes, being 256 FP8 values plus eight scale bytes.",
    ),
    (
        "97fcfd06/s8",
        "Read 24 rows per token across DeepSeek's whole table, and the total reaches "
        + "about 203 G B.",
        "Read twenty-four rows per token across DeepSeek's whole table, and the total "
        + "reaches about two hundred three GB.",
    ),
    (
        "97fcfd06/s9",
        "Q WEN can offload that table to host memory and prefetch it asynchronously "
        + "during computation.",
        "Qwen can offload that table to host memory and prefetch it asynchronously "
        + "during computation.",
    ),
    (
        "97fcfd06/s10",
        "Deterministic addressing lets the runtime prefetch rows early, so transfer "
        + "latency stays hidden.",
        "Deterministic addressing lets the runtime prefetch rows early, so transfer "
        + "latency stays hidden.",
    ),
    (
        "9a2198cf/l1",
        "Some models store whole phrases, not just tokens: The trigram 'savings "
        + "account open' and the row it hashes to.",
        "Some models store whole phrases, not just tokens. The trigram savings, "
        + "account open, and the row it hashes to.",
    ),
    (
        "9a2198cf/l2",
        "A trigram is a short window of nearby words pointing at a memory slot.",
        "A trigram is a short window of nearby words pointing at a memory slot.",
    ),
    (
        "9a2198cf/l3",
        "The model is a tall column of layer boxes, each adding a vector.",
        "The model is a tall column of layer boxes, each adding a vector.",
    ),
    (
        "9a2198cf/l4",
        "Lookup memory is a side rail keyed by the token or hashed words.",
        "Look up memory is a side rail keyed by the token or hashed words.",
    ),
    (
        "9a2198cf/l5",
        "It drops that row into a few chosen boxes only, never into every box.",
        "It drops that row into a few chosen boxes only, never into every box.",
    ),
    (
        "9a2198cf/l6",
        "DeepSeek's version plugs the hashed rail into boxes two and fifteen, counted "
        + "from the bottom.",
        "DeepSeek's version plugs the hashed rail into boxes two and fifteen, counted "
        + "from the bottom.",
    ),
    (
        "9a2198cf/l7",
        "The trigram 'savings account open' and the row it hashes to arrive at both boxes.",
        "The trigram savings account open, and the row it hashes to arrive at both boxes.",
    ),
    (
        "9a2198cf/l8",
        "Those tables are huge, so rows sit in main memory, fetched ahead.",
        "Those tables are huge, so rows sit in main memory, fetched ahead.",
    ),
    (
        "9a2198cf/l9",
        "Q WEN plugs its table into box two only, so the fetch hides behind compute.",
        "QWEN plugs its table into box two only, so the fetch hides behind compute.",
    ),
    (
        "9a2198cf/l10",
        "The trigram 'savings account open' and the row it hashes to land where the list says.",
        "The trigram savings account open, and the row it hashes to land where the list says.",
    ),
    (
        "9a2198cf/l11",
        "Predict the boxes from the list, then move a plug and watch it land.",
        "Predict the boxes from the list, then move a plug and watch it land.",
    ),
    (
        "b105b3d8/l1",
        "Who picks the row address for New York City as three tokens, before the model runs?",
        "Who picks the row address for New York City as three tokens before the model runs?",
    ),
    (
        "b105b3d8/l2",
        "Hashing is a fixed formula that turns those tokens into a row address.",
        "Hashing is a fixed formula that turns those tokens into a row address.",
    ),
    (
        "b105b3d8/l3",
        "The written config only says which layer receives that row.",
        "The written config only says which layer receives that row.",
    ),
    (
        "b105b3d8/l4",
        "Beside the column of layers sits a lookup table, a grid of rows holding stored numbers.",
        "Beside the column of layers sits a lookup table, a grid of rows holding stored numbers.",
    ),
    (
        "b105b3d8/l5",
        "New York City as three tokens hashes into a row of that grid.",
        "New York City as three tokens hashes into a row of that grid.",
    ),
    (
        "b105b3d8/l6",
        "DeepSeek's paper puts its lookup tables into that column at layers two and "
        + "fifteen, counting from the first.",
        "DeepSeek's paper puts its lookup tables into that column at layers two and "
        + "fifteen, counting from the first.",
    ),
    (
        "b105b3d8/l7",
        "Q WEN reads New York City as three tokens at layer two as well.",
        "Q W E N reads New York City as three tokens at layer two as well.",
    ),
    (
        "b105b3d8/l8",
        "Both tables can also live in host memory, the machine's main memory, outside "
        + "the model's own memory.",
        "Both tables can also live in host memory, the machine's main memory, outside "
        + "the model's own memory.",
    ),
    (
        "b105b3d8/l9",
        "Because the address is known early, a prefetch step copies the row ahead of time.",
        "Because the address is known early, a prefetch step copies the row ahead of time.",
    ),
    (
        "b105b3d8/l10",
        "So predict: memory for New York City as three tokens widens the table grid, "
        + "not the column.",
        "So predict memory for New York City as three tokens widens the table grid, "
        + "not the column.",
    ),
    (
        "f90c09cf/l1",
        "'New York City' splits into three word pieces, each with a fixed row waiting "
        + "in a separate table.",
        "New York City splits into three word pieces, each with a fixed row waiting "
        + "in a separate table.",
    ),
    (
        "f90c09cf/l2",
        "A lookup table is memory keyed by word sequences, kept apart from the model's weights.",
        "A lookup table is memory keyed by word sequences, kept apart from the model's weights.",
    ),
    (
        "f90c09cf/l3",
        "Each row is a fixed guess for its word sequence, and nothing rewrites it.",
        "Each row is a fixed guess for its word sequence, and nothing rewrites it.",
    ),
    (
        "f90c09cf/l4",
        "A switch inside the model compares the row with the context and can silence "
        + "it if they disagree.",
        "A switch inside the model compares the row with the context and can silence "
        + "it if they disagree.",
    ),
    (
        "f90c09cf/l5",
        "DeepSeek's version puts two lookup tables at layers two and fifteen, "
        + "numbering from the bottom.",
        "DeepSeek's version puts two lookup tables at layers two and fifteen, "
        + "numbering from the bottom.",
    ),
    (
        "f90c09cf/l6",
        "'New York City' lands on that same fixed row there, and the switch checks it again.",
        "New York City lands on that same fixed row there, and the switch checks it again.",
    ),
    (
        "f90c09cf/l7",
        "Q WEN puts its table at layer two, so it can load a row while the first layer runs.",
        "Qwen puts its table at layer two, so it can load a row while the first layer runs.",
    ),
    (
        "f90c09cf/l8",
        "'New York City' arrives from slower memory while the opening layer computes.",
        "New York City arrives from slower memory, while the opening layer computes.",
    ),
    (
        "f90c09cf/l9",
        "A small Q WEN shares its word table between input and output; a larger Q WEN "
        + "keeps separate tables.",
        "A small QWEN shares its word table between input and output. A larger QWEN "
        + "keeps separate tables.",
    ),
    (
        "f90c09cf/l10",
        "Open a Q WEN config: can you predict which layer gets its 'New York City' row?",
        "Open a QWEN config. Can you predict which layer gets its New York City row?",
    ),
]

#: Tonight's false alarms: the voice said the script (or a reviewed variant),
#: but the old canonical_text compared identical words as different.
MUST_PASS_PAIRS = [
    # Hyphen + possessive: "En-gram's" was dropped by the tokenizer entirely.
    (
        "Doesn't En-gram's second layer earn its cost?",
        "Doesn't Engram's second layer earn its cost?",
    ),
    # Digit + scale word vs number words; ASR capitalisation is not meaning.
    (
        "DeepSeek's config lists two tables of about three hundred eighty-four million rows each.",
        "Deepseek's config lists two tables of about 384 million rows each.",
    ),
    # British/American spelling of the same word.
    (
        "concatenated with hashed bigram and trigram rows that include the neighbours.",
        "concatenated with hashed bigram and trigram rows that include the neighbors.",
    ),
]

#: Real differences: these MUST keep failing the word check.
REAL_DIFFERENCE_PAIRS = [
    # A different name is not a hyphenation of the same name.
    (
        "Doesn't En-gram's second layer earn its cost?",
        "Doesn't Graham's second layer earn its cost?",
    ),
    ("two tables", "three tables"),
    # A different scale word is a different number.
    ("384 million", "384 thousand"),
    # Engram and n-gram mean different things in our videos (glossary note).
    ("Engram", "n-gram"),
    # scenes/method-2 run-1937 l7: the recogniser really did hear "and" where
    # the script said "in" (warning: substituted expected 'in' (1), heard 'and' (1)).
    (
        "Now in 'I live in New York City' and 'I walked through New York City "
        "yesterday', the same ending appears.",
        "Now and I live in New York City, and I walked through New York City "
        "yesterday. The same ending appears.",
    ),
]


@pytest.mark.parametrize(("label", "expected", "heard"), REAL_DATA_PAIRS)
def test_real_data_pairs_still_pass(label, expected, heard):
    report = verify(expected, heard)
    assert report.ok, f"{label}: {report.to_dict()}"


@pytest.mark.parametrize(("expected", "heard"), MUST_PASS_PAIRS)
def test_tonight_false_alarms_pass(expected, heard):
    report = verify(expected, heard)
    assert report.ok, report.to_dict()


@pytest.mark.parametrize(("expected", "heard"), REAL_DIFFERENCE_PAIRS)
def test_real_differences_still_fail(expected, heard):
    assert not verify(expected, heard).ok
