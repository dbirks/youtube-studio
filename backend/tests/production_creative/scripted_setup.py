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
    set_frame_extract_override,
    set_inference_client_factory,
)
from studio.production.creative.reword import reword_sentences_from_prompt

CLAIM_LINE_RE = re.compile(r"^- id: (\S+) \[(\w+)\] (.*)$", re.M)
FRAME_RE = re.compile(r"FRAME (\S+) at (\d+) ms")
REQUEST_RE = re.compile(r"REQUEST id=(\S+) at (\d+) ms")
QUOTE_RE = re.compile(r'the owner\'s quote: "([^"]*)"')
PAIR_RE = re.compile(r"(BEFORE|AFTER) frame (\S+) for request (\S+)")
REVISION_CANDIDATE_RE = re.compile(r"Candidate revision_id=(\S+):")
EYE_FRAME_RE = re.compile(r"FRAME (\S+) at (\d+) ms")
SCRIPT_LINE_RE = re.compile(r"^- (\S+) \(([^)]*)\) \[(\S+)\]: (.*)$", re.M)
REMARK_LINE_RE = re.compile(r'^- id (\S+): "(.*)"$', re.M)
SENTENCE_TIME_RE = re.compile(r'^- (\S+) \((\d+)-(\d+) ms\): "(.*)"$', re.M)
REMARK_JUDGE_SHEET_RE = re.compile(r"^SHEET (.+):$", re.M)
REMARK_JUDGE_REMARK_RE = re.compile(r"^REMARK (.+) at \d+ ms", re.M)
OWNER_REMARK_MARK = "What the owner asked for in this revision"

#: Scenarios whose remarks are classified as words-only: they keep today's
#: single-call remark edit of the plan and code (ADR 0020).
WORDS_ONLY_SCENARIOS = {
    "revise_words_untouched",
    "revise_scene_error_once",
    "revise_words_only",
    "revise_reword",
    "revise_reword_still_fails",
    # The revision-checks scenarios: the words-only path is where the preview
    # checks (static picture, screen words, screen numbers) and the script
    # checks (repeated clause) run for the first time.
    "revise_repeated_clause",
    "revise_static_picture",
    "revise_static_final",
    "revise_screen_words",
    "revise_screen_numbers",
}

#: Scenarios whose final render must go through the REAL final sanity step
#: (no override): the fake renderer writes a real frozen MP4 for a
#: STATIC_FRAMES scene, so the static-stretch check runs on real pixels.
REAL_FINAL_SANITY_SCENARIOS = {"revise_static_final"}


def scripted_remark_class(prompt: str, scenario: str) -> list[dict[str, Any]]:
    """The scripted classification: every remark is words-only in the words
    scenarios, picture in every other scenario."""
    kind = "words" if scenario in WORDS_ONLY_SCENARIOS else "picture"
    return [
        {"id": match.group(1), "kind": kind, "why": "scripted classification"}
        for match in REMARK_LINE_RE.finditer(prompt)
    ]


def scripted_remark_targets(prompt: str) -> list[dict[str, Any]]:
    """Quote-first resolution: the remark's words pick the sentence they name.
    '264' names the 264-byte sentence, 'prefetch' the prefetch sentence, '24 rows'
    the opening sentence; anything else names no sentence (the whole video)."""
    sentence_ids = [match.group(1) for match in SENTENCE_TIME_RE.finditer(prompt)]
    targets: list[dict[str, Any]] = []
    for match in REMARK_LINE_RE.finditer(prompt):
        remark_id, quote = match.group(1), match.group(2)
        line_ids: list[str] = []
        if "264" in quote and len(sentence_ids) > 4:
            line_ids = [sentence_ids[4]]
        elif "prefetch" in quote and len(sentence_ids) > 5:
            line_ids = [sentence_ids[5]]
        elif "24 rows" in quote and sentence_ids:
            line_ids = [sentence_ids[0]]
        targets.append({"id": remark_id, "line_ids": line_ids})
    return targets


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
            text = mishearing_for(text)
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


