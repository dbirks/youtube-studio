"""Code checks for the creative script: claims, numbers, opening, and length.

A factual sentence must name claim ids from the project ledger (each script
line requires ``claim_ids``); every numeric token in the sentence must occur
in at least one of the claims it cites (compared as normalized digit strings,
e.g. ``202,758,032,400`` and ``202758032400`` match, but a rounded or invented
number does not). Errors are plain sentences the script model can repair.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from studio.production.creative.config import MAX_DURATION_S, MIN_DURATION_S
from studio.production.creative.schemas import ScreenScript
from studio.production.media.script import (
    estimated_total_s,
    phrase_positions,
    validate_script,
    words_of,
)

_NUMBER_RE = re.compile(r"(?<![\w-])(\d[\d,]*(?:\.\d+)?)(?:\s?%|%)?")
_GREETING_RE = re.compile(
    r"^(hi|hello|hey|welcome|good (morning|evening|afternoon)|howdy|greetings)\b",
    re.I,
)
_RAW_NUMBER_RE = re.compile(r"(?<![\w-])(\d[\d,]*(?:\.\d+)?)")
_MODEL_VERSION_RE = re.compile(
    r"\b(?:DeepSeek[-.][A-Za-z0-9.]+|Qwen\d[A-Za-z0-9.-]*|Gemma\s?\d|GPT-?\d)\b"
)
_NGRAM_RE = re.compile(r"\bn[ -]?grams?\b", re.I)
_LAYER_ID_RE = re.compile(r"\bids?\b", re.I)
_SCALE_WORD_RE = re.compile(r"\d\s*(?:billion|million|trillion|thousand)\b", re.I)
_PERCENT_RE = re.compile(r"%|\bpercent\b|\bper cent\b", re.I)
_MODEL_INJECT_RE = re.compile(r"\b(?:DeepSeek|Qwen)\s+(?:injects?|inserts?)\b")
_SENTENCE_END_RE = re.compile(r"[.!?](?=\s|$)")
_SURPRISE_CUES = (
    "only",
    "instead",
    "but ",
    "despite",
    "not ",
    "never",
    "almost",
    "half",
    "small",
    "large",
    "few",
    "fails",
    "costs",
    "hides",
    "zero",
    "each",
)

#: Rough estimate window: measured duration is checked after ``time()`` too.
MIN_ESTIMATE_S = MIN_DURATION_S - 3.0
MAX_ESTIMATE_S = MAX_DURATION_S + 8.0


def numeric_tokens(text: str) -> list[str]:
    """Normalized numeric strings found in *text*, preserving decimals."""
    values: list[str] = []
    for match in _NUMBER_RE.finditer(text):
        raw = match.group(1).replace(",", "")
        if raw.endswith("."):
            raw = raw[:-1]
        if raw:
            values.append(raw)
    return values


def _claim_number_pool(claim_ids: Iterable[str], ledger: dict[str, dict]) -> set[str]:
    pool: set[str] = set()
    for claim_id in claim_ids:
        claim = ledger.get(claim_id)
        if claim is None:
            continue
        pool.update(numeric_tokens(str(claim.get("text", ""))))
        pool.update(numeric_tokens(str(claim.get("quote") or "")))
    return pool


def validate_screen_script(screen: ScreenScript, ledger: dict[str, dict]) -> list[str]:
    """Return plain-sentence errors; empty means the script passes every rule."""
    errors: list[str] = []
    known_scenes = {scene.id for scene in screen.scenes}
    known_lines = {line.id for line in screen.lines}
    known_claims = set(ledger)

    for line in screen.lines:
        where = f"line '{line.id}'"
        if line.scene_id not in known_scenes:
            errors.append(
                f"{where} refers to scene '{line.scene_id}', which is not in the script scenes"
            )
        for claim_id in line.claim_ids:
            if claim_id not in known_claims:
                errors.append(
                    f"{where}: claim id '{claim_id}' is not in the claim ledger "
                    f"(valid ids: {', '.join(sorted(known_claims)[:40])})"
                )
        pool = _claim_number_pool(line.claim_ids, ledger)
        for number in numeric_tokens(line.text):
            if number not in pool:
                errors.append(
                    f"{where}: the number {number} does not occur in any claim it cites "
                    f"({', '.join(line.claim_ids)}); remove or round it, or cite a claim "
                    "whose text contains that number"
                )
        for raw_match in _RAW_NUMBER_RE.finditer(line.text):
            raw = raw_match.group(1).rstrip(".")
            digits = raw.replace(",", "").replace(".", "")
            if "," in raw or len(digits) >= 4:
                errors.append(
                    f"{where}: the number {raw} is hard to speak and verify in narration; "
                    "replace it with a short claim number of at most three digits (no comma "
                    "separators), or describe the relation without the number"
                )
        version_match = _MODEL_VERSION_RE.search(line.text)
        if version_match:
            errors.append(
                f"{where}: '{version_match.group(0)}' is a long model-version string; use "
                "the short name DeepSeek or Qwen so narration and word checks stay clear"
            )
        if _NGRAM_RE.search(line.text):
            errors.append(
                f"{where}: never write 'n-gram' or 'n-grams' in narration; the recogniser "
                "hears 'engram'. Say 'token pairs', 'token windows', or 'a hashed lookup' "
                "instead (facts can still cite n-gram claims)"
            )
        if _LAYER_ID_RE.search(line.text):
            errors.append(
                f"{where}: avoid the abbreviation 'ID'/'IDs' in narration; the recogniser "
                "drops the plural. Say 'layer numbers', 'layer list' or 'token numbers' instead"
            )
        scale_match = _SCALE_WORD_RE.search(line.text)
        if scale_match:
            errors.append(
                f"{where}: '{scale_match.group(0)}' is a scale word the recogniser "
                "normalises inconsistently; omit the large quantity or use a short claim "
                "number with its unit"
            )
        if _PERCENT_RE.search(line.text):
            errors.append(
                f"{where}: avoid percent signs or 'percent' in narration (recogniser "
                "normalises them inconsistently); omit that percentage from the line and "
                "state the relation without the number, or choose a different claim"
            )
        inject_match = _MODEL_INJECT_RE.search(line.text)
        if inject_match:
            errors.append(
                f"{where}: '{inject_match.group(0)}' is pronounced ambiguously by the voice "
                "(heard as 'seek in Jack's'); say 'places' or 'puts' instead"
            )
        sentence_count = len(_SENTENCE_END_RE.findall(line.text))
        if sentence_count != 1:
            errors.append(
                f"{where}: write exactly one sentence on this line (one terminal . ? or !); "
                f"found {sentence_count}"
            )
    for scene in screen.scenes:
        if scene.id not in {line.scene_id for line in screen.lines}:
            errors.append(f"scene '{scene.id}' has no lines; every scene needs at least one")

    if not 8 <= len(screen.lines) <= 12:
        errors.append(
            f"the script has {len(screen.lines)} lines; write 8 to 10 lines (at most 12), "
            "each 14 to 22 words, so narration cues stay readable and timed cleanly"
        )
    for line in screen.lines:
        count = len(words_of(line.text))
        if count < 10 or count > 32:
            errors.append(
                f"line '{line.id}' has {count} words; keep lines 14 to 22 words "
                "(at least 10, at most 32) so speech and captions pace cleanly"
            )
    first = screen.lines[0].text.strip() if screen.lines else ""
    if _GREETING_RE.match(first):
        errors.append(
            "the script opens with a greeting; open directly with the question or the "
            "surprising fact instead"
        )
    lowered = first.lower()
    if not ("?" in first or numeric_tokens(first) or any(cue in lowered for cue in _SURPRISE_CUES)):
        errors.append(
            "the first line must open with the question or a surprising concrete fact "
            "(a question mark, a number, or a surprising contrast)"
        )

    for marker in screen.markers:
        if marker.line_id not in known_lines:
            errors.append(
                f"marker '{marker.name}' refers to line '{marker.line_id}', "
                "which is not in the script lines"
            )
            continue
        line = next(line for line in screen.lines if line.id == marker.line_id)
        positions = phrase_positions(line.text, marker.phrase)
        if not positions:
            errors.append(
                f"marker '{marker.name}': the phrase '{marker.phrase}' does not occur "
                f"in line '{line.id}'"
            )
        elif len(positions) > 1 and marker.occurrence is None:
            errors.append(
                f"marker '{marker.name}': phrase occurs {len(positions)} times; set "
                f"occurrence 1..{len(positions)}"
            )

    script = _media_from_screen_quiet(screen)
    errors.extend(validate_script(script))
    estimate = estimated_total_s(script)
    if estimate < MIN_ESTIMATE_S or estimate > MAX_ESTIMATE_S:
        errors.append(
            f"the script estimates to {estimate:.1f} s of narration; write enough for "
            f"a measured duration between {MIN_DURATION_S:.0f} and {MAX_DURATION_S:.0f} "
            "seconds"
        )
    return errors


def _media_from_screen_quiet(screen: ScreenScript):
    from studio.production.creative.schemas import screen_to_media_script

    return screen_to_media_script(screen)


def script_text(screen: ScreenScript) -> str:
    """Plain spoken script text for the critique call (no ids, no metadata)."""
    return " ".join(line.text.strip() for line in screen.lines)


def ledger_prompt(ledger: dict[str, dict]) -> str:
    """Readable claim ledger block for the script model."""
    lines: list[str] = []
    for claim_id, claim in ledger.items():
        status = claim.get("status", "assumed")
        text = str(claim.get("text", "")).strip()
        quote = str(claim.get("quote") or "").strip()
        lines.append(f"- id: {claim_id} [{status}] {text}")
        if quote:
            lines.append(f"  quote: {quote[:500]}")
    return "\n".join(lines)


def word_count(screen: ScreenScript) -> int:
    return sum(len(words_of(line.text)) for line in screen.lines)
