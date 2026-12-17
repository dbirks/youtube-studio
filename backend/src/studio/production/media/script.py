"""Typed, versioned script input and validation with plain-sentence errors.

The creative half of production produces a ``Script`` (segments, scenes,
markers, voice profile) and one ``scene.ts`` string; this module validates
them before any inference is spent. Every validation error is a plain
sentence a language model can act on (see ``validate_script``); the task
requires at least: an unknown scene id, a phrase that is not in its segment,
a phrase that occurs twice without an occurrence number, a segment over 220
characters, and a total estimated time over 170 s.

The estimated time uses a fixed rough speaking rate
(``ESTIMATED_WORDS_PER_S``) plus each segment's ``pause_after_ms``; it is a
guard rail, not a measurement (``time()`` measures for real).
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError

#: Hard cap on one segment's written length (task requirement).
MAX_SEGMENT_CHARS = 220
#: Hard cap on the script's total estimated narration time (task requirement).
MAX_TOTAL_ESTIMATE_S = 170.0
#: Rough speaking rate for the total-time estimate (words per second, ~156 wpm).
ESTIMATED_WORDS_PER_S = 2.6
#: Default silence after a segment when the script does not set one.
DEFAULT_PAUSE_AFTER_MS = 300

_WORD_SPLIT_RE = re.compile(r"\S+")
#: Punctuation that may wrap a word without being part of it.
_WRAP = ".,;:!?\"'()[]{}…—–-"


class ScriptValidationError(Exception):
    """Plain-sentence validation failures; ``messages`` lists each sentence."""

    def __init__(self, messages: list[str]) -> None:
        self.messages = list(messages)
        super().__init__(" ".join(self.messages) or "the script is not valid")


class VoiceInfo(BaseModel):
    """Voice profile for narration synthesis."""

    model: str = "kokoro-82m"
    voice: str = "af_heart"
    sample_rate: int = 24000
    speed: float = 1.0


class ScriptScene(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str = ""
    #: What the scene shows on screen (creative layer).
    showing: str = ""
    #: What the scene simplifies away (creative layer).
    simplifies: str = ""


class ScriptSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    written: str
    scene_id: str
    claim_ids: list[str] = Field(default_factory=list)
    pause_after_ms: int = DEFAULT_PAUSE_AFTER_MS


class ScriptMarker(BaseModel):
    """A semantic time: the start of ``phrase`` as spoken in its segment."""

    model_config = ConfigDict(extra="forbid")

    name: str
    segment_id: str
    phrase: str
    #: 1-based pick when the phrase occurs more than once in the segment.
    occurrence: int | None = None


class Script(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    language: str = "en"
    voice: VoiceInfo = Field(default_factory=VoiceInfo)
    segments: list[ScriptSegment]
    scenes: list[ScriptScene]
    markers: list[ScriptMarker] = Field(default_factory=list)


class CueRow(BaseModel):
    """One caption cue in milliseconds (Revision contract)."""

    start_ms: int
    end_ms: int
    text: str


class ScriptRow(BaseModel):
    """One narration segment row (Revision contract)."""

    id: str
    written: str
    spoken: str
    start_ms: int
    end_ms: int
    scene_id: str
    claim_ids: list[str] = Field(default_factory=list)


class SceneRow(BaseModel):
    """One scene with its timed bounds (Revision contract)."""

    id: str
    title: str
    showing: str
    simplifies: str
    start_ms: int
    end_ms: int


class ClaimInfo(BaseModel):
    """Claim summary for the checks stage."""

    id: str
    status: str
    text: str = ""


class CheckRow(BaseModel):
    """One Revision check (contract: code, label, status, detail)."""

    code: str
    label: str
    status: str
    detail: str


def parse_script(data: dict | Script) -> Script:
    """Validate a raw dict (or pass a Script through); raise plain sentences."""
    if isinstance(data, Script):
        return data
    try:
        return Script.model_validate(data)
    except ValidationError as exc:
        raise ScriptValidationError(_plain_pydantic_errors(exc)) from exc


def _plain_pydantic_errors(exc: ValidationError) -> list[str]:
    messages: list[str] = []
    for err in exc.errors():
        location = ".".join(str(part) for part in err["loc"]) or "<script>"
        messages.append(f"{location}: {err['msg']}")
    return messages or ["the script is not a valid object"]


def words_of(text: str) -> list[str]:
    """Surface word tokens (whitespace split)."""
    return _WORD_SPLIT_RE.findall(text)


def _bare(word: str) -> str:
    return word.strip(_WRAP).lower()


def phrase_positions(written: str, phrase: str) -> list[int]:
    """Start indices (written word tokens) where ``phrase`` occurs.

    Comparison strips wrapping punctuation and ignores case, so the marker
    phrase "203 GB" matches written "... about 203 GB of ...".
    """
    words = [_bare(word) for word in words_of(written)]
    target = [_bare(word) for word in words_of(phrase)]
    if not target or len(target) > len(words):
        return []
    return [
        index
        for index in range(len(words) - len(target) + 1)
        if words[index : index + len(target)] == target
    ]


def estimated_total_s(script: Script) -> float:
    """Rough total narration time: words at ``ESTIMATED_WORDS_PER_S`` + pauses."""
    return sum(
        len(words_of(segment.written)) / ESTIMATED_WORDS_PER_S + segment.pause_after_ms / 1000
        for segment in script.segments
    )


def validate_script(script: Script) -> list[str]:
    """Return plain-sentence errors; an empty list means the script is valid."""
    errors: list[str] = []
    if not script.segments:
        errors.append("the script has no segments; add at least one segment")
    if not script.scenes:
        errors.append("the script has no scenes; add at least one scene")

    segment_ids = [segment.id for segment in script.segments]
    scene_ids = [scene.id for scene in script.scenes]
    for seen, group in (("segment", segment_ids), ("scene", scene_ids)):
        duplicates = sorted({item for item in group if group.count(item) > 1})
        for duplicate in duplicates:
            errors.append(f"duplicate {seen} id '{duplicate}'; every {seen} needs a unique id")
    marker_names = [marker.name for marker in script.markers]
    for duplicate in sorted({name for name in marker_names if marker_names.count(name) > 1}):
        errors.append(f"duplicate marker name '{duplicate}'; every marker needs a unique name")

    known_scenes = set(scene_ids)
    for segment in script.segments:
        if segment.scene_id not in known_scenes:
            errors.append(
                f"segment '{segment.id}' refers to scene '{segment.scene_id}', "
                "but that scene is not in the script's scenes"
            )
        if len(segment.written) > MAX_SEGMENT_CHARS:
            errors.append(
                f"segment '{segment.id}' is {len(segment.written)} characters; "
                f"the limit is {MAX_SEGMENT_CHARS} characters"
            )
        if segment.pause_after_ms < 0:
            errors.append(f"segment '{segment.id}' has a negative pause_after_ms")
    for scene in script.scenes:
        if scene.id not in {segment.scene_id for segment in script.segments}:
            errors.append(f"scene '{scene.id}' has no segments; every scene needs one")

    errors.extend(_scene_order_errors(script))
    estimate = estimated_total_s(script)
    if estimate > MAX_TOTAL_ESTIMATE_S:
        errors.append(
            f"the script's estimated narration time is {estimate:.0f} s; "
            f"the limit is {MAX_TOTAL_ESTIMATE_S:.0f} s"
        )
    errors.extend(_marker_errors(script))
    return errors


def _scene_order_errors(script: Script) -> list[str]:
    """Scenes must run in the listed order, each contiguous, starting at the first."""
    errors: list[str] = []
    if not script.segments or not script.scenes:
        return errors
    order = {scene.id: index for index, scene in enumerate(script.scenes)}
    current: str | None = None
    for segment in script.segments:
        if segment.scene_id not in order:
            continue  # unknown scene already reported
        if current is None:
            if order[segment.scene_id] != 0:
                errors.append(
                    f"the script's first segment is in scene '{segment.scene_id}'; "
                    f"scenes must run in the order listed, starting with "
                    f"'{script.scenes[0].id}'"
                )
            current = segment.scene_id
            continue
        if segment.scene_id != current:
            if order[segment.scene_id] != order[current] + 1:
                errors.append(
                    f"segment '{segment.id}' starts scene '{segment.scene_id}' after scene "
                    f"'{current}'; scenes must run in the order listed, each contiguous"
                )
            current = segment.scene_id
    return errors


def _marker_errors(script: Script) -> list[str]:
    errors: list[str] = []
    segments_by_id = {segment.id: segment for segment in script.segments}
    for marker in script.markers:
        segment = segments_by_id.get(marker.segment_id)
        if segment is None:
            errors.append(
                f"marker '{marker.name}' refers to segment '{marker.segment_id}', "
                "but that segment is not in the script"
            )
            continue
        positions = phrase_positions(segment.written, marker.phrase)
        if not positions:
            errors.append(
                f"marker '{marker.name}': the phrase '{marker.phrase}' does not occur "
                f"in segment '{segment.id}'"
            )
            continue
        count = len(positions)
        if count > 1 and marker.occurrence is None:
            errors.append(
                f"marker '{marker.name}': the phrase '{marker.phrase}' occurs {count} times "
                f"in segment '{segment.id}'; set occurrence to an integer from 1 to {count} "
                "to choose one"
            )
        if marker.occurrence is not None and not 1 <= marker.occurrence <= count:
            errors.append(
                f"marker '{marker.name}': occurrence {marker.occurrence} is out of range; "
                f"the phrase '{marker.phrase}' occurs {count} times in segment '{segment.id}'"
            )
    return errors
