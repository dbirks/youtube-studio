"""Prompts for the creative production agents.

The scene prompts receive the kit reference extracted from
``docs/contracts/renderer.md`` and one demo scene as an example of the API,
not of the look. Every prompt states the plain-words rules so model output is
usable by the owner directly.
"""

from __future__ import annotations

import json
from typing import Any

from studio.production.creative.config import demo_scene_path, renderer_contract_path

PLAIN_STYLE = (
    "Style for anything the owner reads: short plain sentences, no hype or marketing tone, "
    "no agent names, no UUIDs, no JSON unless asked, no 'as an AI'. "
    "Be exact about verified facts, assumptions, units and caveats."
)


def kit_reference() -> str:
    """Extract the scene API/toolkit/layout reference from the renderer contract."""
    contract = renderer_contract_path()
    text = contract.read_text(encoding="utf-8")
    start = text.find("## Scene API for agent-written scene.ts")
    end = text.find("## Layout report (automatic fixing input)")
    if start == -1:
        start = 0
    extracted = text[start:end] if end != -1 and end > start else text[start:]
    return extracted.strip()


def demo_api_example() -> str:
    """One demo scene, explicitly only as an API example (never as the look)."""
    path = demo_scene_path()
    if not path.is_file():
        return "(demo scene unavailable)"
    return path.read_text(encoding="utf-8")


def script_system_prompt() -> str:
    return f"""You write a 45 to 90 second vertical explainer script for the owner's personal
learning studio. The viewer is intelligent, knows basic LLMs, and should leave with
a mental model they can predict with. Use the mental object, treatment, and claim
ledger supplied below.

Hard rules:
- One sentence per line. Each line is one narration segment; line ids are short
  (`s1`, `s2`, ...). Lines run in order. Scenes are listed in the order they appear
  and each scene has at least one line; scenes are contiguous (never switch back).
- Every line sets `claim_ids` to the ledger ids that support it. Never invent claim ids.
- Every number written in a line MUST occur in at least one claim that line cites
  (same digits; do not round or invent). If no claim has the number, do not write it.
  A factual sentence without a number still needs its claim ids.
- Open directly with the question or a surprising concrete fact. Never greet.
- Target 55 to 65 measured seconds: 140 to 160 words total, never more than
  165 words (the duration is checked after narration; stay inside 45 to 90 s).
  Count words and trim before returning.
- Return one valid ScreenScript JSON object only (no prose or markdown). Write 8
  to 10 lines (at most 12), each 14 to 22 words (one sentence, under 200
  characters, one terminal . ? or !; never two sentences on one line).
- Keep technical names, units and mechanisms; explain terms that matter. Prefer
  short ASR-stable numerals from claims (at most three digits, e.g. 24, 264, 203,
  8, 3, 2, 14, 2.8); avoid comma-separated four-digit-plus numbers such as
  384,006,168 or 20,000,000 and abbreviations like 51.2B when a shorter claim
  number or a qualitative relation carries the point. Never change a number from
  its claim. Use short names DeepSeek, Qwen and Engram; avoid long hyphenated
  model-version strings in the script when the sentence works without them.
  Never write 'n-gram' or 'n-grams' in narration (the recogniser hears
  'engram'); say 'token pairs', 'token windows', or 'a hashed lookup' instead.
  Never write 'ID' or 'IDs' (the recogniser drops the plural); say 'layer
  numbers', 'layer list' or 'token numbers'. Never write scale words like
  '51 billion', percent signs or the word 'percent' (the recogniser normalises
  them inconsistently); omit that figure and state the relation in words, or use
  another claim. Never write 'DeepSeek injects' or 'Qwen injects' after a model
  name (the voice blends them into 'seek in Jack's'); say 'places' or 'puts'.
  Write 'constant-time' rather than 'O(1)'.
  State each claim's actual condition plainly; do not add vague caveat clauses
  or context not in the cited claim.
- Define 2 to 5 markers whose `phrase` occurs verbatim in its line. Pass the line id
  in `line_id`. Markers are the key visual beats the scene animation will use.
- Each scene states `showing` (what is actually drawn) and `simplifies` (what the
  abstraction hides or gets wrong). Keep the treatment's mental model.

{PLAIN_STYLE}

The user message supplies the mental object, the chosen treatment, and the claim
ledger. Return the ScreenScript object."""


