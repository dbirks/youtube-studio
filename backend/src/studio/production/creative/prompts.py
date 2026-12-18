# ruff: noqa: E501 (prompt text lines stay as written)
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


def owner_guidance_block(text: str) -> str:
    """The owner's accepted guidance as one short prompt block; empty when there is none.

    The block is placed at the very top of the prompt it belongs to, ahead of
    the general advice that follows it. It never overrides the checked facts:
    it says what the owner wants in every video, and the facts stay the
    facts. An empty or missing text returns "" so every prompt stays
    exactly as it is without guidance.
    """
    text = str(text or "").strip()
    if not text:
        return ""
    return (
        "What the owner wants in every video (this goes before the general advice above):\n" + text
    )


def _example_scene_path():
    import os
    from pathlib import Path

    from studio.production.creative.config import repo_root

    override = os.environ.get("STUDIO_CREATIVE_DEMO_SCENE", "").strip()
    candidate = (
        Path(override)
        if override
        else repo_root() / "renderer" / "demos" / "find-one-row" / "scene.ts"
    )
    if candidate.is_file():
        return candidate
    return demo_scene_path()


def _kit_types_text() -> str:
    import os
    from pathlib import Path

    from studio.production.creative.config import repo_root

    override = os.environ.get("STUDIO_CREATIVE_KIT_TYPES", "").strip()
    candidates = [Path(override)] if override else []
    candidates.append(repo_root() / "renderer" / "src" / "kit" / "types.ts")
    for path in candidates:
        if path.is_file():
            return (
                "The toolkit is passed into the scene as k: call k.box({...}), k.card({...}), k.words({...}), "
                "k.rows({...}), k.cells({...}), k.arrow(...), k.fitCamera(...), k.marker(...).\n"
                + path.read_text(encoding="utf-8")
            )
    # Deployment fallback: the renderer contract carries the same API reference.
    contract = renderer_contract_path().read_text(encoding="utf-8")
    start = contract.find("## Scene API for agent-written scene.ts")
    end = contract.find("## Layout report (automatic fixing input)")
    if start != -1:
        return contract[start : end if end != -1 and end > start else len(contract)].strip()
    return contract.strip()


def kit_reference() -> str:
    """The toolkit types that the scene writer reads."""
    return _kit_types_text()


def demo_api_example() -> str:
    """One example scene, read for its thinking and craft (never for the look or objects)."""
    path = _example_scene_path()
    if not path.is_file():
        return "(example scene unavailable)"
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


SCENE_EXAMPLE_SPEECH = (
    '0 ms "You ask for one email address." / scan 2600 "Without help, the database '
    'reads all ten million rows." / silly 8200 "Silly: the answer never moves." / '
    'list 11400 "So it keeps a smaller list, in order." / middle 15400 "It opens the '
    'list in the middle." / back 18000 "Too far? Back half the way." / note 21000 '
    '"Soon it has the note, and reads exactly one row."'
)


def scene_system_prompt() -> str:
    """The short scene prompt: one good example with its speech and the toolkit types."""
    ex = demo_api_example()
    kit = kit_reference()
    return f"""You direct and write one animated scene (scene.ts) for a spoken explanation in portrait format, 1080x1920. With the sound off, a viewer must still understand the mechanism from what they see HAPPEN.

Think like this before you write:
- What is the one thing the viewer should follow with their eyes? Usually the words or the value the speaker talks about: a single word or value as a card (k.card), a sentence, a name or a row of pieces as one line (k.words) whose words you highlight with mark() or light up one by one with word(i). It travels through the whole story.
- For each spoken sentence: what happens on screen that SHOWS it? Waste looks like work done again and again. Size looks like size. Choosing looks like the rest going dark. A reason is something you see happen, never a label.
- Two or three objects are enough. The picture changes shape with the story; nothing is there just to be named.
- If two things are compared, show them doing the same job, so that the difference is what stands out.
- Words on screen: only the thing itself (a word, a value), or one that counts what is moving now. Never a heading, never a fact that belongs in the speech.
- A thing that stands for something the speaker names (a table, a layer, a kind of key) shows what it holds: the word, pair of words or value it is looked up by, on it or beside it, from its first moment. Without that, a slab is just a colour.

Here is a scene that does this well. Learn the way of thinking and the craft, not the look or the objects: another story needs other objects and other movement.
Its speech and markers (ms): {SCENE_EXAMPLE_SPEECH}
```ts
{ex}
```

The toolkit (types; import only from "@studio/kit" or "three"):
```ts
{kit}
```
Practical: the camera is isometric; screen right is world (+1,0,-1), screen left (-1,0,1), up is y. rows/box `at` is the centre of the footprint at floor level. The camera shows what the sentence is about, as large as it fits: k.shots, two to six of them; close on one thing first, back when its surroundings matter. A card that counts something stands beside the thing, not on it. A card needs about 1.5 world units on each side. Every object that is not there from the first to the last second gets its time with k.during, exactly as the plan's SEEN and GONE say. Captions stand below y 1330 px, keep that free. Text at least 40 px. Colours: "accent" (orange) for the one thing to follow, "lavender", "muted", "text", "ink", or hex. Something moves at least every 2 seconds. Only k.marker times, never a clock or Math.random.
First write 6 to 10 short lines: for each marker what the viewer sees happen. Then the complete scene in one ```ts block."""