#: Scenario rules for the rewording branches: the recogniser hears a fatal
#: difference wherever this substring appears in the spoken text (264 -> 64 is
#: a substitution between two different numbers, fatal by rule). The second
#: opinion cannot rescue a fatal difference, so the segment fails after every
#: retake until the sentence is reworded. The reworded sentence of the happy
#: rewording scenario avoids the substring, so the retake of the reworded
#: text passes.
MISHEARING_RULES: dict[str, tuple[str, str]] = {
    "narration_reword": ("exactly 264 bytes", "exactly 64 bytes"),
    "narration_reword_still_fails": ("exactly 264 bytes", "exactly 64 bytes"),
    # The revise reword scenarios: the words remark rephrases the byte-size
    # sentence, the re-narrated sentence still says "exactly 264 bytes", and
    # the scripted mishearing fails it after every retake until it is reworded.
    "revise_reword": ("exactly 264 bytes", "exactly 64 bytes"),
    "revise_reword_still_fails": ("exactly 264 bytes", "exactly 64 bytes"),
}


def mishearing_for(text: str) -> str:
    """The scripted mishearing of the current scenario, if any."""
    rule = MISHEARING_RULES.get(os.environ.get("STUDIO_CREATIVE_SCENARIO", ""))
    if rule is None:
        return text
    needle, replacement = rule
    return text.replace(needle, replacement)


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


