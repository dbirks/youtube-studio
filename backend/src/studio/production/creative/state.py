"""JSON checkpoints and serialization between durable creative steps."""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any

from studio.production.media.narration import (
    NarrationResult,
    SegmentNarration,
    SegmentWordCheck,
)
from studio.production.media.script import (
    CheckRow,
    CueRow,
    SceneRow,
    Script,
    ScriptRow,
    VoiceInfo,
)
from studio.production.media.timing import TimingResult
from studio.voice.captions import Cue
from studio.voice.glossary import Glossary


def load_checkpoint(workdir: Path, name: str) -> dict[str, Any] | None:
    path = workdir / "checkpoints" / f"{name}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_checkpoint(workdir: Path, name: str, data: dict[str, Any]) -> None:
    target = workdir / "checkpoints" / f"{name}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, target)


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def serialize_narration(narration: NarrationResult) -> dict[str, Any]:
    segments = []
    for segment in narration.segments:
        check = segment.check
        segments.append(
            {
                "id": segment.id,
                "written": segment.written,
                "spoken": segment.spoken,
                "wav_path": str(segment.wav_path),
                "start_sample": segment.start_sample,
                "end_sample": segment.end_sample,
                "start_s": segment.start_s,
                "end_s": segment.end_s,
                "pause_after_ms": segment.pause_after_ms,
                "check": {
                    "status": check.status,
                    "ok": check.ok,
                    "heard": check.heard,
                    "failures": list(check.failures),
                },
            }
        )
    return {
        "joined_path": str(narration.joined_path),
        "sample_rate": narration.sample_rate,
        "duration_s": narration.duration_s,
        "status": narration.status,
        "failed_segment_ids": list(narration.failed_segment_ids),
        "segments": segments,
    }


def deserialize_narration(data: dict[str, Any], glossary: Glossary | None) -> NarrationResult:
    segments = []
    for row in data["segments"]:
        check_row = row["check"]
        check = SegmentWordCheck(
            id=row["id"],
            status=str(check_row["status"]),
            ok=bool(check_row["ok"]),
            heard=str(check_row["heard"]),
            differences=[],
            second_opinion=None,
            attempts=[],
            failures=list(check_row["failures"]),
        )
        segment = ScriptSegmentLike(written=row["written"], spoken=row["spoken"])
        expansion = glossary.expand(segment.written) if glossary is not None else None
        if expansion is not None and expansion.spoken_text != row["spoken"]:
            expansion = None
        segments.append(
            SegmentNarration(
                id=row["id"],
                written=row["written"],
                spoken=row["spoken"],
                expansion=expansion,
                wav_path=Path(row["wav_path"]),
                start_sample=int(row["start_sample"]),
                end_sample=int(row["end_sample"]),
                start_s=float(row["start_s"]),
                end_s=float(row["end_s"]),
                pause_after_ms=int(row["pause_after_ms"]),
                check=check,
            )
        )
    return NarrationResult(
        joined_path=Path(data["joined_path"]),
        sample_rate=int(data["sample_rate"]),
        duration_s=float(data["duration_s"]),
        segments=segments,
        status=str(data["status"]),
        failed_segment_ids=list(data["failed_segment_ids"]),
    )


@dataclasses.dataclass
class ScriptSegmentLike:
    written: str
    spoken: str


def serialize_timing(timing: TimingResult, timing_json: dict[str, Any]) -> dict[str, Any]:
    """Add line bounds and cue lines to serialized timing data."""
    line_bounds: dict[str, dict[str, int]] = {}
    for word in timing.words:
        bounds = line_bounds.setdefault(
            word.segment_id, {"start_ms": word.start_ms, "end_ms": word.end_ms}
        )
        bounds["start_ms"] = min(bounds["start_ms"], word.start_ms)
        bounds["end_ms"] = max(bounds["end_ms"], word.end_ms)
    cues = []
    for cue in timing.cues:
        cues.append(
            {
                "index": cue.index,
                "start_ms": round(cue.start_s * 1000),
                "end_ms": round(cue.end_s * 1000),
                "text": cue.text,
                "lines": list(cue.lines),
            }
        )
    out = dict(timing_json)
    out["line_bounds"] = line_bounds
    out["cues"] = cues
    out["markers"] = {name: int(value) for name, value in timing.markers.items()}
    out["scenes"] = [
        {
            "id": scene.id,
            "title": scene.title,
            "showing": scene.showing,
            "simplifies": scene.simplifies,
            "start_ms": scene.start_ms,
            "end_ms": scene.end_ms,
        }
        for scene in timing.scenes
    ]
    return out


