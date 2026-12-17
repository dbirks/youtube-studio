"""Scripted models and offline media stubs for creative production tests.

Every branch is deterministic: FunctionModel by role_hint returns valid typed
outputs (or a controlled invalid/failing branch), CreativeFakeInference
passes word checks with deterministic tones and records calls for assertions,
and checks/final sanity/compare frames use offline overrides while the real
render spool protocol is exercised against fake_renderer.py.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from tests.production.fake_inference import FakeInference, wav_duration_s, words_for
from tests.production_creative.fake_renderer import solid_png

from studio.director.config import set_model_override
from studio.production.creative.config import (
    clear_creative_overrides,
    set_checks_override,
    set_compare_frame_override,
    set_final_sanity_override,
    set_inference_client_factory,
)

CLAIM_LINE_RE = re.compile(r"^- id: (\S+) \[(\w+)\] (.*)$", re.M)
FRAME_RE = re.compile(r"FRAME (\S+) at (\d+) ms")
REQUEST_RE = re.compile(r"REQUEST id=(\S+) at (\d+) ms")
QUOTE_RE = re.compile(r'the owner\'s quote: "([^"]*)"')
PAIR_RE = re.compile(r"(BEFORE|AFTER) frame (\S+) for request (\S+)")
REVISION_CANDIDATE_RE = re.compile(r"Candidate revision_id=(\S+):")


class CreativeFakeInference(FakeInference):
    """Deterministic speech/transcription stand-in that also logs speech calls."""

    def __init__(self) -> None:
        super().__init__()
        self.call_log_file = (
            Path(os.environ.get("STUDIO_CREATIVE_CALL_LOG", ""))
            if os.environ.get("STUDIO_CREATIVE_CALL_LOG")
            else None
        )

    def _append_log(self, entry: dict[str, Any]) -> None:
        if self.call_log_file is not None:
            self.call_log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.call_log_file, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")

    async def speech(self, *args: Any, **kwargs: Any) -> bytes:
        data = await super().speech(*args, **kwargs)
        self._append_log(
            {"kind": "speech", "text": kwargs.get("input", args[2] if len(args) > 2 else None)}
        )
        return data

    async def transcriptions(
        self,
        *,
        model: str,
        file_path: str,
        response_format: str = "json",
        word_times: bool = False,
        language: str | None = None,
    ) -> dict:
        self._record_call(model, file_path, response_format, word_times)
        await self._maybe_block()
        data = await asyncio.to_thread(Path(file_path).read_bytes)
        digest = hashlib.sha256(data).hexdigest()
        key = self._wav_by_hash.get(digest)
        duration = wav_duration_s(data) or 1.0
        if key is not None:
            text, _call = key
            self._append_log({"kind": "transcribe", "text": text, "word_times": word_times})
            if word_times:
                return {
                    "text": text,
                    "words": words_for(text, duration),
                    "segments": [{"text": text, "start": 0.0, "end": duration}],
                    "duration": duration,
                }
            return {"text": text}
        self._append_log({"kind": "transcribe", "text": "", "word_times": word_times})
        return {"text": "", "words": [], "segments": [], "duration": duration}


def _prompt_text(messages: list[ModelMessage]) -> str:
    parts: list[str] = []
    for message in messages:
        for part in getattr(message, "parts", []):
            if getattr(part, "part_kind", "") == "system-prompt":
                continue
            content = getattr(part, "content", None)
            if isinstance(content, str):
                parts.append(content)
            elif isinstance(content, list):
                for item in content:
                    if isinstance(item, str):
                        parts.append(item)
    return "\n".join(parts)


def _claim_ids(prompt: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for match in CLAIM_LINE_RE.finditer(prompt):
        out[match.group(1)] = match.group(3)
    return out


def _id_with_number(claims: dict[str, str], number: str) -> str:
    for cid, text in claims.items():
        if number in text:
            return cid
    return next(iter(claims), "c1")


def scripted_screen(prompt: str, *, mutate: bool = False) -> dict[str, Any]:
    claims = _claim_ids(prompt)
    c24 = _id_with_number(claims, "24")
    c8 = _id_with_number(claims, "8")
    c264 = _id_with_number(claims, "264")
    any_id = next(iter(claims), c24)
    lines_text = [
        (
            "s1",
            "a",
            "Why does one lookup read 24 rows from a large table held in host memory "
            "beside the model?",
            [c24],
        ),
        (
            "s2",
            "a",
            "Each token hashes into a small group of columns with 8 heads to address its row.",
            [c8],
        ),
        (
            "s3",
            "a",
            "The table lives beside the model layers and is addressed directly by token hashes.",
            [any_id],
        ),
        (
            "s4",
            "a",
            "A lookup retrieves those rows and adds them to the residual stream of one layer.",
            [any_id],
        ),
        (
            "s5",
            "b",
            "Every retrieved row is exactly 264 bytes of stored values and scales.",
            [c264],
        ),
        (
            "s6",
            "b",
            "The table address is computed early enough to prefetch the row ahead of need.",
            [any_id],
        ),
        (
            "s7",
            "b",
            "Prefetch overlaps the transfer with computation happening in the earlier layers.",
            [any_id],
        ),
        (
            "s8",
            "b",
            "The selected layer receives the retrieved values without replacing the layer math.",
            [any_id],
        ),
        (
            "s9",
            "b",
            "Changing the head count changes how many rows one lookup reads on each token.",
            [c8],
        ),
        (
            "s10",
            "b",
            "So the table footprint scales with rows and width rather than transformer depth.",
            [any_id],
        ),
    ]
    lines = [
        {
            "id": lid,
            "scene_id": scene,
            "text": text,
            "claim_ids": ids,
            "pause_after_ms": 250,
        }
        for lid, scene, text, ids in lines_text
    ]
    if mutate:
        lines[0]["text"] = (
            "Why does one lookup read 24 rows clearly from a table held in host memory?"
        )
    return {
        "language": "en",
        "title": "One lookup reads 24 rows",
        "scenes": [
            {
                "id": "a",
                "title": "The lookup",
                "showing": "a stack with a side table and 24 rows",
                "simplifies": "hash collisions",
            },
            {
                "id": "b",
                "title": "Reading rows",
                "showing": "24 columns fan into rows of 264 bytes",
                "simplifies": "prefetch timing",
            },
        ],
        "lines": lines,
        "markers": [
            {"name": "read", "line_id": "s1", "phrase": "24 rows"},
            {"name": "bytes", "line_id": "s5", "phrase": "264 bytes"},
        ],
    }


def make_model_factory(scenario: str = "happy"):
    counts: dict[str, int] = {}

    def bump(role: str) -> int:
        counts[role] = counts.get(role, 0) + 1
        return counts[role]

    def factory(model_name: str, role_hint: str) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            prompt = _prompt_text(messages)
            tool_name = info.output_tools[0].name if info.output_tools else "final_result"
            call = bump(role_hint)
            model_log = os.environ.get("STUDIO_CREATIVE_MODEL_LOG", "").strip()
            if model_log:
                with open(model_log, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps({"role": role_hint, "call": call}) + "\n")

            if role_hint == "creative_script":
                if scenario == "script_invalid_once" and call == 1:
                    bad = scripted_screen(prompt)
                    bad["lines"][0]["text"] = "Why does one lookup read 999 rows?"
                    return ModelResponse(parts=[ToolCallPart(tool_name, bad)])
                if scenario == "script_greeting":
                    bad = scripted_screen(prompt)
                    bad["lines"][0]["text"] = "Hello and welcome to the table."
                    bad["lines"][0]["claim_ids"] = [_id_with_number(_claim_ids(prompt), "24")]
                    return ModelResponse(parts=[ToolCallPart(tool_name, bad)])
                return ModelResponse(parts=[ToolCallPart(tool_name, scripted_screen(prompt))])
            if role_hint == "creative_critique":
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name,
                            {
                                "can_predict": "Table size scales with rows and width.",
                                "unclear": "The link between head count and row count is terse.",
                                "sounds_generic": "The opening sentence is specific, not generic.",
                            },
                        )
                    ]
                )
            if role_hint == "creative_rewrite":
                screen = scripted_screen(prompt)
                return ModelResponse(parts=[ToolCallPart(tool_name, screen)])
            if role_hint == "creative_scene":
                code = "export default defineScene((k) => { /* SCENE_V1 */ });\n"
                if scenario == "scene_error_once":
                    code = "// BROKEN_SCENE\n" + code
                if scenario == "scene_error_forever":
                    code = "// BROKEN_SCENE\n" + code
                return ModelResponse(parts=[ToolCallPart(tool_name, {"scene_ts": code})])
            if role_hint == "creative_scene_fix":
                code = (
                    "// BROKEN_SCENE\n"
                    if scenario == "scene_error_forever"
                    else f"// SCENE_FIXED_ERROR_{call}\n"
                )
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name,
                            {"scene_ts": code + "export default defineScene((k)=>{/* ok */});\n"},
                        )
                    ]
                )
            if role_hint == "creative_scene_review_fix":
                code = f"// SCENE_REVIEW_FIXED_{call}\n"
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name,
                            {"scene_ts": code + "export default defineScene((k)=>{/* ok */});\n"},
                        )
                    ]
                )
            if role_hint == "creative_visual_review":
                frames = FRAME_RE.findall(prompt)
                frame, at_ms = frames[0] if frames else ("frame-0000.png", 0)
                if scenario == "review_clean":
                    findings: list[dict[str, Any]] = []
                elif scenario == "review_best" and call == 1:
                    findings = [
                        {
                            "frame": frame,
                            "at_ms": int(at_ms),
                            "severity": "low",
                            "kind": "label_not_beside_object",
                            "problem": "the row label sits slightly away from its row",
                            "concrete_change": "anchor the row label to the row edge",
                        }
                    ]
                elif scenario == "review_best":
                    findings = [
                        {
                            "frame": frame,
                            "at_ms": int(at_ms),
                            "severity": "high",
                            "kind": "wrong_idea",
                            "problem": "the memory shelf implies every layer reads a full table",
                            "concrete_change": "highlight one selected layer and dim the others",
                        }
                    ]
                elif scenario == "review_fix_until_clean" and call == 1:
                    findings = [
                        {
                            "frame": frame,
                            "at_ms": int(at_ms),
                            "severity": "medium",
                            "kind": "covered_or_cut_off",
                            "problem": "the bytes label is covered by the table shelf",
                            "concrete_change": "move the label to the visible side face",
                        }
                    ]
                else:
                    findings = []
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name,
                            {
                                "findings": findings,
                                "summary": "Reviewed every frame at both sizes.",
                            },
                        )
                    ]
                )
            if role_hint == "creative_revision_script":
                previous = json.loads(
                    prompt.split("Previous ScreenScript:\n", 1)[1].split("\n\nMental object:", 1)[0]
                )
                if scenario == "revise_invalid":
                    previous["lines"][0]["text"] = (
                        "Why does one lookup read 999 rows from a table held in host memory?"
                    )
                elif scenario == "revise_happy":
                    previous["lines"][0]["text"] = (
                        "Why does one lookup read 24 rows clearly from a table held in host memory?"
                    )
                return ModelResponse(parts=[ToolCallPart(tool_name, previous)])
            if role_hint == "creative_revision_scene":
                code = "export default defineScene((k) => { /* REVISED_SCENE */ });\n"
                if scenario == "revise_scene_error_once":
                    code = "// BROKEN_SCENE\n" + code
                return ModelResponse(parts=[ToolCallPart(tool_name, {"scene_ts": code})])
            if role_hint == "creative_compare":
                request_ids = REQUEST_RE.findall(prompt)
                quotes = QUOTE_RE.findall(prompt)
                pairs = PAIR_RE.findall(prompt)
                frames: dict[str, dict[str, str]] = {}
                for side, filename, request_id in pairs:
                    frames.setdefault(request_id, {})[side.lower()] = filename
                statuses = ["done", "partly", "not_done"]
                outcomes = []
                for index, (request_id, at_ms) in enumerate(request_ids):
                    quote = quotes[index] if index < len(quotes) else ""
                    status = (
                        statuses[index % len(statuses)]
                        if scenario in ("revise_compare_mixed", "revise_compare_partly")
                        else "done"
                    )
                    pair = frames.get(request_id, {})
                    outcomes.append(
                        {
                            "request_id": request_id,
                            "quote": quote,
                            "at_ms": int(at_ms),
                            "status": status,
                            "before_frame": pair.get("before", "before-00.png"),
                            "after_frame": pair.get("after", "after-00.png"),
                            "detail": "The requested change is visible in the labelled frame.",
                        }
                    )
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name,
                            {"outcomes": outcomes, "summary": "Compared every remarked time."},
                        )
                    ]
                )
            if role_hint == "creative_pick":
                candidates = REVISION_CANDIDATE_RE.findall(prompt)
                chosen = candidates[0] if candidates else "00000000-0000-0000-0000-000000000000"
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name,
                            {
                                "revision_id": chosen,
                                "sentence": (
                                    "Watch candidate one first because its frames show "
                                    "the mechanism most clearly."
                                ),
                            },
                        )
                    ]
                )
            return ModelResponse(parts=[TextPart("ok")])

        return FunctionModel(respond)

    return factory


def _fake_checks(scenario: str):
    def checks(final_input, input_data):
        from studio.production.media.checks import CheckItem

        codes = [
            ("format", "Video format"),
            ("duration", "Duration matches the narration"),
            ("words", "Spoken words match the script"),
            ("captions", "Caption timing"),
            ("caption_text", "Captions equal the written script"),
            ("loudness", "Loudness"),
            ("layout", "Layout problems"),
            ("claims", "Claims"),
            ("disclosure", "Synthetic voice disclosed"),
        ]
        items = []
        for code, label in codes:
            state = "fail" if scenario == "checks_fail" and code == "words" else "pass"
            items.append(CheckItem(code, label, state, "scripted offline check"))
        return items

    return checks


def _fake_final_sanity(video_path, duration_ms, workdir, final_data):
    del video_path, duration_ms, workdir, final_data
    return {
        "check": {
            "code": "final_frames",
            "label": "Final MP4 frames",
            "status": "pass",
            "detail": "offline fake final frames check",
        },
        "frame_paths": [],
    }


def _fake_compare_frame(payload: dict[str, Any]) -> list[dict[str, Any]]:
    frames_dir = Path(payload["frames_dir"])
    frames_dir.mkdir(parents=True, exist_ok=True)
    frames: list[dict[str, Any]] = []
    for index, request in enumerate(payload["requests"]):
        for side in ("before", "after"):
            path = frames_dir / f"{side}-{index:02d}.png"
            path.write_bytes(
                solid_png(270, 480, (30, 60, 90) if side == "before" else (90, 120, 40))
            )
            frames.append(
                {
                    "request_id": str(request["id"]),
                    "side": side,
                    "filename": path.name,
                    "path": str(path),
                    "at_ms": int(request["at_ms"]),
                }
            )
    return frames


async def _noop_normalize(path) -> None:
    del path


def setup_subprocess_worker() -> None:
    import studio.production.media.timing as timing_mod

    timing_mod.normalize_loudness = (
        _noop_normalize  # offline stub: keeps timing identical, skip ffmpeg
    )
    scenario = os.environ.get("STUDIO_CREATIVE_SCENARIO", "happy")
    set_model_override(make_model_factory(scenario))
    set_inference_client_factory(lambda models_cfg: CreativeFakeInference())
    set_checks_override(_fake_checks(scenario))
    set_final_sanity_override(_fake_final_sanity)
    set_compare_frame_override(_fake_compare_frame)


def wire_in_process(scenario: str = "happy") -> CreativeFakeInference:
    clear_creative_overrides()
    set_model_override(make_model_factory(scenario))
    fake = CreativeFakeInference()
    set_inference_client_factory(lambda models_cfg: fake)
    set_checks_override(_fake_checks(scenario))
    set_final_sanity_override(_fake_final_sanity)
    set_compare_frame_override(_fake_compare_frame)
    return fake