def scripted_screen(
    prompt: str, *, mutate: bool = False, scenario: str = "happy"
) -> dict[str, Any]:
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
    if scenario == "revise_repeated_clause":
        # The live defect (2026-12-19): a line repeats the previous line's
        # clause word for word ("..., but they differ in how they gate." then
        # "But they differ in how they gate."). The revision keeps unchanged
        # lines and never checks them, so the repeated clause survived; the
        # revision script checks must repair it. Here the repetition is partial,
        # so the minimal edit trims the clause and keeps the new idea.
        for line in lines:
            if line["id"] == "s10":
                line["text"] = (
                    "How many rows one lookup reads on each token is what the head "
                    "count decides, not the table width."
                )
    if scenario == "short_caption":
        # A two-word sentence spoken too fast, with no pause after it and a
        # two-word first cue behind it: no caption repair can reach 0.8 s.
        # The pipeline must carry it as the "caption_timing" warning and
        # finish the video instead of failing on caption rules.
        for line in lines:
            if line["id"] == "s9":
                line["text"] = "Go now."
                line["pause_after_ms"] = 0
            elif line["id"] == "s10":
                line["text"] = (
                    "Stop now the small table is huge today and the whole footprint "
                    "scales with rows and width rather than with the depth of the "
                    "transformer model."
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


SCENE_BLOCK_RE = re.compile(r'SCENE "([^"]+)" sheet:')
SCENE_SENTENCE_RE = re.compile(r'^- (\w+): "(.*)"$', re.M)
CANDIDATE_ANGLE_RE = re.compile(r"One way to look at it \(from the treatment\): (.+)")
PLAN_ID_RE = re.compile(r"^PLAN id=(\w+)", re.M)


def _judge_sheets(prompt: str) -> list[tuple[str, list[str]]]:
    chunks = SCENE_BLOCK_RE.split(prompt)
    out: list[tuple[str, list[str]]] = []
    for index in range(1, len(chunks), 2):
        scene_id = chunks[index]
        body = chunks[index + 1].split("Answer every sentence on every sheet", 1)[0]
        ids = [match.group(1) for match in SCENE_SENTENCE_RE.finditer(body)]
        out.append((scene_id, ids))
    return out


def _has_binary_content(messages: list[ModelMessage]) -> bool:
    for message in messages:
        for part in getattr(message, "parts", []):
            content = getattr(part, "content", None)
            if isinstance(content, list):
                for item in content:
                    if not isinstance(item, str):
                        return True
            if not isinstance(content, str) and content is not None:
                return True
    return False


def scripted_scene_judge(prompt: str, scenario: str, call: int) -> dict[str, Any]:
    sheets = _judge_sheets(prompt)
    ids = [scene_id for scene_id, _ in sheets]
    if (
        scenario
        in (
            "judge_keeps_old",
            "judge_auto_reject",
            "correction_reject",
            "screen_words_warn",
            "screen_numbers_warn",
        )
        and len(ids) == 2
        and "old" in ids
    ):
        best = "old"
    elif (
        scenario
        in (
            "judge_accepts_new",
            "correction_accept",
            "judge_prefers_new",
            "screen_words_bad",
            "screen_numbers_bad",
        )
        and len(ids) == 2
    ):
        best = ids[1]
    elif scenario == "judge_picks_second" and len(ids) >= 2:
        best = ids[1]
    else:
        best = ids[0] if ids else "1"
    miss_lines = next((line_ids for scene_id, line_ids in sheets if scene_id == best), [])
    misses: list[dict[str, str]] = []
    if scenario in (
        "judge_names_misses",
        "correction_accept",
        "correction_reject",
        "layout_facts",
        "judge_keeps_old",
    ):
        for line_id in miss_lines[:3]:
            misses.append({"line_id": line_id, "why": "does not show what it says"})
    elif scenario == "judge_hides_one" and miss_lines:
        misses.append({"line_id": miss_lines[0], "why": "does not show what it says"})
    return {
        "scene_answers": [
            {
                "scene": scene_id,
                "would_know": True,
                "why": "the things on screen read as objects.",
            }
            for scene_id, _ in sheets
        ],
        "best": best,
        "why": "this scene lets a viewer understand what happens.",
        "misses": misses,
    }


SCRIPTING_SPOKEN = (
    "Why does one lookup read 24 rows from a large table held in host memory "
    "beside the model? Each token hashes into a small group of columns with 8 "
    "heads to address its row. The table lives beside the model layers and is "
    "addressed directly by token hashes. A lookup retrieves those rows and "
    "adds them to the residual stream of one layer. Every retrieved row is "
    "exactly 264 bytes of stored values and scales. The table address is "
    "computed early enough to prefetch the row ahead of need. Prefetch "
    "overlaps the transfer with computation happening in the earlier layers. "
    "The selected layer receives the retrieved values without replacing the "
    "layer math. Changing the head count changes how many rows one lookup "
    "reads on each token. So the table footprint scales with rows and width "
    "rather than transformer depth. Each row holds learned values that the "
    "layers can read at once. The host memory keeps the rows close enough to "
    "prefetch them early."
)


def _scripting_claims(prompt: str) -> list[tuple[str, str]]:
    return [(cid, body) for cid, _status, body in CLAIM_LINE_RE.findall(prompt)]


def _best_claim_id(line_text: str, claims: list[tuple[str, str]]) -> str:
    if not claims:
        return "c1"
    line_words = {w for w in re.findall(r"[a-z0-9]+", line_text.lower()) if len(w) > 2}
    best_id, best_overlap = claims[0][0], -1
    for claim_id, body in claims:
        claim_words = {w for w in re.findall(r"[a-z0-9]+", body.lower()) if len(w) > 2}
        overlap = len(line_words & claim_words)
        if overlap > best_overlap:
            best_id, best_overlap = claim_id, overlap
    return best_id


def _scripted_split_answer(prompt: str) -> dict[str, Any]:
    numbered = [(int(num), text) for num, text in re.findall(r"^(\d+)\. (.*)$", prompt, re.M)]
    claims = _scripting_claims(prompt)
    total = len(numbered)
    count = max(2, min(4, total // 4))
    groups = [
        numbered[index * total // count : (index + 1) * total // count] for index in range(count)
    ]
    scenes = [
        {
            "shown": "The one object on screen, changing across the scenes",
            "simplifies": "The detail the abstraction hides",
            "line_numbers": [num for num, _ in group],
        }
        for group in groups
        if group
    ]
    return {
        "scenes": scenes,
        "line_claims": [
            {
                "line_number": num,
                "claim_ids": [_best_claim_id(text, claims)],
                "states_fact": False,
            }
            for num, text in numbered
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
                entry: dict[str, Any] = {
                    "role": role_hint,
                    "call": call,
                    "model": model_name,
                }
                if role_hint == "creative_scene_candidate":
                    match = CANDIDATE_ANGLE_RE.search(prompt)
                    entry["angle"] = match.group(1)[:80] if match else ""
                    entry["has_plan"] = "The plan to build, exactly:" in prompt
                if role_hint == "creative_scene_during_fix":
                    entry["has_missing_names"] = (
                        "no k.during call yet" in prompt
                        or "not shown in any k.shots shot" in prompt
                    )
                    entry["has_table"] = "| object | from | until |" in prompt
                if role_hint == "creative_scene_edit":
                    entry["has_layout_fact"] = (
                        "label-1 label overlaps geometry box-2 by 120.0px^2" in prompt
                    )
                    entry["has_cut_fact"] = "object_cut_at_edge" in prompt
                    entry["has_size_fact"] = "visible objects cover" in prompt
                    entry["has_plan"] = "The plan to build:" in prompt
                    entry["has_named_misses"] = (
                        "Sentences the judge named that do not show" in prompt
                    )
                    entry["has_word_facts"] = (
                        "On-screen words and numbers that are wrong or missing:" in prompt
                    )
                    entry["has_static_facts"] = "Picture stretches that never changed" in prompt
                    entry["has_silence_facts"] = "Empty moments found by the code check:" in prompt
                    entry["has_during_facts"] = (
                        "Object-table problems found by the code check:" in prompt
                    )
                    entry["has_planned_repair_instruction"] = (
                        "Each repair names the sentence or planned event" in prompt
                    )
                if role_hint == "creative_scene_judge":
                    entry["sheet_ids"] = [scene_id for scene_id, _ in _judge_sheets(prompt)]
                    entry["sentence_counts"] = [len(ids) for _, ids in _judge_sheets(prompt)]
                    entry["has_three_moments"] = "three pictures per spoken sentence" in prompt
                if role_hint == "creative_revision_scene":
                    entry["has_remark_time"] = "at 20000 ms" in prompt
                    entry["has_frame_image"] = _has_binary_content(messages)
                    entry["has_previous_plan"] = "Current plan:" in prompt
                if role_hint in (
                    "creative_scene_plan",
                    "creative_scene_plan_rewrite",
                    "creative_scene_candidate",
                ):
                    entry["has_owner_block"] = OWNER_REMARK_MARK in prompt
                    entry["has_literal_quantities"] = (
                        "Read the owner's quantities literally" in prompt
                    )
                if role_hint == "creative_scene_remark_judge":
                    entry["sheet_ids"] = REMARK_JUDGE_SHEET_RE.findall(prompt)
                    entry["remark_ids"] = REMARK_JUDGE_REMARK_RE.findall(prompt)
                if role_hint == "scripting_remark_classify":
                    entry["kinds"] = [
                        item["kind"] for item in scripted_remark_class(prompt, scenario)
                    ]
                if role_hint == "scripting_remark_targets":
                    entry["targets"] = scripted_remark_targets(prompt)
                with open(model_log, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(entry) + "\n")

            if role_hint == "creative_scene_plan":
                match = CANDIDATE_ANGLE_RE.search(prompt)
                angle = match.group(1) if match else "plan"
                return ModelResponse(
                    parts=[
                        TextPart(f"## PLAN for {angle[:40]}\nSEEN: the object\nHAPPENS: it moves")
                    ]
                )
            if role_hint == "creative_scene_plan_viewer":
                return ModelResponse(
                    parts=[TextPart("I would believe the object moves; one thread is lost at l1.")]
                )
            if role_hint == "creative_scene_plan_rewrite":
                return ModelResponse(
                    parts=[
                        TextPart(
                            "## PLAN REWRITTEN\nSEEN: hero and gate, at most 4 objects\n"
                            "HAPPENS: it moves clearly\n\n"
                            "| object | from | until |\n"
                            "| --- | --- | --- |\n"
                            "| hero | line_l1_start | line_l1_end |\n"
                            "| gate | line_l2_start | end |"
                        )
                    ]
                )
            if role_hint == "creative_scene_plan_pick":
                ids = PLAN_ID_RE.findall(prompt)
                chosen = ids[:2] or ["1", "2"]
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name,
                            {"best_two": chosen, "why": "these two show the mechanism clearly."},
                        )
                    ]
                )
            if role_hint == "creative_scene_candidate":
                code = (
                    f"// SCENE_C{call}\nexport default defineScene((k) => "
                    f"{{ /* SCENE_C{call} */ }});\n"
                )
                if scenario == "compile_error_once" and call == 1:
                    code = "// BROKEN_SCENE\n" + code
                if scenario == "compile_error_forever":
                    code = "// BROKEN_SCENE\n" + code
                if scenario == "broken_candidate_1" and call == 1:
                    code = "// BROKEN_SCENE_C1\n" + code
                if scenario == "layout_facts":
                    code = "// LAYOUT_PROBLEMS\n" + code
                if scenario == "cut_correction":
                    code = "// CUT_AT_EDGE\n" + code
                if scenario == "empty_frames":
                    code = "// EMPTY_FRAMES\n" + code
                if scenario in ("screen_words_bad", "screen_words_warn"):
                    code = "// SCREEN_WORDS_BAD\n" + code
                if scenario in ("screen_numbers_bad", "screen_numbers_warn"):
                    code = "// SCREEN_NUMBERS_BAD\n" + code
                if scenario == "plan_first_code" and "PLAN REWRITTEN" not in prompt:
                    code = "// NO_PLAN\n" + code
                if scenario != "missing_during":
                    code += "\nk.during(0, null, hero);\nk.during(0, null, gate);\n"
                if scenario == "object_not_in_shot":
                    code += "\nk.shots([{ at: 0, show: [hero] }]);\n"
                else:
                    code += "\nk.shots([{ at: 0, show: [hero, gate] }]);\n"
                return ModelResponse(parts=[ToolCallPart(tool_name, {"scene_ts": code})])
            if role_hint == "creative_scene_fix":
                broken = scenario == "compile_error_forever"
                if scenario == "broken_candidate_1" and "BROKEN_SCENE" in prompt:
                    broken = True
                if broken:
                    code = "// BROKEN_SCENE\nexport default defineScene((k)=>{/* ok */});\n"
                else:
                    code = (
                        f"// SCENE_FIXED_ERROR_{call}\n"
                        "export default defineScene((k)=>{/* ok */});\n"
                    )
                return ModelResponse(parts=[ToolCallPart(tool_name, {"scene_ts": code})])
            if role_hint == "creative_scene_during_fix":
                code = (
                    f"// DURING_FIXED_{call}\nexport default defineScene((k)=>{{/* ok */}});\n"
                    "k.during(0, null, hero);\nk.during(0, null, gate);\n"
                    "k.shots([{ at: 0, show: [hero, gate] }]);\n"
                )
                return ModelResponse(parts=[ToolCallPart(tool_name, {"scene_ts": code})])
            if role_hint == "creative_scene_edit":
                code = f"// SCENE_EDIT_{call}\nexport default defineScene((k)=>{{/* ok */}});\n"
                if "no object in the picture while the sentence is spoken" in prompt:
                    code = "// FIXED_EMPTY_MOMENT\n" + code
                if "does not show what it says" in prompt:
                    code = "// FIXED_MISS_SENTENCE\n" + code
                if "nowhere on screen" in prompt:
                    code = "// FIXED_SPOKEN_WORDS\n" + code
                if "the screen says" in prompt:
                    code = "// FIXED_SCREEN_WORDS\n" + code
                if "a number that is in no spoken sentence" in prompt:
                    # The deterministic screen-number check fed the correction.
                    if scenario == "screen_numbers_warn":
                        code = "// SCREEN_NUMBERS_BAD\n" + code
                    else:
                        code = "// FIXED_SCREEN_NUMBERS\n" + code
                if "Picture stretches that never changed" in prompt:
                    # The static-picture check fed the correction.
                    if scenario == "revise_static_final":
                        # This correction cannot fix it: the picture stays frozen
                        # and the real final sanity check must name it.
                        code = "// STATIC_FRAMES\n" + code
                    else:
                        code = "// FIXED_STATIC\n" + code
                if scenario == "layout_facts":
                    code = "// LAYOUT_PROBLEMS\n" + code
                code += (
                    "\nk.during(0, null, hero);\nk.during(0, null, gate);\n"
                    "k.shots([{ at: 0, show: [hero, gate] }]);\n"
                )
                return ModelResponse(parts=[ToolCallPart(tool_name, {"scene_ts": code})])
            if role_hint == "creative_scene_judge":
                return ModelResponse(
                    parts=[ToolCallPart(tool_name, scripted_scene_judge(prompt, scenario, call))]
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
                # The revision-checks scenarios: the edited scene carries the
                # marker whose fault the preview checks must catch.
                if scenario in ("revise_static_picture", "revise_static_final"):
                    code = "// STATIC_FRAMES\n" + code
                if scenario == "revise_screen_words":
                    code = "// SCREEN_WORDS_BAD\n" + code
                if scenario == "revise_screen_numbers":
                    code = "// SCREEN_NUMBERS_BAD\n" + code
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name,
                            {
                                "plan": "REVISED PLAN: the remark at 20000 ms is shown.",
                                "scene_ts": code,
                            },
                        )
                    ]
                )
            if role_hint == "creative_scene_remark_judge":
                sheet_ids = REMARK_JUDGE_SHEET_RE.findall(prompt)
                remark_ids = REMARK_JUDGE_REMARK_RE.findall(prompt)
                visible = scenario != "revise_remark_not_visible"
                sheets = [
                    {
                        "sheet_id": sheet_id,
                        "checks": [
                            {
                                "request_id": remark_id,
                                "visible": visible,
                                "why": "scripted remark check",
                            }
                            for remark_id in remark_ids
                        ],
                    }
                    for sheet_id in sheet_ids
                ]
                return ModelResponse(parts=[ToolCallPart(tool_name, {"sheets": sheets})])
            if role_hint == "creative_compare":
                request_ids = REQUEST_RE.findall(prompt)
                quotes = QUOTE_RE.findall(prompt)
                pairs = PAIR_RE.findall(prompt)
                frames: dict[str, dict[str, str]] = {}
                for side, filename, request_id in pairs:
                    frames.setdefault(request_id, {})[side.lower()] = filename
                statuses = ["done", "partly", "not_done"]
                outcomes = []
                if scenario == "revise_compare_unusable":
                    # Never a valid answer: no outcomes at all, on every retry.
                    return ModelResponse(
                        parts=[ToolCallPart(tool_name, {"outcomes": [], "summary": "x"})]
                    )
                for index, (request_id, at_ms) in enumerate(request_ids):
                    quote = quotes[index] if index < len(quotes) else ""
                    if scenario == "revise_compare_retyped_quote":
                        # Seen live: the model tidies the owner's punctuation.
                        quote = quote.replace(". ", " ").rstrip(".") + "!"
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
            if role_hint.startswith("scripting_"):
                # The script-quality writer (scripting/): text roles answer
                # with spoken words, structured roles with valid typed output.
                step = role_hint[len("scripting_") :]
                claims = _scripting_claims(prompt)
                first_id = claims[0][0] if claims else "c1"
                if step == "pick":
                    return ModelResponse(
                        parts=[ToolCallPart(tool_name, {"choice": 1, "still_false": []})]
                    )
                if step == "divide":
                    angles_part = prompt.split("The videos of this project, one angle each:", 1)[-1]
                    count = len(
                        re.findall(
                            r"^- ", angles_part.split("First list every question", 1)[0], re.M
                        )
                    )
                    fact_ids = re.findall(r"^- \[([^\]\s]+)\]", prompt, re.M)
                    first_id = fact_ids[0] if fact_ids else "c1"
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name,
                                {
                                    "questions": [
                                        {"question": "What is inside the table?", "video": 1}
                                    ],
                                    "items": [
                                        {
                                            "title": f"Video {index + 1}",
                                            "idea": "one idea in one sentence",
                                            "claim_ids": [first_id],
                                            "owner_question": "What is inside the table?",
                                        }
                                        for index in range(max(1, count))
                                    ],
                                },
                            )
                        ]
                    )
                if step == "divide_pick":
                    return ModelResponse(
                        parts=[
                            ToolCallPart(tool_name, {"choice": 1, "reason": "clearest division"})
                        ]
                    )
                if step == "replace_false":
                    return ModelResponse(parts=[ToolCallPart(tool_name, {"replacements": []})])
                if step == "narration_reword":
                    # One replacement per unclear sentence the prompt lists;
                    # the still-failing scenarios reword to a sentence that
                    # still triggers the scripted mishearing.
                    olds = reword_sentences_from_prompt(prompt)
                    if scenario in ("narration_reword_still_fails", "revise_reword_still_fails"):
                        new = (
                            "Every retrieved row is exactly 264 bytes of stored "
                            "values; each row scales."
                        )
                    else:
                        new = (
                            "Every retrieved row stores exactly two hundred "
                            "sixty-four bytes of values and scales."
                        )
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name,
                                {
                                    "replacements": [
                                        {"old_sentence": old, "new_sentence": new} for old in olds
                                    ]
                                },
                            )
                        ]
                    )
                if step == "screen_words":
                    bad = scenario in (
                        "screen_words_bad",
                        "screen_words_warn",
                        "revise_screen_words",
                    )
                    wrong = (
                        [{"sentence": 1, "on_screen": "wrong words", "why": "the screen disagrees"}]
                        if bad
                        else []
                    )
                    return ModelResponse(parts=[ToolCallPart(tool_name, {"wrong": wrong})])
                if step == "screen_language":
                    return ModelResponse(parts=[ToolCallPart(tool_name, {"broken": []})])
                if step == "revise_words":
                    if scenario == "revise_words_untouched":
                        return ModelResponse(parts=[ToolCallPart(tool_name, {"replacements": []})])
                    if scenario in ("revise_reword", "revise_reword_still_fails"):
                        # The words remark rephrases the byte-size sentence;
                        # the new wording still says "exactly 264 bytes", so
                        # the scripted mishearing fails the re-narrated
                        # sentence after every retake until it is reworded.
                        return ModelResponse(
                            parts=[
                                ToolCallPart(
                                    tool_name,
                                    {
                                        "replacements": [
                                            {
                                                "old_sentence": (
                                                    "Every retrieved row is exactly 264 bytes"
                                                    " of stored values and scales."
                                                ),
                                                "new_sentence": (
                                                    "Each retrieved row holds exactly 264 bytes"
                                                    " of stored values and scales."
                                                ),
                                            }
                                        ]
                                    },
                                )
                            ]
                        )
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name,
                                {
                                    "replacements": [
                                        {
                                            "old_sentence": (
                                                "Why does one lookup read 24 rows from a large "
                                                "table held in host memory beside the model?"
                                            ),
                                            "new_sentence": (
                                                "Why does one lookup read 24 rows clearly from a "
                                                "large table held in host memory beside the model?"
                                            ),
                                        }
                                    ]
                                },
                            )
                        ]
                    )
                if step == "remark_classify":
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name, {"classes": scripted_remark_class(prompt, scenario)}
                            )
                        ]
                    )
                if step == "remark_targets":
                    return ModelResponse(
                        parts=[
                            ToolCallPart(tool_name, {"targets": scripted_remark_targets(prompt)})
                        ]
                    )
                if step in ("check", "check_kind_a"):
                    return ModelResponse(parts=[ToolCallPart(tool_name, {"faults": []})])
                if step == "split":
                    return ModelResponse(
                        parts=[ToolCallPart(tool_name, _scripted_split_answer(prompt))]
                    )
                if step == "unseen_question":
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name,
                                {
                                    "question": "What happens when two token groups "
                                    "hash to the same row?",
                                    "expected_answer": "A gate compares the row with "
                                    "the context and can suppress it.",
                                    "claim_ids": [first_id],
                                },
                            )
                        ]
                    )
                if step == "cold_reader":
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name,
                                {
                                    "what_is_it": "A table of learned rows that the "
                                    "model reads by its last tokens.",
                                    "why_it_exists": "It hands fixed recognitions "
                                    "over at once instead of rebuilding them.",
                                    "how_models_differ": "The two models place and "
                                    "address their tables differently.",
                                    "prediction_for_unseen_question": "A longer token "
                                    "window reads more rows per lookup.",
                                    "unknown_words": [],
                                    "unfollowable_sentences": [],
                                },
                            )
                        ]
                    )
                if step == "grading":
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                tool_name,
                                {
                                    "parts": [
                                        {
                                            "part": part,
                                            "verdict": "correct",
                                            "claim_ids": [first_id],
                                            "note": "matches the ledger",
                                        }
                                        for part in (
                                            "what_is_it",
                                            "why_it_exists",
                                            "how_models_differ",
                                            "prediction",
                                        )
                                    ],
                                    "notes": "The answers match the ledger.",
                                },
                            )
                        ]
                    )
                return ModelResponse(parts=[TextPart(SCRIPTING_SPOKEN)])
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


