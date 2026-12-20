"""Code checks kept by the orchestrator method (2026-12-17 07:40).

Gone with the old method: example-repetition, number-cue, gloss-cue and
first/last-line-overlap rules, and the plan's length limits. What stays is
what makes a script recordable and true: ``validate_screen_script`` (form and
claims, from the shared creative package), the qualified Engram/n-gram pair
rule, the recogniser simulation ``as_heard``, word-preservation comparison for the
split, and the distinctness check that keeps four treatments from being the
same script in another order.
"""

from __future__ import annotations

import difflib
import re

from studio.production.creative.claims import (
    _LAYER_ID_RE,
    _MODEL_INJECT_RE,
    _MODEL_VERSION_RE,
    _PERCENT_RE,
    _RAW_NUMBER_RE,
    _SCALE_WORD_RE,
    numeric_tokens,
    validate_screen_script,
)
from studio.production.creative.schemas import ScreenScript
from studio.production.media.script import words_of

from .schemas import CheckFault, DistinctnessFinding

#: Names that sound like another word in this script must stay on screen.
#: The 2026-12-19 voice lab (docs/research/2026-12-19-engram-vs-ngram-speech.md)
#: measured Engram spoken "EN gram" and n-gram spoken "n gram" as heard
#: distinctly by both recognisers (8/8 runs each), so the old entries that
#: folded both terms into one "engram" are retired: the glossary keeps the
#: spoken forms apart and ``homophone_pair_faults`` keeps the written
#: spellings apart. What stays is the reviewed confusion: the recogniser
#: drops the plural of "ID".
_HEARD_SUBSTITUTIONS = ((re.compile(r"\bids\b", re.I), "id"),)

#: Words that appear in every script on this topic; they cannot carry a
#: distinctness match on their own.
_GENERIC_EXAMPLE_WORDS = frozenset(
    """token tokens row rows table tables model models memory phrase phrases
    word words layer layers vector hash hashes hashed lookup config stack
    read reads writing written change changes moved moves same every each
    one two three first last next""".split()
)


