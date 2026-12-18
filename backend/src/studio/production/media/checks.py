"""check(): the Revision's quality checks on a finished final render.

Every check returns ``{code, label, status, detail}`` with a plain label and
a status of pass/warn/fail; ``store()`` hands these to the core transition,
which refuses failed checks. Checks are independent: one failing never hides
another. The word check uses the audio taken from the final MP4 (not the
source WAV), as the task requires.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from studio.production.media.ffmedia import (
    FFmpegError,
    audio_stream,
    format_duration_s,
    run_ffmpeg,
    run_ffprobe,
    video_stream,
)
from studio.production.media.loudness import measure_loudness
from studio.production.media.narration import DEFAULT_CHECK_MODEL
from studio.production.media.render import RenderResult
from studio.production.media.script import (
    CheckRow,
    ClaimInfo,
    CueRow,
    Script,
    VoiceInfo,
)
from studio.voice.captions import Cue, validate_cues
from studio.voice.client import InferenceClient
from studio.voice.glossary import Glossary, load_default_glossary
from studio.voice.textnorm import normalize
from studio.voice.verify import is_fatal, verify

#: Duration tolerance between the MP4 and the narration (task: 50 ms).
DURATION_TOLERANCE_S = 0.05
#: Integrated-loudness tolerances around -16 LUFS (pass / warn / fail bands).
LOUDNESS_PASS_LU = 1.0
LOUDNESS_WARN_LU = 2.5
#: True-peak bands (dBTP): pass at most -1, warn up to 0, fail above.
TRUE_PEAK_PASS_DB = -1.0
TRUE_PEAK_WARN_DB = 0.0


class FinalInput(BaseModel):
    """Everything the checks stage needs about a finished render."""

    model_config = ConfigDict(extra="forbid")

    video_path: Path
    narration_path: Path
    render_result: RenderResult
    script: Script
    cues: list[CueRow] = Field(default_factory=list)
    claims: list[ClaimInfo] = Field(default_factory=list)
    voice: VoiceInfo = Field(default_factory=VoiceInfo)


@dataclass(frozen=True)
class CheckItem:
    code: str
    label: str
    status: str  # pass | warn | fail
    detail: str

    def to_row(self) -> CheckRow:
        return CheckRow(code=self.code, label=self.label, status=self.status, detail=self.detail)


def _canonical_tokens(text: str) -> list[str]:
    return [token.canonical for token in normalize(text)]


def _spoken_expected(script: Script, glossary: Glossary) -> str:
    return " ".join(glossary.expand(segment.written).spoken_text for segment in script.segments)


async def _format_check(final: FinalInput) -> CheckItem:
    try:
        probe = await run_ffprobe(final.video_path)
    except FFmpegError as exc:
        return CheckItem("format", "Video format", "fail", f"ffprobe failed: {exc}")
    problems: list[str] = []
    video = video_stream(probe)
    if video is None:
        problems.append("the file has no video stream")
    else:
        if video.get("width") != 1080 or video.get("height") != 1920:
            problems.append(
                f"video is {video.get('width')}x{video.get('height')}, expected 1080x1920"
            )
        if video.get("codec_name") != "h264":
            problems.append(f"video codec is {video.get('codec_name')}, expected h264")
        if video.get("pix_fmt") != "yuv420p":
            problems.append(f"pixel format is {video.get('pix_fmt')}, expected yuv420p")
        if video.get("r_frame_rate") != "30/1":
            problems.append(f"frame rate is {video.get('r_frame_rate')}, expected 30/1")
    audio = audio_stream(probe)
    if audio is None:
        problems.append("the file has no audio stream")
    elif audio.get("codec_name") != "aac":
        problems.append(f"audio codec is {audio.get('codec_name')}, expected aac")
    if problems:
        return CheckItem("format", "Video format", "fail", "; ".join(problems))
    return CheckItem(
        "format",
        "Video format",
        "pass",
        "1080x1920, 30/1 fps, h264, yuv420p video with aac audio",
    )


async def _duration_check(final: FinalInput, mp4_duration_s: float | None) -> CheckItem:
    label = "Duration matches the narration"
    try:
        probe = await run_ffprobe(final.narration_path)
        narration_s = format_duration_s(probe)
    except FFmpegError as exc:
        return CheckItem("duration", label, "fail", f"ffprobe failed: {exc}")
    if mp4_duration_s is None or narration_s is None:
        return CheckItem("duration", label, "fail", "duration could not be measured")
    difference_ms = abs(mp4_duration_s - narration_s) * 1000
    detail = (
        f"MP4 {mp4_duration_s:.3f}s vs narration {narration_s:.3f}s "
        f"(difference {difference_ms:.1f} ms, limit 50 ms)"
    )
    status = "pass" if difference_ms <= DURATION_TOLERANCE_S * 1000 else "fail"
    return CheckItem("duration", label, status, detail)


async def _words_check(
    final: FinalInput,
    client: InferenceClient,
    check_model: str,
    glossary: Glossary,
) -> CheckItem:
    """Verify the spoken words using audio extracted from the final MP4."""
    label = "Spoken words match the script"
    expected_spoken = _spoken_expected(final.script, glossary)
    try:
        with tempfile.TemporaryDirectory(prefix="studio-check-") as tmp:
            extracted = Path(tmp) / "final-audio.wav"
            await run_ffmpeg(
                [
                    "-i",
                    str(final.video_path),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    str(extracted),
                ]
            )
            raw = await client.transcriptions(
                model=check_model, file_path=str(extracted), response_format="json"
            )
    except Exception as exc:  # a failed check never crashes the stage
        return CheckItem("words", label, "fail", f"the final audio could not be checked: {exc}")
    heard = str(raw.get("text", "")) if isinstance(raw, dict) else ""
    report = verify(expected_spoken, heard)
    differences = report.omitted + report.added + report.substituted
    if report.ok:
        return CheckItem(
            "words", label, "pass", f"all {report.expected_tokens} words match the script"
        )
    fatal = any(is_fatal(diff) for diff in differences)
    detail = "; ".join(diff.describe() for diff in differences[:8])
    detail += f"; heard: {heard[:200]!r}"
    return CheckItem("words", label, "fail" if fatal else "warn", detail)


def _captions_check(final: FinalInput, duration_s: float) -> CheckItem:
    cues = [
        Cue(
            index=index + 1,
            start_s=cue.start_ms / 1000,
            end_s=cue.end_ms / 1000,
            lines=tuple(cue.text.splitlines() or [cue.text]),
        )
        for index, cue in enumerate(final.cues)
    ]
    violations = validate_cues(cues, audio_duration_s=duration_s)
    if not violations:
        return CheckItem(
            "captions",
            "Caption timing",
            "pass",
            f"{len(cues)} cues inside the duration, no overlaps",
        )
    # Only captions that are in the wrong place damage the video; length and display time are style
    # (ADR 0007) and become a warning.
    broken = [v for v in violations if any(part in v for part in _BROKEN_CUE)]
    status = "fail" if broken else "warn"
    return CheckItem("captions", "Caption timing", status, "; ".join((broken or violations)[:8]))


_BROKEN_CUE = ("overlaps previous cue", "end before start", "ends past audio end")


def _caption_text_check(final: FinalInput) -> CheckItem:
    label = "Captions equal the written script"
    cue_text = " ".join(cue.text for cue in final.cues)
    script_text = " ".join(segment.written for segment in final.script.segments)
    cue_tokens = _canonical_tokens(cue_text)
    script_tokens = _canonical_tokens(script_text)
    if cue_tokens == script_tokens:
        return CheckItem(
            "caption_text",
            label,
            "pass",
            f"all {len(script_tokens)} words of the script are captioned",
        )
    for index, (left, right) in enumerate(zip(cue_tokens, script_tokens, strict=False)):
        if left != right:
            return CheckItem(
                "caption_text",
                label,
                "fail",
                f"cue text differs from the script at word {index}: captions say "
                f"{left!r}, the script says {right!r}",
            )
    longer = "captions" if len(cue_tokens) > len(script_tokens) else "script"
    return CheckItem(
        "caption_text",
        label,
        "fail",
        f"the script has {len(script_tokens)} words but the captions have "
        f"{len(cue_tokens)}; the extra words are in the {longer}",
    )


async def _loudness_check(final: FinalInput) -> CheckItem:
    label = "Loudness"
    try:
        facts = await measure_loudness(final.video_path)
    except FFmpegError as exc:
        return CheckItem("loudness", label, "fail", f"measurement failed: {exc}")
    if facts.integrated_lufs is None or facts.true_peak_dbtp is None:
        return CheckItem("loudness", label, "fail", "loudness could not be measured")
    integrated = facts.integrated_lufs
    peak = facts.true_peak_dbtp
    detail = f"integrated {integrated:.1f} LUFS (about -16), true peak {peak:.1f} dBTP (at most -1)"
    if abs(integrated + 16.0) <= LOUDNESS_PASS_LU and peak <= TRUE_PEAK_PASS_DB:
        return CheckItem("loudness", label, "pass", detail)
    if abs(integrated + 16.0) <= LOUDNESS_WARN_LU and peak <= TRUE_PEAK_WARN_DB:
        return CheckItem("loudness", label, "warn", detail)
    return CheckItem("loudness", label, "fail", detail)


def _layout_check(final: FinalInput) -> CheckItem:
    problems = final.render_result.layout_problems
    if not problems:
        return CheckItem(
            "layout", "Layout problems", "pass", "the renderer reported no layout problems"
        )
    detail = "; ".join(
        f"frame {problem.get('frame')} {problem.get('code')}: {problem.get('message')}"
        for problem in problems[:8]
    )
    if len(problems) > 8:
        detail += f"; and {len(problems) - 8} more"
    return CheckItem("layout", "Layout problems", "fail", detail)


def _claims_check(final: FinalInput) -> CheckItem:
    counts = {"sourced": 0, "assumed": 0, "disputed": 0, "measured": 0}
    for claim in final.claims:
        counts[claim.status] = counts.get(claim.status, 0) + 1
    detail = (
        f"{counts['sourced']} sourced, {counts['assumed']} assumed, "
        f"{counts['disputed']} disputed, {counts['measured']} measured"
    )
    if counts["assumed"] or counts["disputed"]:
        return CheckItem(
            "claims", "Claims", "warn", f"{detail}; assumed or disputed claims are warnings"
        )
    return CheckItem("claims", "Claims", "pass", detail)


def _disclosure_check(final: FinalInput) -> CheckItem:
    label = "Synthetic voice disclosed"
    model = final.voice.model.strip()
    voice = final.voice.voice.strip()
    if model and voice:
        return CheckItem(
            "disclosure",
            label,
            "pass",
            f"synthetic narration ({model} / {voice}); publishing must set "
            "contains_synthetic_media",
        )
    return CheckItem(
        "disclosure", label, "fail", "the revision does not say which voice narrated it"
    )


async def check(
    final: FinalInput,
    *,
    client: InferenceClient,
    check_model: str = DEFAULT_CHECK_MODEL,
    glossary: Glossary | None = None,
) -> list[CheckItem]:
    """Run every Revision check; the list order is stable."""
    glossary = glossary if glossary is not None else load_default_glossary()
    try:
        probe = await run_ffprobe(final.video_path)
        mp4_duration_s = format_duration_s(probe)
    except FFmpegError:
        mp4_duration_s = None
    return [
        await _format_check(final),
        await _duration_check(final, mp4_duration_s),
        await _words_check(final, client, check_model, glossary),
        _captions_check(final, mp4_duration_s or 0.0),
        _caption_text_check(final),
        await _loudness_check(final),
        _layout_check(final),
        _claims_check(final),
        _disclosure_check(final),
    ]
