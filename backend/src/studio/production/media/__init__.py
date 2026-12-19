"""Production media pipeline: from a finished script and scene code to a
checked, stored video.

The creative half of production (script/scene authoring, frame review,
revision requests) lives elsewhere and calls these functions from durable
steps. Every function here is idempotent: the same input produces the same
stored files and never a second artifact or revision.

Stages (in order):

- :func:`narrate` - synthesize, word-check, second opinion, retake;
- :func:`time` - pad, normalize loudness once, align, cues, scenes, markers;
- :func:`render` - spool submission with adoption, cancel and deadline;
- :func:`check` - the Revision's quality checks on the final render;
- :func:`store` - content-addressed storage + ready transition.
"""

from studio.production.media.checks import (
    CheckItem,
    FinalInput,
    check,
)
from studio.production.media.narration import (
    MAX_RETAKE_ATTEMPTS,
    NarrationResult,
    RetakeAttempt,
    SegmentNarration,
    SegmentWordCheck,
    narrate,
)
from studio.production.media.render import (
    JobCue,
    JobScene,
    RenderDeadlineError,
    RenderJob,
    RenderJobError,
    RenderOutcome,
    RenderResult,
    RenderTooSlowError,
    render,
)
from studio.production.media.script import (
    CheckRow,
    ClaimInfo,
    CueRow,
    SceneRow,
    Script,
    ScriptMarker,
    ScriptRow,
    ScriptScene,
    ScriptSegment,
    ScriptValidationError,
    VoiceInfo,
    estimated_total_s,
    parse_script,
    validate_script,
)
from studio.production.media.store import ArtifactBundle, RevisionContent, store
from studio.production.media.timing import (
    LEAD_SILENCE_MS,
    TRAIL_SILENCE_MS,
    TimedScene,
    TimedWord,
    TimingResult,
    cue_rows_for,
    time,
)

__all__ = [
    "MAX_RETAKE_ATTEMPTS",
    "LEAD_SILENCE_MS",
    "TRAIL_SILENCE_MS",
    "ArtifactBundle",
    "CheckItem",
    "CheckRow",
    "ClaimInfo",
    "CueRow",
    "FinalInput",
    "JobCue",
    "JobScene",
    "NarrationResult",
    "RenderDeadlineError",
    "RenderJob",
    "RenderJobError",
    "RenderTooSlowError",
    "RenderOutcome",
    "RenderResult",
    "RetakeAttempt",
    "RevisionContent",
    "SceneRow",
    "Script",
    "ScriptMarker",
    "ScriptRow",
    "ScriptScene",
    "ScriptSegment",
    "ScriptValidationError",
    "SegmentNarration",
    "SegmentWordCheck",
    "TimedScene",
    "TimedWord",
    "TimingResult",
    "VoiceInfo",
    "check",
    "cue_rows_for",
    "estimated_total_s",
    "narrate",
    "parse_script",
    "render",
    "store",
    "time",
    "validate_script",
]