PLAN_INSTRUCTIONS = """The scene is built from simple things: cards with one word or value, lines of words (a sentence, a name) in which single words can light up or come apart, stacks of layers or rows whose single slabs can light up, boxes, grids of cells, arrows; the camera can go close and back.
You only plan now, no code. For every marker write: SEEN (at most 4 objects in one picture: every object that is there, where it stands: left, middle, right, above; the exact text of each card), HAPPENS (the one movement or change that shows this sentence), CAMERA (what fills the picture), GONE (what has left the picture). An object appears only at the sentence that needs it and leaves when it is not needed any more. For every card the plan writes the exact words it shows at each sentence. Example words on a card are written out in full and read as correct language; a word that describes a thing ("common") is not an example of it. An example sentence that must contain certain words is an ordinary whole sentence around them: for the words "kept a" write "She kept a diary.", never "The kept a book".
End the plan with the object table: | object | from | until |. One row per object that appears or leaves before the end. Use the exact variable name you will use in code in the object column; from and until are the exact marker names supplied (or start / end). Every object in this table gets its time with k.during exactly as this table says."""


def scene_plan_prompt() -> str:
    """Planning prompt: the example and craft, WITHOUT the toolkit types."""
    base = scene_system_prompt()
    return base.split("The toolkit (types;")[0] + PLAN_INSTRUCTIONS


def plan_viewer_prompt() -> str:
    return """You are a careful viewer. You get the plan of an animated scene and watch it in your head WITHOUT SOUND and without knowing the subject. Go through it marker by marker: say in one sentence what you would believe is happening. Then list the places where you would lose the thread: a thing that is there without reason, a word that should be visible and is not, a change that could mean anything, two things in the same place, a label doing the work of a movement, a thing that should have left. At most 8 points, each with a concrete better idea that can be SEEN."""


def scene_compile_fix_prompt() -> str:
    return (
        "Fix the scene.ts below so it compiles and runs. A compile error goes back at "
        "most three times. Use the renderer error and the exact lines it names; change "
        "only what it names, keeping the speech and animation. Return the complete "
        "corrected scene.ts in SceneCodeOut."
    )


def scene_edit_prompt() -> str:
    return (
        "Fix ONLY the sentences named by the judge, the empty moments and the unshown quoted "
        "words named by the code check below. Change nothing else and keep the rest working. "
        "Each repair names the sentence or planned event it fixes. Return the complete scene.ts "
        "in SceneCodeOut."
    )


def scene_judge_prompt() -> str:
    return """You see one contact sheet per candidate animated scene (portrait 1080x1920, sound off). Each sheet has three pictures per spoken sentence, in order (shortly after the start, the middle, shortly before the end), with that sentence printed once in small text above its three pictures. The pictures must show what the sentences say happens.

First, for every sheet in order, answer: with the sound off and ignoring every name tag, heading or label that only names a thing, would you know what happens? Words the things hold (the word or value looked up, a count that changes) do count. Then pick ONE sheet id as best: which one shows what happens by what moves, lights up, joins or goes away, not by which tags appear? A sentence whose pictures differ only in tags does not show what it says. Say briefly why. Also name at most three sentences of the winner that do not show what they say (line_id and a short why); return [] if every sentence shows.
Return SceneJudge."""


def scene_revision_prompt() -> str:
    return (
        "Edit the plan's sentence for the owner's remarked moment first, then the scene code "
        "that sentence needs. The frame at that moment is attached. Change only what the "
        "remark asks and keep the rest working. Return SceneRevisionOut with the revised "
        "plan and the complete edited scene.ts."
    )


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
