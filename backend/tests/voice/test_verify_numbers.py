"""Number lists, acronyms and negations the word check must get right."""

import pytest

from studio.voice.textnorm import canonical_text
from studio.voice.verify import verify

# (expected spoken text, text heard, should pass)
CASES = [
    ("the last two, three and four tokens", "the last 2, 3 and 4 tokens", True),
    ("the last two, three and four tokens", "the last nine tokens", False),
    ("layers one and two", "layers three", False),
    ("layers one and two", "layers 1 and 2", True),
    ("one point is clear", "one is clear", False),
    ("a K V cache", "a KV cache", True),
    ("uses an A P I", "uses an API", True),
    ("A K V cache", "A KV cache", True),
    ("two hundred sixty-two thousand, one hundred forty-four rows", "262,144 rows", True),
    ("two hundred sixty-two thousand, one hundred forty-four rows", "262,143 rows", False),
    ("two point five gigabytes", "2.5 gigabytes", True),
    ("two point five gigabytes", "25 gigabytes", False),
    ("two five", "25", False),
    ("twenty five", "25", True),
    ("one hundred and five", "105", True),
    ("layers one and fourteen", "layers 1 and 14", True),
    ("F P eight I N T four", "FP8INT4", True),
    ("F P eight", "FP4", False),
    ("it is not free", "it is free", False),
    ("it can't move", "it can move", False),
    ("forty-one gigabytes", "41 gigabytes", True),
    ("forty-one gigabytes", "40 gigabytes", False),
    ("two thousand twenty-six", "2026", True),
    ("zero point zero six percent", "0.06 percent", True),
    ("zero point zero six percent", "0.6 percent", False),
    ("En-gram", "n-gram", False),
]


@pytest.mark.parametrize(("expected", "heard", "passes"), CASES)
def test_word_check(expected, heard, passes):
    assert verify(expected, heard).ok is passes


def test_every_number_up_to_a_million_is_read_back():
    ones = "zero one two three four five six seven eight nine ten eleven twelve thirteen".split()
    ones += "fourteen fifteen sixteen seventeen eighteen nineteen".split()
    tens = "x x twenty thirty forty fifty sixty seventy eighty ninety".split()

    def say(n):
        if n < 20:
            return ones[n]
        if n < 100:
            return tens[n // 10] + (f"-{ones[n % 10]}" if n % 10 else "")
        if n < 1000:
            return f"{ones[n // 100]} hundred" + (f" {say(n % 100)}" if n % 100 else "")
        return f"{say(n // 1000)} thousand" + (f", {say(n % 1000)}" if n % 1000 else "")

    for n in [*range(0, 3000), *range(3000, 1_000_000, 997)]:
        assert canonical_text(say(n)) == str(n)
