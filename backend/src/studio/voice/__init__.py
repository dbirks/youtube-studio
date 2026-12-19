"""Voice module: TTS, ASR, verification, alignment and captions.

From an approved script: synthesize narration per segment (glossary-expanded
spoken text), transcribe the result back, verify the words, align script words
to ASR word times, and build calm phrase captions (SRT/WebVTT). The same ASR
path transcribes David's voice notes, chunking long audio at silences.

Public API mirrors the module split:

- ``client``: async OpenAI-compatible inference client (retries, error types).
- ``tts``: per-segment synthesis, joined WAV, sample offsets, glossary spans.
- ``glossary``: written -> spoken pronunciation overrides with span map.
- ``asr``: transcription with chunking/reconciliation for long audio.
- ``textnorm``: explicit, substitution-safe normalization rules.
- ``verify``: expected vs heard words (omitted/added/substituted + positions).
- ``align``: script words -> ASR word times, interpolation, coverage.
- ``captions``: phrase cues, SRT/WebVTT export, validation.
"""

from studio.voice.align import (
    AlignedWord,
    AlignmentReport,
    AsrWord,
    SegmentSpan,
    TimedWrittenWord,
    align,
    align_segments,
    measure_recogniser_lag,
    project_to_written,
)
from studio.voice.asr import AsrSegment, TranscriptResult, transcribe
from studio.voice.audio import energy_start_estimate, local_onset_estimate
from studio.voice.captions import (
    Cue,
    build_cues,
    check_onset_timing,
    enforce_onset_policy,
    export_srt,
    export_vtt,
    validate_cues,
)
from studio.voice.client import (
    InferenceBadResponseError,
    InferenceClient,
    InferenceConnectionError,
    InferenceError,
    InferenceRateLimitedError,
    InferenceRequestError,
    InferenceServerError,
    InferenceTimeoutError,
    ModelInfo,
)
from studio.voice.glossary import (
    Glossary,
    GlossaryEntry,
    SpokenExpansion,
    WrittenSpan,
    canonical_token_coverage,
    default_glossary_path,
    glossary_with_overrides,
    load_default_glossary,
)
from studio.voice.retake import (
    MAX_RETAKES,
    RetakeAttempt,
    RetakeResult,
    RetakeVariant,
    retake_segments,
)
from studio.voice.second_opinion import (
    ResolvedDifference,
    SecondOpinion,
    other_recogniser,
    resolve_differences,
)
from studio.voice.textnorm import CanonicalToken, canonical_text, normalize
from studio.voice.tts import (
    ScriptSegment,
    SegmentTiming,
    SynthesisResult,
    VoiceProfile,
    global_written_spans,
    synthesize,
    synthesize_text,
)
from studio.voice.verify import (
    NEGATIONS,
    VerificationReport,
    WordDiff,
    is_fatal,
    reviewed_heard_as,
    verify,
)

__all__ = [
    "MAX_RETAKES",
    "NEGATIONS",
    "AlignedWord",
    "AlignmentReport",
    "AsrSegment",
    "AsrWord",
    "CanonicalToken",
    "Cue",
    "Glossary",
    "GlossaryEntry",
    "InferenceBadResponseError",
    "InferenceClient",
    "InferenceConnectionError",
    "InferenceError",
    "InferenceRateLimitedError",
    "InferenceRequestError",
    "InferenceServerError",
    "InferenceTimeoutError",
    "ModelInfo",
    "ResolvedDifference",
    "RetakeAttempt",
    "RetakeResult",
    "RetakeVariant",
    "ScriptSegment",
    "SecondOpinion",
    "SegmentSpan",
    "SegmentTiming",
    "SpokenExpansion",
    "SynthesisResult",
    "TimedWrittenWord",
    "TranscriptResult",
    "VerificationReport",
    "VoiceProfile",
    "WordDiff",
    "WrittenSpan",
    "align",
    "align_segments",
    "build_cues",
    "canonical_text",
    "canonical_token_coverage",
    "check_onset_timing",
    "default_glossary_path",
    "enforce_onset_policy",
    "energy_start_estimate",
    "export_srt",
    "export_vtt",
    "global_written_spans",
    "glossary_with_overrides",
    "is_fatal",
    "load_default_glossary",
    "local_onset_estimate",
    "measure_recogniser_lag",
    "normalize",
    "other_recogniser",
    "project_to_written",
    "resolve_differences",
    "retake_segments",
    "reviewed_heard_as",
    "synthesize",
    "synthesize_text",
    "transcribe",
    "validate_cues",
    "verify",
]