def script_critique_prompt() -> str:
    return """A second independent reader sees ONLY the script text below. They do not see
the research, claims, or treatment. Answer in plain sentences:
- can_predict: what the viewer can now predict or explain that they could not before.
- unclear: which lines or relationships are unclear, ambiguous, or unexplained.
- sounds_generic: which lines sound generic, hypey, or could belong to any topic.
Be concrete and name line ids or quotes. If a section is strong, say so briefly.
Return ScriptCritique."""


def script_rewrite_prompt() -> str:
    return f"""Rewrite the script once, using the critique and the source context below.
Hard rules: return one valid ScreenScript JSON only; 8 to 10 lines of 14 to 22
words each, 140 to 160 words total (never over 165), 45 to 90 seconds, one sentence
per line, scenes in order, every line with non-empty
claim_ids from the ledger and every number occurring in a cited claim; use short
ASR-stable numbers (at most three digits, no comma separators or abbreviations like
51.2B) and short names DeepSeek/Qwen/Engram (never hyphenated model versions);
define 2 to 5 markers as verbatim phrases. Fix unclear and generic lines concretely
rather than adding hype. Preserve the same line ids for unchanged lines. Return the
complete rewritten ScreenScript.

{PLAIN_STYLE}"""


def scene_initial_prompt() -> str:
    return """You write scene.ts for the portrait 1080x1920 explainer described below.
Use the SceneKit API reference and the demo source supplied as an API example
only: do not copy the demo's bars, labels, layout, or look. Build an original
composition that shows this treatment's mental model.

Hard rules:
- Export exactly one `export default defineScene((k) => { ... });`; imports only
  from `three` and `@studio/kit` (or omit the import; defineScene is a global).
- No wall clock, unseeded random, timers, network, DOM, workers, or process access.
- Every label and value size must be at least 34 px; sans/mono are bundled; use ASCII
  punctuation (`->`, `x`, `|`, `-`), not arrow or emoji glyphs.
- Use the whole portrait frame sensibly (safe text area x 90..990, y 120..1540, plus
  the caption band near y 1470 which the harness draws). Keep every label beside the
  object it names; do not cover, cut off, or let a label drift toward another object.
- Keep overlays restrained and readable: a few short labels (size 36 or larger,
  color "text") anchored to their own objects, placed in clear background space
  near them; avoid redundant headings and labels on every rung. Leave the lower
  caption band (below y about 1320) visually clear and fit the camera to all
  primary objects with enough padding (e.g. 0.2, dynamic: false).
- Animate visibly between markers: the model is a mechanism, so objects move, reveal
  or transform at the marker times supplied. Avoid more than 6 seconds with no
  visible motion; key motion to line/scene markers too.
- Do not add redundant headings, scene numbers, badges, or decorative filler text.
- Facts, units, and label text must come from the timed script and claims; no invented
  numbers. Show what the spoken line says at that moment.
- Keep the scene efficient: modest geometry, at most about 120 Three.js objects
  or primitives, no thousands of animated cells, so the final render finishes
  reliably; do not use k.cells for a decorative table.
- Follow the SceneKit API examples and rules in the reference above exactly;
  re-check every call before returning.

Return SceneCodeOut with the complete scene.ts source."""


def scene_fix_prompt() -> str:
    return """Fix the scene.ts reported below. The renderer rejected it; the error text
includes `scene.ts:line:column` positions and messages. Correct every reported problem
with the smallest coherent change, keep the composition and directed motion, and
return the complete corrected scene.ts in SceneCodeOut. The API reference and demo
example are supplied again; the demo is only an API example, not the look."""


def scene_review_fix_prompt() -> str:
    return """Revise the scene.ts below to fix every visual review finding and every
automatic layout problem. Each finding names a preview frame, its time, the problem
and a concrete change; carry out the concrete change while preserving working parts
of the scene. Return the complete corrected scene.ts in SceneCodeOut."""


