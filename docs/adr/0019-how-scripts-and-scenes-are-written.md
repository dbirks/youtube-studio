# ADR 0019: Scripts and scenes are written from the owner's words, the checked facts and one example — not from pages of rules

- Status: Accepted by the orchestrator as a reversible choice; David has not confirmed
- Date: 2026-12-17
- Relates: [0007](0007-judgment-and-integrity.md) (style and layout findings never reject a video), [0017](0017-model-split.md) (which model writes and which sees images), [0018](0018-claims-checked-against-their-quotes.md) (the checked facts are the claims)

## Context

Pages of rules made the results worse in our runs, and the measurements said so:

- "Counting rules (repeat the example, explain words by pattern) produced lines nobody
  would say" (`docs/overnight-log.md:144`). The old rule checks are gone with the old
  method: example-repetition, number-cue, gloss-cue, first/last-line-overlap and the
  plan's length limits (`backend/src/studio/production/creative/scripting/rules.py`).
- "Pages of rules were replaced by one good example scene on another subject
  (`renderer/demos/find-one-row`), a short list of questions and the owner's words"
  (`docs/overnight-log.md:150`).
- The first two real scripts were correct but did not teach: no explanation of the idea,
  exact nine-digit numbers read aloud, an unanswered opening question
  (`docs/overnight-log.md:106`). Rules alone had not fixed that.
- Measured while building this module: one division damages the texts — "an invented
  motive can stand in the assigned idea and every writer then obeys it"
  (`backend/src/studio/production/creative/scripting/divide.py`); "every extra round made
  a good text worse" (`backend/src/studio/production/creative/scripting/writer.py`).

## Decision — scripts (`backend/src/studio/production/creative/scripting/`)

1. **The project's ideas are divided over the videos first**: five divisions run in
   parallel (each at most 60 s; the method goes on when at least two are back), and one
   pick chooses the division the owner would be happiest with (`divide.py`;
   `DIVISION_ATTEMPTS = 5`, `DIVISION_SECONDS = 60`, `MIN_DIVISIONS = 2`). Every division
   lists the owner's questions first, each with the number of the video that answers it.
   Validation is for shape only (one item per video, questions point at a video that
   exists, fact ids in the list); a division whose title or idea is off is not retried, it
   is simply one of the five the pick judges. The division's titles become the candidates'
   titles (`owner.py`, `apply_candidate_titles`).
2. **Each script is written from the owner's questions, the checked facts and one example
   on another subject**: the owner's words verbatim, the checked facts ("use only these,
   pick few"), its one assigned idea, the other facts as "also true, only if you need it",
   the other videos' ideas as "told elsewhere", and one good example of tone on ANOTHER
   subject, never reused (`scripting/prompts.py`, `SYS_PROMPT`, `build_divided_note`).
   Five free drafts run at the same time; a failed draft costs only itself.
3. **Then one fact check**: each draft is checked against ALL facts for exactly these
   faults — a sentence the facts do not say or say too strongly, a reason or motive the
   facts do not give, a fact of one model given to another, a comparison the facts do not
   make, an invented example the facts do not support (`CHECK_PROMPT`,
   `EXAMPLE_AS_CLAIM_INSTRUCTION` in `scripting/prompts.py`). One rewrite only where a
   draft has faults; one pick among the finished texts; one replacement call for the
   sentences the pick still calls false (`writer.py`). Nothing touches the text after the
   replacement call.
4. **Code splits the text, models do not copy it**: the finished text is split into lines
   and scenes by code, which groups the lines and attaches claims without changing a word
   (`writer.py`, `split_text`, `build_split_prompt`); a line without a claim is normal and
   is never removed (`docs/overnight-log.md:144`). The only refusals are structural: no
   usable model answer at all, or a finished text with no words (`writer.py`).
5. **One video is one idea**: after every video of a project is written, one call asks
   whether two videos could be swapped without anybody noticing, and names the weaker of
   each swappable pair; the weaker video gets at most one new pick from its other finished
   drafts, never a rewrite (`set_check.py`). The code checks that stay are what makes a
   script recordable and true: form and claims, the sound rule for words that sound alike
   when spoken, the recogniser simulation, word preservation for the split, and
   distinctness between the videos (`rules.py`).

## Decision — scenes (`backend/src/studio/production/creative/`)