def content_words(text: str) -> set[str]:
    """Lowercased content words for overlap comparisons."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if w not in _STOPWORDS and len(w) > 2}


_STOPWORDS = frozenset(
    """a an the and or but of in on at to for with without is are was were be
    been being this that these those it its as by from than then so if not no
    can could will would should may might must do does did done have has had
    how what when where which who whom whose why you your they them their we
    our one two three each every all any some more most less least very just
    only also into over under between across after before during while about
    around like unlike per""".split()
)


def as_heard(text: str) -> str:
    """Roughly what the speech recogniser hears: known confusions applied."""
    result = text
    for pattern, replacement in _HEARD_SUBSTITUTIONS:
        result = pattern.sub(replacement, result)
    return result


def spoken_words(text: str) -> list[str]:
    """Surface word tokens; the split comparison uses this on both sides."""
    return words_of(text)


def spoken_numbers(screen: ScreenScript) -> list[str]:
    numbers: list[str] = []
    for line in screen.lines:
        numbers.extend(numeric_tokens(line.text))
    return numbers


#: The Engram/n-gram sound rule (voice lab 2026-12-19,
#: docs/research/2026-12-19-engram-vs-ngram-speech.md): the two terms are
#: near-homophones - round-2 qwen3-asr heard "En-gram" as "n-gram" twice -
#: so a sentence that names both must tell them apart on the surface: Engram
#: is always "DeepSeek's Engram" (or "the Engram module"), and n-gram never
#: stands bare next to it ("n-gram lookup", "the n-gram table"). The
#: glossary keeps the spoken forms apart ("EN gram" vs "n gram"); this check
#: keeps the written sentence apart.
_ENGRAM_MENTION_RE = re.compile(r"\ben[-\u2011 ]?grams?\b", re.I)
_NGRAM_MENTION_RE = re.compile(r"\bn[-\u2011 ]?grams?\b", re.I)
#: The possessive that qualifies an Engram mention ("DeepSeek's Engram").
_ENGRAM_POSSESSIVE_RE = re.compile(r"deepseek['\u2019]s\s+$", re.I)
#: "Engram module" (with or without "the") qualifies the term.
_ENGRAM_MODULE_RE = re.compile(r"\s+module\b", re.I)
#: n-gram is qualified when one of these head nouns follows it; the term
#: then names a kind of lookup instead of standing for the thing itself.
_NGRAM_QUALIFIER_RE = re.compile(
    r"\s+(?:lookup|table|model|baseline|approach|scheme|window|count|counting)\b",
    re.I,
)


def homophone_pair_faults(text: str) -> list[CheckFault]:
    """Sentences that name Engram and n-gram without the qualifying forms.

    A sentence that names both terms must say "DeepSeek's Engram" (or "the
    Engram module") for Engram and never leave n-gram bare ("n-gram lookup",
    "the n-gram table"). Sentences naming only one term are not this rule's
    business: the glossary keeps the two spellings apart on their own. The
    faults join the truth check's faults so the one rewrite repairs them
    before narration (writer._check_one_draft).
    """
    faults: list[CheckFault] = []
    for sentence in split_sentences(text):
        ngram_spans = [m.span() for m in _NGRAM_MENTION_RE.finditer(sentence)]
        engram_spans = [
            m.span()
            for m in _ENGRAM_MENTION_RE.finditer(sentence)
            if not any(start < m.end() and m.start() < end for start, end in ngram_spans)
        ]
        if not ngram_spans or not engram_spans:
            continue
        lowered = sentence.lower()
        problems: list[str] = []
        for start, end in engram_spans:
            if not (
                _ENGRAM_POSSESSIVE_RE.search(lowered[:start])
                or _ENGRAM_MODULE_RE.match(lowered[end:])
            ):
                problems.append("Engram stands bare")
                break
        for _start, end in ngram_spans:
            if not _NGRAM_QUALIFIER_RE.match(lowered[end:]):
                problems.append("n-gram stands bare")
                break
        if problems:
            faults.append(
                CheckFault(
                    kind="A",
                    quote=sentence,
                    correction=(
                        "the two near-homophones collide in this sentence "
                        f'({", ".join(problems)}): say "DeepSeek\'s Engram" '
                        '(or "the Engram module") for Engram and never leave '
                        'n-gram bare; say "n-gram lookup" or "the n-gram '
                        'table"'
                    ),
                )
            )
    return faults


#: The shortest repeated clause the rule flags (seen live 2026-12-19: the
#: round-2 script said "..., but they differ in how they gate." and then
#: "But they differ in how they gate." - the same clause word for word, and
#: the script checks missed it).
_REPEATED_CLAUSE_MIN_WORDS = 5


def _clause_words(sentence: str) -> list[str]:
    """Normalised words: lowercased, punctuation dropped, order and stopwords kept."""
    return re.findall(r"[a-z0-9]+", sentence.lower())


def _longest_common_run(left: list[str], right: list[str]) -> list[str]:
    """The longest contiguous word run the two lists share (difflib, no autojunk)."""
    match = difflib.SequenceMatcher(None, left, right, autojunk=False).find_longest_match(
        0, len(left), 0, len(right)
    )
    return left[match.a : match.a + match.size]


def repeated_clause_faults(text: str) -> list[CheckFault]:
    """A sentence that repeats a clause of the previous sentence (five words or more).

    The normalised words of a sentence and of the one before it share at
    least five words in a row: the narration says the same clause twice in a
    row (seen live 2026-12-19: "..., but they differ in how they gate."
    followed by "But they differ in how they gate."). The fault joins the
    truth check's faults so the ONE rewrite repairs it before narration
    (writer._check_one_draft), like ``homophone_pair_faults``.
    """
    faults: list[CheckFault] = []
    previous: list[str] = []
    for sentence in split_sentences(text):
        words = _clause_words(sentence)
        if previous and words:
            run = _longest_common_run(previous, words)
            if len(run) >= _REPEATED_CLAUSE_MIN_WORDS:
                faults.append(
                    CheckFault(
                        kind="A",
                        quote=sentence,
                        correction=(
                            "this sentence repeats a clause of the previous one "
                            f'("{" ".join(run)}") word for word; say the new '
                            "idea once instead of repeating the clause"
                        ),
                    )
                )
        previous = words
    return faults


def _sentence_word_spans(sentence: str) -> list[re.Match[str]]:
    """The character spans of the sentence's normalised words, in order.

    ``_clause_words`` finds the same words with ``findall``, so the k-th match
    is the k-th word: a run of words maps back to one character span.
    """
    return list(re.finditer(r"[a-z0-9]+", sentence, re.IGNORECASE))


def _tidy_repaired(text: str) -> str:
    """The small punctuation/whitespace fixes a cut needs.

    Cutting a clause out of a sentence leaves artefacts like ", ," or a double
    space, and a sentence that lost its first words starts lower case. The
    fixes are deterministic and never add or drop a word.
    """
    result = re.sub(r"\s+,", ",", text)
    result = re.sub(r"\s+\.", ".", result)
    result = re.sub(r"\s+;", ";", result)
    result = re.sub(r",\s*,", ",", result)
    result = re.sub(r"\s{2,}", " ", result)
    result = result.strip().lstrip(",;: ")
    if result:
        result = result[0].upper() + result[1:]
    return result


#: The characters a sentence split may end with beyond the sentence itself:
#: whitespace, quotes and brackets (``_SENTENCE_SPLIT_RE`` consumes them).
_SENTENCE_TAIL_RE = re.compile(r"[\s\"')\]]+$")


def _trim_repeated_clause(sentence: str, run: list[str]) -> str | None:
    """The sentence with the repeated clause cut out, or None when too little is left.

    The clause is the contiguous word run the sentence shares with the previous
    one; its character span is removed and the remainder tidied. A sentence
    left with fewer than three words is not worth keeping as a fragment: the
    caller drops the whole sentence instead.
    """
    words = _clause_words(sentence)
    spans = _sentence_word_spans(sentence)
    width = len(run)
    start = next(
        (index for index in range(len(words) - width + 1) if words[index : index + width] == run),
        None,
    )
    if start is None or start + width > len(spans):
        return None
    kept = sentence[: spans[start].start()] + sentence[spans[start + width - 1].end() :]
    trimmed = _tidy_repaired(kept)
    return trimmed if len(_clause_words(trimmed)) >= 3 else None


def repair_repeated_clauses(screen: ScreenScript) -> tuple[ScreenScript, list[dict[str, str]]]:
    """The repeated-clause rule over a WHOLE finished script, as a minimal edit.

    ``repeated_clause_faults`` runs while a script is written; a revision keeps
    unchanged lines and never checks them, so a clause the base script repeated
    survived every revision (seen live 2026-12-19: "..., but they differ in how
    they gate." followed by "But they differ in how they gate."). This applies
    the smallest edit that says the idea once:

    - a sentence whose words are exactly the repeated clause is dropped (the
      whole line when that is its only sentence);
    - otherwise the clause is cut out of the sentence and the remainder kept
      when at least three words survive.

    A sentence that does not sit wholly inside one line's text (a line without
    terminal punctuation) is left alone: no edit here is worth guessing at.
    Markers that name a dropped line go with it. The answer is
    ``(script, repairs)``; a script that cannot be repaired safely, or whose
    repair would not validate, comes back unchanged with no repairs.
    """
    lines = screen.lines
    if len(lines) < 2:
        return screen, []
    texts = [line.text.strip() for line in lines]
    joined = " ".join(texts)
    offsets: list[int] = []
    cursor = 0
    for text in texts:
        offsets.append(cursor)
        cursor += len(text) + 1
    # One entry per faulty sentence: (start in joined, sentence, run, line).
    faulty: list[tuple[int, str, list[str], int]] = []
    previous: list[str] = []
    start = 0
    for piece in split_sentences(joined):
        end = start + len(piece)
        words = _clause_words(piece)
        if previous and words:
            run = _longest_common_run(previous, words)
            if len(run) >= _REPEATED_CLAUSE_MIN_WORDS:
                line_index = max(i for i, offset in enumerate(offsets) if offset <= start)
                faulty.append((start, piece, run, line_index))
        previous = words
        start = end
    if not faulty:
        return screen, []
    # Per line, the edits in position order; applied back to front so one
    # edit never shifts the position of another in the same line.
    by_line: dict[int, list[tuple[int, str, list[str]]]] = {}
    for piece_start, piece, run, line_index in faulty:
        by_line.setdefault(line_index, []).append((piece_start - offsets[line_index], piece, run))
    new_texts: list[str | None] = list(texts)
    repairs: list[dict[str, str]] = []
    for line_index, edits in by_line.items():
        text = texts[line_index]
        line_id = lines[line_index].id
        for local_start, piece, run in sorted(edits, key=lambda item: item[0], reverse=True):
            current = new_texts[line_index]
            if current is None:
                continue
            content = _SENTENCE_TAIL_RE.sub("", piece)
            # The sentence must sit wholly inside this line's text: a piece
            # whose words reach past the line continues into the next line (a
            # line without terminal punctuation), and no minimal edit is safe
            # there.
            if not content or current[local_start : local_start + len(content)] != content:
                continue
            words = _clause_words(content)
            if words == run:
                replacement = ""
                action = "dropped"
            else:
                trimmed = _trim_repeated_clause(content, run)
                if trimmed is None:
                    replacement = ""
                    action = "dropped"
                else:
                    replacement = trimmed
                    action = "trimmed"
            edited = current[:local_start] + replacement + current[local_start + len(content) :]
            edited = re.sub(r"\s{2,}", " ", edited).strip()
            new_texts[line_index] = edited or None
            repairs.append(
                {
                    "line_id": line_id,
                    "action": action,
                    "sentence": " ".join(content.split()),
                    "clause": " ".join(run),
                }
            )
    kept = [(index, text) for index, text in enumerate(new_texts) if text]
    if not kept or not repairs:
        return screen, []
    dropped_ids = {lines[index].id for index in range(len(lines)) if new_texts[index] is None}
    try:
        new_lines = [lines[index].model_copy(update={"text": text}) for index, text in kept]
        candidate = screen.model_copy(
            update={
                "lines": new_lines,
                "markers": [
                    marker for marker in screen.markers if marker.line_id not in dropped_ids
                ],
            }
        )
        ScreenScript.model_validate(candidate.model_dump())
    except ValueError:
        return screen, []
    return candidate, repairs


def validate_quality(screen: ScreenScript, ledger: dict[str, dict]) -> list[str]:
    """The only refusal gate: form and claims.

    The Engram/n-gram ban this gate used to add is retired (2026-12-19: the
    voice lab measured the spoken forms "EN gram" and "n gram" as heard
    distinctly by both recognisers, docs/research/2026-12-19-engram-vs-ngram-
    speech.md). ``homophone_pair_faults`` is the surviving rule for the two
    terms; it joins the truth check's faults so the one rewrite repairs a
    bare pair before narration, and a pronunciation finding never refuses a
    script (orchestrator 09:10).
    """
    return validate_screen_script(screen, ledger)


#: Split only here (orchestrator 09:20): a terminal ``. ? !`` that is NOT
#: inside a number or version (never after a digit, so "V4.1" and "3.5" stay
#: whole), optionally followed by closing quotes or brackets, then whitespace,
#: then an optional opening quote/bracket and a capital, digit or quote that
#: starts a sentence. A quote ending in a full stop ("Wales. \"Without help")
#: splits after the quote, so no loose mark is left behind.
_SENTENCE_SPLIT_RE = re.compile(
    r"(?<!\d)"
    r"[.!?]"
    r"[\s\"')\]]+"
    r"(?=\s*"
    r"[\"'(\[]*"
    r"[A-Z0-9])"
)


def split_sentences(text: str) -> list[str]:
    """The finished text cut at sentence starts; the pieces are exact slices.

    Joining the returned pieces reproduces the input character by character
    (for text that does not end in whitespace). No word, mark or space is
    dropped, so the caller can compare or rejoin without loss.
    """
    pieces: list[str] = []
    start = 0
    for match in _SENTENCE_SPLIT_RE.finditer(text):
        pieces.append(text[start : match.end()])
        start = match.end()
    pieces.append(text[start:])
    return [piece for piece in pieces if piece.strip()]


#: The schema's hard limit on one spoken line (ScriptLine.text). A sentence
#: past this cannot be one line, so it is the only thing cut at spaces.
_MAX_LINE_CHARS = 220


def _chunk_at_spaces(sentence: str, max_words: int, max_chars: int) -> list[str]:
    """Last resort for a very long sentence: cut at spaces, exact slices.

    Each piece holds at most ``max_words`` words and stays within
    ``max_chars``. Pieces are exact contiguous slices, so joining them gives
    the sentence back character by character.
    """
    pieces: list[str] = []
    start = 0
    words = 0
    chars = 0
    for match in re.finditer(r"\S+\s*", sentence):
        added = len(match.group(0))
        if words > 0 and (words >= max_words or chars + added > max_chars):
            pieces.append(sentence[start : match.start()])
            start = match.start()
            words = 0
            chars = 0
        words += 1
        chars += added
    if start < len(sentence):
        pieces.append(sentence[start:])
    return [piece for piece in pieces if piece.strip()]


def cut_to_lines(text: str, *, max_words: int = 32) -> list[str]:
    """Numbered lines the model may only group, never rewrite.

    A line is a COMPLETE sentence: the text is split only at sentence ends,
    never at a comma, semicolon, colon or dash, so no line begins in the
    middle of a sentence (orchestrator 10:30). A sentence that cannot fit the
    schema's one-line limit (``_MAX_LINE_CHARS``) is the only thing cut at
    spaces, as a last resort. Every line is an exact contiguous slice of the
    input, so joining the lines reproduces the stripped text character by
    character.
    """
    stripped = text.strip()
    if not stripped:
        return []
    lines: list[str] = []
    for sentence in split_sentences(stripped):
        if not sentence.strip():
            continue
        if len(sentence) > _MAX_LINE_CHARS or len(spoken_words(sentence)) > max_words * 2:
            lines.extend(_chunk_at_spaces(sentence, max_words, _MAX_LINE_CHARS))
        else:
            lines.append(sentence)
    return [line for line in lines if line.strip()]


def words_preserved(original: str, screen: ScreenScript) -> bool:
    """Code comparison: the split may divide words, never change them."""
    got: list[str] = []
    for line in sorted(screen.lines, key=lambda item: item.id):
        got.extend(spoken_words(line.text))
    return got == spoken_words(original)


def speakability_faults(text: str) -> list[CheckFault]:
    """Sentences the voice cannot speak cleanly, with the fix in the correction.

    These are the claim-module's spoken-form rules applied to the finished
    text before the split, so one targeted repair can fix them instead of the
    form gate refusing the whole script. The n-gram ban is not among them:
    the 2026-12-19 voice lab measured "n gram" as heard distinctly from
    "EN gram" (docs/research/2026-12-19-engram-vs-ngram-speech.md), and
    ``homophone_pair_faults`` is the surviving rule for the two terms.
    """
    checks = (
        (
            _LAYER_ID_RE,
            "avoid 'ID'/'IDs' in narration; the recogniser drops the plural. "
            "Say 'layer numbers' or 'token numbers' instead",
        ),
        (
            _MODEL_INJECT_RE,
            "'injects' is pronounced ambiguously by the voice; say 'places' or 'puts' instead",
        ),
        (
            _MODEL_VERSION_RE,
            "long model-version strings are hard to speak and verify; use the short name",
        ),
        (
            _SCALE_WORD_RE,
            "scale words like '51 billion' are normalised inconsistently; use a "
            "short number with its unit",
        ),
        (
            _PERCENT_RE,
            "avoid percent signs or 'percent' in narration; state the relation without the number",
        ),
    )
    faults: list[CheckFault] = []
    for sentence in split_sentences(text):
        for pattern, why in checks:
            if pattern.search(sentence):
                faults.append(CheckFault(kind="A", quote=sentence, correction=why))
                break
        for match in _RAW_NUMBER_RE.finditer(sentence):
            raw = match.group(1).rstrip(".")
            digits = raw.replace(",", "").replace(".", "")
            if "," in raw or len(digits) >= 4:
                faults.append(
                    CheckFault(
                        kind="A",
                        quote=sentence,
                        correction=(
                            f"the number {raw} is hard to speak and verify; round "
                            "it and compare it, or move the exact value on screen"
                        ),
                    )
                )
                break
    return faults


def distinctness_report(texts: list[tuple[str, str]]) -> list[DistinctnessFinding]:
    """Compare finished scripts: the same facts in another order is a finding.

    Each entry is (label, spoken text). Whole-text content-word overlap of at
    least 0.7 means the two scripts are the same script; the four treatments
    must differ in problem, example or object, not reorder the same facts.
    """
    findings: list[DistinctnessFinding] = []
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            label_a, text_a = texts[i]
            label_b, text_b = texts[j]
            words_a = content_words(text_a) - _GENERIC_EXAMPLE_WORDS
            words_b = content_words(text_b) - _GENERIC_EXAMPLE_WORDS
            if not words_a or not words_b:
                continue
            overlap = len(words_a & words_b) / len(words_a | words_b)
            if overlap >= 0.7:
                findings.append(
                    DistinctnessFinding(
                        labels=(label_a, label_b),
                        dimension="text",
                        overlap=round(overlap, 2),
                        detail=(
                            f"{label_a} and {label_b} are the same script "
                            f"(word overlap {overlap:.0%}); treatments must differ "
                            "in problem, example or object, not reorder facts"
                        ),
                    )
                )
    return findings


def is_identical_pair(finding: DistinctnessFinding) -> bool:
    return finding.overlap >= 0.95


#: Old-method line warnings the orchestrator deleted (09:20): they belong to
#: the counting method and are not stored at all.
DELETED_WARNING_MARKERS = (
    "write exactly one sentence",
    "the script has ",
    "keep lines",
)


def classify_form_error(error: str) -> str:
    """What happens to a form error: ``code_repair``, ``model_repair`` or ``warning``.

    Orchestrator 09:10: no wording, pronunciation, length or style finding
    may ever end in "no script". Where the rule already names the replacement
    (ambiguous pronunciation, long model-version strings) code replaces the
    words; otherwise one small model call repairs just that sentence; if that
    does not fix it the sentence stays and a warning is stored. The only two
    refusals are structural: no usable model answer at all, and no line with
    any claim behind it.
    """
    lowered = error.lower()
    if "pronounced ambiguously" in lowered or "model-version string" in lowered:
        return "code_repair"
    if "claim id" in lowered and "not in the claim ledger" in lowered:
        return "code_repair"
    if (
        "'id'" in lowered
        or "percent" in lowered
        or "scale word" in lowered
        or "hard to speak and verify" in lowered
        or "does not occur in any claim" in lowered
    ):
        return "model_repair"
    return "warning"


def form_error_buckets(errors: list[str]) -> tuple[list[str], list[str]]:
    """Split validation errors into (deleted old-method warnings, warnings).

    Every remaining error is a warning: form findings never refuse a finished
    script any more (orchestrator 09:10), and the two old-method line warning
    classes are deleted (orchestrator 09:20).
    """
    deleted: list[str] = []
    warnings: list[str] = []
    for error in errors:
        if any(marker in error for marker in DELETED_WARNING_MARKERS):
            deleted.append(error)
        else:
            warnings.append(error)
    return deleted, warnings


# ------------------------------------------------- numbers and comparison (14:15)

#: Number words a spoken script may use (14:15 point 1).
_NUMBER_WORDS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    "hundred": 100,
    "thousand": 1000,
    "million": 1000000,
    "billion": 1000000000,
}

_WORDS = "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True))
#: A number expression: digits (commas allowed) or number words joined with
#: hyphens, spaces or "and" ("twenty-four", "two hundred and one").
_NUMBER_RE = re.compile(rf"\b\d[\d,]*\b|\b(?:{_WORDS})(?:[- ](?:{_WORDS}|and))*\b", re.I)
#: A range: "four or five" (the checker must see both ends).
_RANGE_RE = re.compile(rf"\b(?:{_WORDS}|\d[\d,]*)\s+or\s+(?:{_WORDS}|\d[\d,]*)\b", re.I)
_QUOTED_RE = re.compile(r'"[^"]*"|\'[^\']*\'')


def _word_value(tokens: list[str]) -> int | None:
    """The value of one word-number expression, or None when it does not parse."""
    total = 0
    current = 0
    seen = False
    for token in tokens:
        if token == "and":
            continue
        value = _NUMBER_WORDS.get(token)
        if value is None:
            return None
        seen = True
        if value >= 100:
            total += (current or 1) * value
            current = 0
        else:
            current += value
    return (total + current) if seen else None


def _expression_values(expression: str) -> set[int]:
    """Every integer value one number expression can stand for."""
    expression = expression.strip().strip(",").strip()
    if not expression:
        return set()
    if expression.replace(",", "").isdigit():
        return {int(expression.replace(",", ""))}
    low = expression.lower()
    if " or " in low:
        left, _, right = low.partition(" or ")
        return _expression_values(left) | _expression_values(right)
    tokens = [t for t in re.split(r"[- ]+", low) if t]
    value = _word_value(tokens)
    return {value} if value is not None else set()


def ungrounded_numbers(text: str, facts: list[tuple[str, str]]) -> list[str]:
    """Numbers in the text that stand in no fact (orchestrator 14:15 point 1).

    Digits and number words, also ranges ("four or five"); a single number is
    grounded when its value is in any fact, a range only when every end is.
    Numbers inside quotation marks belong to an example and are left out, as
    is "one" (a pronoun in speech) and a small number the text counts itself
    (an example of two quoted words may say "two tokens"). The result is a
    HINT for the one check, never a refusal: the checker decides.
    """
    grounded: set[int] = set()
    for _claim_id, fact in facts:
        for match in list(_NUMBER_RE.finditer(fact)) + list(_RANGE_RE.finditer(fact)):
            grounded |= _expression_values(match.group(0))
    quoted = [span for span in _QUOTED_RE.finditer(text)]
    quoted_words = len(quoted)
    out: list[str] = []
    for match in list(_RANGE_RE.finditer(text)) + list(_NUMBER_RE.finditer(text)):
        raw = " ".join(match.group(0).lower().split())
        if raw in out or any(raw in added for added in out):
            continue  # already listed, or part of a listed range
        start, end = match.span()
        if any(span.start() <= start < span.end() for span in quoted):
            continue  # part of a quoted example
        values = _expression_values(match.group(0))
        if not values:
            continue
        if values <= grounded:
            continue
        if len(values) == 1:
            value = next(iter(values))
            if value == 1:
                continue  # "one" is a pronoun in speech
            if value <= quoted_words and _QUOTED_RE.search(text):
                continue  # the text counts its own quoted words
        out.append(raw)
    return out


#: General comparison words (14:15 point 3): nothing about any topic.
_COMPARISON_WORDS = ("same", "differ", "different", "compare", "or not")


def marks_comparison(questions: list[dict], index: int) -> bool:
    """Is video ``index`` (0-based) THE comparison video of the division?

    The division marks it when a question mapped to that video asks whether
    two things are the same or differ (orchestrator 14:15 point 3).
    """
    for question in questions:
        try:
            video = int(question.get("video", 0))
        except (TypeError, ValueError):
            continue
        if video != index + 1:
            continue
        text = str(question.get("question", "")).lower()
        if any(word in text for word in _COMPARISON_WORDS):
            return True
    return False
