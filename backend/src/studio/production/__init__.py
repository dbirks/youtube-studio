"""Production: the media half of the produce pipeline.

``studio.production.media`` turns a finished script and scene code into a
checked, stored video (narration, timing, render, checks, store). The
creative half (script/scene authoring, frame review, revision requests) is a
separate concern and calls these functions from durable steps.
"""

from studio.production.media import (
    MAX_RETAKE_ATTEMPTS,
    ArtifactBundle,
    CheckItem,
    FinalInput,
    NarrationResult,
    RenderDeadlineError,
    RenderJob,
    RenderJobError,
    RenderOutcome,
    RenderResult,
    RenderTooSlowError,
    RevisionContent,
    Script,
    ScriptValidationError,
    TimingResult,
    check,
    estimated_total_s,
    narrate,
    parse_script,
    render,
    store,
    time,
    validate_script,
)

__all__ = [
    "MAX_RETAKE_ATTEMPTS",
    "ArtifactBundle",
    "CheckItem",
    "FinalInput",
    "NarrationResult",
    "RenderDeadlineError",
    "RenderJob",
    "RenderJobError",
    "RenderTooSlowError",
    "RenderOutcome",
    "RenderResult",
    "RevisionContent",
    "Script",
    "ScriptValidationError",
    "TimingResult",
    "check",
    "estimated_total_s",
    "narrate",
    "parse_script",
    "render",
    "store",
    "time",
    "validate_script",
]