def scene_review_prompt() -> str:
    return """You are the independent visual reviewer of a portrait 1080x1920 explainer.
You see preview frames at every semantic marker and at the middle of every scene,
each attached twice: full preview size (540x960) and phone size (270x480), with the
frame filename, time and the line spoken at that moment.

For every frame check both sizes and ask:
1. Does the picture actually show what the line says?
2. Is every label beside the object it names, readable at phone size, not covered
   by geometry, not cut off, and not pushed toward a different object?
3. Does the frame use the portrait frame (not a cramped landscape strip), and is
   anything empty, frozen, or misleading? Would a wrong idea be taken from it?
4. Is the mechanism's motion/relationship visible at that moment, and does the
   frame avoid redundant headings or filler?

Report every concrete problem as a finding with the exact preview `frame` filename,
`at_ms`, severity, kind, what is wrong, and a concrete change the scene author can
make. Keep each finding concise: problem and concrete_change at most 160 characters
each, and at most 8 findings total (merge repeated issues across frames into the
clearest frame). If a frame is genuinely clean, do not invent issues. Return
VisualReview with all findings. The checks are judgment, not a pass score."""


def revision_script_prompt() -> str:
    return f"""Edit the previous script to satisfy the owner's change requests below.
Each request quotes the owner and gives the time and scene they remarked on. Rules:
- Return the complete edited ScreenScript, one sentence per line with claim ids.
- For every unchanged sentence keep exactly the same `id` and `text` so its
  existing recorded audio is kept. Edit only lines needed by the requests; new
  edited lines may keep their id (then audio is re-recorded) or get a new id.
- Every number must still occur in a cited claim; never invent claim ids or numbers.
- Keep the same scenes unless a request explicitly needs a new/changed scene; keep
  45 to 90 measured seconds and the opening line's directness.
- Markers refer to line ids and verbatim phrases; keep unchanged markers working.

{PLAIN_STYLE}

The user message contains the previous script, source mental object and ledger,
and the list of change requests with the owner's exact quotes."""


def revision_scene_prompt() -> str:
    return """Edit the previous scene.ts so the visuals satisfy the owner's change requests
and match the new timed script below. Keep what already works; change only what the
requests need, but update marker names and timing for edited lines. Use the SceneKit
API reference and one demo only as an API example, not the look. Return the complete
edited scene.ts in SceneCodeOut. Keep text >=34 px, labels beside their objects,
portrait framing, visible motion, and modest geometry."""


def revision_compare_prompt() -> str:
    return """Compare before and after frames at the exact times the owner remarked on.
For every change request supplied, look at the attached before frame (old revision)
and after frame (new revision) at the same remark time, plus the owner's quoted words and
the scene. Decide for each request: `done`, `partly`, or `not_done`, and give a short
concrete detail tied to what changed in the frame. Use the frame filenames exactly as
given. Return RevisionComparison with one outcome per request in the same order."""


def pick_first_prompt() -> str:
    return """You see final frames from the candidate revisions of one project. Decide
which candidate the owner should watch first and why, from looking at the frames. Reply
with its exact revision id and ONE plain sentence (no hype, no list) saying which to
watch first and the concrete visual teaching reason. Return PickFirst."""


def build_script_user_prompt(
    *,
    title: str,
    goal: str,
    mental_object: dict[str, Any],
    treatment: dict[str, Any],
    ledger_text: str,
) -> str:
    return (
        f"Project: {title}\nGoal: {goal}\n\n"
        f"Mental object:\n{json.dumps(mental_object, indent=1)}\n\n"
        f"Treatment:\n{json.dumps(treatment, indent=1)}\n\n"
        f"Claim ledger:\n{ledger_text}\n\n"
        "Write the full ScreenScript."
    )


def build_revision_script_user_prompt(
    *,
    previous_script: ScreenScriptData,
    mental_object: dict[str, Any],
    ledger_text: str,
    requests: list[dict[str, Any]],
) -> str:
    return (
        "Previous ScreenScript:\n"
        + json.dumps(previous_script, indent=1)
        + "\n\nMental object:\n"
        + json.dumps(mental_object, indent=1)
        + "\n\nClaim ledger:\n"
        + ledger_text
        + "\n\nChange requests (each quotes the owner):\n"
        + json.dumps(requests, indent=1)
        + "\n\nReturn the complete edited ScreenScript."
    )


ScreenScriptData = dict[str, Any]