def deserialize_cues(timing_json: dict[str, Any]) -> list[Cue]:
    return [
        Cue(
            index=int(cue["index"]),
            start_s=int(cue["start_ms"]) / 1000.0,
            end_s=int(cue["end_ms"]) / 1000.0,
            lines=tuple(cue["lines"]),
        )
        for cue in timing_json["cues"]
    ]


def cue_rows(timing_json: dict[str, Any]) -> list[CueRow]:
    return [
        CueRow(
            start_ms=int(cue["start_ms"]), end_ms=int(cue["end_ms"]), text="\n".join(cue["lines"])
        )
        for cue in timing_json["cues"]
    ]


def scene_rows(screen_json: dict[str, Any], timing_json: dict[str, Any]) -> list[SceneRow]:
    showing = {scene["id"]: scene for scene in screen_json["scenes"]}
    rows: list[SceneRow] = []
    for scene in timing_json["scenes"]:
        spec = showing.get(str(scene["id"]), {})
        rows.append(
            SceneRow(
                id=str(scene["id"]),
                title=str(scene["title"]),
                showing=str(spec.get("showing", scene.get("showing", ""))),
                simplifies=str(spec.get("simplifies", scene.get("simplifies", ""))),
                start_ms=int(scene["start_ms"]),
                end_ms=int(scene["end_ms"]),
            )
        )
    return rows


def script_rows(
    screen_json: dict[str, Any],
    narration_json: dict[str, Any],
    timing_json: dict[str, Any],
) -> list[ScriptRow]:
    lines = {str(line["id"]): line for line in screen_json["lines"]}
    line_bounds = timing_json.get("line_bounds") or {}
    rows: list[ScriptRow] = []
    for segment in narration_json["segments"]:
        line = lines.get(str(segment["id"]), {})
        bounds = line_bounds.get(str(segment["id"]), {})
        start_ms = (
            int(bounds["start_ms"])
            if "start_ms" in bounds
            else int(round(float(segment.get("start_s", 0.0)) * 1000) + 300)
        )
        end_ms = (
            int(bounds["end_ms"])
            if "end_ms" in bounds
            else int(round(float(segment.get("end_s", 0.0)) * 1000) + 300)
        )
        rows.append(
            ScriptRow(
                id=str(segment["id"]),
                written=str(segment["written"]),
                spoken=str(segment["spoken"]),
                start_ms=start_ms,
                end_ms=end_ms,
                scene_id=str(line.get("scene_id", "")),
                claim_ids=list(line.get("claim_ids") or []),
            )
        )
    return rows


def script_from_screen(
    screen_json: dict[str, Any], voice: VoiceInfo, *, language: str = "en"
) -> Script:
    from studio.production.creative.schemas import ScreenScript, screen_to_media_script

    return screen_to_media_script(ScreenScript.model_validate(screen_json), voice=voice)


def check_rows_from_items(items: list[Any]) -> list[CheckRow]:
    rows: list[CheckRow] = []
    for item in items:
        if isinstance(item, CheckRow):
            rows.append(item)
        elif isinstance(item, dict):
            rows.append(
                CheckRow(
                    code=str(item["code"]),
                    label=str(item.get("label", item["code"])),
                    status=str(item["status"]),
                    detail=str(item.get("detail", "")),
                )
            )
        else:
            rows.append(
                CheckRow(
                    code=str(item.code),
                    label=str(item.label),
                    status=str(item.status),
                    detail=str(item.detail),
                )
            )
    return rows


def check_dicts(rows: list[CheckRow]) -> list[dict[str, Any]]:
    return [row.model_dump() for row in rows]


def cited_claim_ids(screen_json: dict[str, Any]) -> list[str]:
    seen: list[str] = []
    for line in screen_json["lines"]:
        for claim_id in line.get("claim_ids") or []:
            if claim_id not in seen:
                seen.append(str(claim_id))
    return seen


def check_failed(rows: list[CheckRow]) -> list[CheckRow]:
    return [row for row in rows if row.status == "fail"]


def plain_failure_reason(rows: list[CheckRow]) -> str:
    failures = check_failed(rows)
    parts = [f"{row.label} failed ({row.detail})" for row in failures[:3]]
    if len(failures) > 3:
        parts.append(f"and {len(failures) - 3} more checks failed")
    return "; ".join(parts) or "A stage failed"


def voice_from_script(script_json: dict[str, Any]) -> VoiceInfo:
    voice = script_json.get("voice") or {}
    return VoiceInfo(
        model=str(voice.get("model", "kokoro-82m")),
        voice=str(voice.get("voice", "af_heart")),
        sample_rate=int(voice.get("sample_rate", 24000)),
        speed=float(voice.get("speed", 1.0)),
    )


def media_script_json(script: Script) -> dict[str, Any]:
    return script.model_dump(mode="json")


def as_json_string(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False)
