"""Typed model outputs and creative contracts for production.

The script model outputs one sentence per line so every sentence names its
claim ids explicitly (``claim_ids`` is required on each line). ``to_media_script``
turns that into the media pipeline's ``Script``: one segment per line, scenes
contiguous, markers attached to the line that contains their phrase.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from studio.production.media.script import (
    Script,
    ScriptMarker,
    ScriptScene,
    ScriptSegment,
    VoiceInfo,
)


class ScriptLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=32)
    scene_id: str = Field(min_length=1, max_length=32)
    text: str = Field(min_length=1, max_length=220)
    claim_ids: list[str] = Field(min_length=1)
    pause_after_ms: int = Field(default=250, ge=0, le=1200)

    def sentences(self) -> list[str]:
        return [part.strip() for part in self.text.replace("\n", " ").split(".") if part.strip()]


class ScriptSceneSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=120)
    #: What the scene shows and what it simplifies away, in the scene's own
    #: words. Empty when the script was written by the code fallback, which
    #: has no per-scene picture facts: the review panel hides the row rather
    #: than show filler (the model path always states both, min_length=3 on
    #: ``SceneGroup``).
    showing: str = Field(default="", max_length=300)
    simplifies: str = Field(default="", max_length=300)


class ScriptMarkerSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=48)
    line_id: str = Field(min_length=1, max_length=32)
    phrase: str = Field(min_length=1, max_length=120)
    occurrence: int | None = Field(default=None, ge=1)


class ScreenScript(BaseModel):
    """One complete 45-90 s script: one sentence/line per narration segment."""

    model_config = ConfigDict(extra="forbid")

    language: str = "en"
    title: str = Field(min_length=1, max_length=160)
    scenes: list[ScriptSceneSpec] = Field(min_length=1, max_length=6)
    lines: list[ScriptLine] = Field(min_length=1, max_length=32)
    markers: list[ScriptMarkerSpec] = Field(default_factory=list, max_length=12)


class ScriptCritique(BaseModel):
    """Second model reads only the script: predictions, unclear parts, generic tone."""

    model_config = ConfigDict(extra="forbid")

    can_predict: str = Field(min_length=1)
    unclear: str = Field(min_length=1)
    sounds_generic: str = Field(min_length=1)


class SceneCodeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scene_ts: str = Field(min_length=1)


class VisualFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frame: str = Field(min_length=1, description="preview frame filename, e.g. frame-0030.png")
    at_ms: int = Field(ge=0)
    severity: Literal["high", "medium", "low"]
    kind: Literal[
        "does_not_show",
        "label_not_beside_object",
        "covered_or_cut_off",
        "empty_or_frozen",
        "wrong_frame_or_portrait",
        "wrong_idea",
        "other",
    ]
    problem: str = Field(min_length=5, max_length=320)
    concrete_change: str = Field(min_length=8, max_length=320)


class VisualReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: list[VisualFinding] = Field(default_factory=list, max_length=24)
    summary: str = Field(min_length=1)


class ChangeRequest(BaseModel):
    """One owner remark resolved to time and scene; ``quote`` is the owner's exact text."""

    model_config = ConfigDict(extra="forbid")

    id: str
    at_ms: int = Field(ge=0)
    scene_id: str = ""
    scene_title: str = ""
    quote: str = Field(min_length=1)
    short: str = ""
    panel: str | None = None


class RequestOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    at_ms: int = Field(ge=0)
    status: Literal["done", "partly", "not_done"]
    before_frame: str = Field(min_length=1)
    after_frame: str = Field(min_length=1)
    detail: str = Field(min_length=5)


class RevisionComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcomes: list[RequestOutcome] = Field(min_length=1, max_length=16)
    summary: str = Field(min_length=1)


class PickFirst(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision_id: str = Field(min_length=1)
    sentence: str = Field(min_length=10, max_length=320)


class Usage(BaseModel):
    step: str
    model: str
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


def screen_to_media_script(
    screen: ScreenScript,
    *,
    voice: VoiceInfo | None = None,
) -> Script:
    """Convert the creative script into the media pipeline's typed Script."""
    segments = [
        ScriptSegment(
            id=line.id,
            written=line.text,
            scene_id=line.scene_id,
            claim_ids=list(line.claim_ids),
            pause_after_ms=line.pause_after_ms,
        )
        for line in screen.lines
    ]
    scenes = [
        ScriptScene(
            id=scene.id,
            title=scene.title,
            showing=scene.showing,
            simplifies=scene.simplifies,
        )
        for scene in screen.scenes
    ]
    markers = [
        ScriptMarker(
            name=marker.name,
            segment_id=marker.line_id,
            phrase=marker.phrase,
            occurrence=marker.occurrence,
        )
        for marker in screen.markers
    ]
    return Script(
        version=1,
        language=screen.language,
        voice=voice if voice is not None else VoiceInfo(),
        segments=segments,
        scenes=scenes,
        markers=markers,
    )


def script_rows_from_manifest(manifest: dict) -> ScreenScript:
    """Rehydrate a stored ScreenScript-shaped record for revisions/combine."""
    return ScreenScript.model_validate(manifest["screen_script"])