def _fake_eye_frames(video_path, times: list[int], out_dir) -> list[Path]:
    del video_path
    frames_dir = Path(out_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for index, at_ms in enumerate(times):
        path = frames_dir / f"eye-{index:02d}-{int(at_ms):05d}ms.png"
        path.write_bytes(solid_png(108, 192, (30 + index * 4 % 200, 80, 140)))
        paths.append(path)
    return paths


def setup_subprocess_worker() -> None:
    scenario = os.environ.get("STUDIO_CREATIVE_SCENARIO", "happy")
    os.environ.setdefault("STUDIO_CREATIVE_SCENE_CANDIDATES", "3")
    import studio.production.media.timing as timing_mod

    timing_mod.normalize_loudness = (
        _noop_normalize  # offline stub: keeps timing identical, skip ffmpeg
    )
    set_model_override(make_model_factory(scenario))
    set_inference_client_factory(lambda models_cfg: CreativeFakeInference())
    set_checks_override(_fake_checks(scenario))
    if scenario not in REAL_FINAL_SANITY_SCENARIOS:
        # The real final sanity step needs a real MP4: the fake renderer writes
        # one for a STATIC_FRAMES scene, and these scenarios check it.
        set_final_sanity_override(_fake_final_sanity)
    set_compare_frame_override(_fake_compare_frame)
    set_frame_extract_override(_fake_eye_frames)


def wire_in_process(scenario: str = "happy") -> CreativeFakeInference:
    os.environ.setdefault("STUDIO_CREATIVE_SCENE_CANDIDATES", "3")
    clear_creative_overrides()
    set_model_override(make_model_factory(scenario))
    fake = CreativeFakeInference()
    set_inference_client_factory(lambda models_cfg: fake)
    set_checks_override(_fake_checks(scenario))
    if scenario not in REAL_FINAL_SANITY_SCENARIOS:
        set_final_sanity_override(_fake_final_sanity)
    set_compare_frame_override(_fake_compare_frame)
    set_frame_extract_override(_fake_eye_frames)
    return fake