1. **Plan, criticism, rewritten plan, code — several in parallel**: four independent attempts
   at the whole scene run at the same time (the code calls them lines). Each has
   a plan (without toolkit types), a critique by a sound-off viewer that says where the
   thread is lost, the plan rewritten from that critique, and code written from the plan
   exactly (`workflows_produce.py`, `_build_scene_method`). All of
   it is one durable step, `creative.scene.build`, so that Stop ends it at once; every
   model call and preview is saved in the work folder and a restart goes on from those. The method
   goes on when two lines are back, waits at most 90 s more, then stops the rest
   (`scene.py`, `first_good_lines`).
   The words on screen are compared with the voice by a text model that reads them from
   the renderer's report (`screen_words.py`): a scene without a wrong name is preferred,
   and what is left at the end is a warning on the revision. It overlooks some faults and
   raises some false ones, so it never rejects a scene.
2. **A model that sees images picks**: each candidate is compiled and preview-rendered;
   one contact sheet per candidate holds three frames of every spoken sentence (just after
   its start, its middle, just before its end) with the sentence printed above them
   (`scene.py`). A vision model judges every sentence
   on the sheets, picks the best, and names the sentences that do not show what they say
   (`vision_agents.py`, `run_scene_judge`; frames are sent as PNGs).
3. **At most one correction**: the writer makes the judge's changes (misses, empty
   moments, missing `k.during` objects, measured layout and size facts), and the judge
   compares the old and the new sheets; the better one stays and a worse correction is
   dropped (`workflows_produce.py`; `SCENE_EDIT_ROUNDS = 1`, `scene.py`). Compile errors
   go back to the writer at most twice per line (`SCENE_COMPILE_FIX_ATTEMPTS = 2`,
   `scene.py`); a line that never compiles drops out and the others still finish.
4. **Style and layout findings are never a reason to throw a video away**: measured layout
   and size facts are passed to the writer as facts and never stop a video (`scene.py`;
   ADR 0007). Only integrity faults reject a video; the rest is a warning on the revision
   (`docs/overnight-log.md:125`).

## Why not pages of rules

The rules were removed because our runs showed they made results worse, not for taste:
counting rules produced lines nobody would say (`docs/overnight-log.md:144`), and every
extra repair round made a good text worse (`writer.py`, `scripting/prompts.py` docstrings).
What the measurements kept: the owner's own words, the checked facts, one good example on
another subject, one bounded check, and no round after it. For scenes, one good example
scene plus a short list of questions replaced the rules pages
(`docs/overnight-log.md:150`; `renderer/demos/find-one-row/scene.ts`). General prompts
name no topic — the subject enters only through the owner's words, the facts and the
example; tests assert this (`backend/tests/production_creative/test_scene_method.py`,
`test_script_quality.py`; `backend/tests/director/test_explain_first.py`).

## Consequences

- More parallel calls per video (five divisions plus a pick, five drafts, four scene
  lines), bounded: at most one rewrite, one replacement and one correction per text or
  scene.
- A finished text is protected after the replacement call: code splits it, so no model can
  change a word while copying.
- Scenes are judged by a model that sees images, not by pixel rules; a judge correction
  that is worse than what it replaces is dropped and the previous best stays.
- A video is never thrown away for style or layout; the owner sees those findings as
  warnings on the revision (ADR 0007).

## Verification

- `backend/tests/production_creative/test_script_quality.py`, `test_script_checks.py`,
  `test_scene_method.py`: division shape, the check and the split's word preservation,
  four independent lines with one correction, judge misses named in the correction, a
  worse correction dropped, compile errors going back, layout facts passed and never
  stopping a video, prompts with no topic names. (Test names read from the files; not
  re-run in this documentation pass — this module was still being finished, with
  uncommitted changes, at the time of writing.)
- Live comparison scripts and notes exist
  (`backend/tests/production_creative/live_model_compare.py`, `scene_model_compare.py`,
  `live_notes.md`); they were not run here.

## Evidence

`backend/src/studio/production/creative/scripting/` (`divide.py`, `writer.py`,
`prompts.py`, `set_check.py`, `rules.py`, `owner.py`); `backend/src/studio/production/creative/`
(`scene.py`, `scene_agents.py`, `vision_agents.py`, `workflows_produce.py`, `config.py`);
`renderer/demos/find-one-row/scene.ts`; `docs/overnight-log.md:106,125,144,150`.
