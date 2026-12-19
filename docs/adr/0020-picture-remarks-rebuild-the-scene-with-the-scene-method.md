# ADR 0020: A picture remark rebuilds the scene with the scene method; the quote names the sentence

- Status: Accepted by the orchestrator as a reversible choice from the owner's brief (2026-12-18, `docs/overnight-log.md`); David has not confirmed
- Date: 2026-12-18
- Relates: [0019](0019-how-scripts-and-scenes-are-written.md) (the scene method this refines for revisions), [0003](0003-voice-first-review.md) (voice-first capture and revision), [0007](0007-judgment-and-integrity.md) (findings warn, never reject)

## Context

Spoken feedback on a finished video ran through `run_revision_scene`: one model call
editing scene.ts, no plan, no preview, no judge. The owner's remark "light up the layer
where each model actually reads the table … drop most of the name tags" produced a video
almost identical to the old one, and the revision's own before/after check said
"Not done" (`docs/overnight-log.md:205-211`). The remark was also pinned at 0 ms because
the owner spoke before pressing play, so the blind edit aimed at the first sentence even
though the quote names its own sentence.

ADR 0019 says a scene is written from the owner's words, the checked facts and one
example, with plan, critic, rewrite, code, preview and judge. A revision from a picture
remark deserves that method, not one blind edit. A remark that is only about words keeps
today's path: the replacement mechanism edits the script and `run_revision_scene` edits
the plan sentence and code.

## Decision

1. **Every remark is classified first** (`step_revise_remark_plan`,
   `workflows_revise.py`). There was no existing words/picture classification, so this
   adds one: one checkpointed text call classifies each remark `words` or `picture`
   (either-way reads as `picture`, the careful path), and a second checkpointed call
   resolves the picture remarks' quotes. A remark that is only about words keeps today's
   path; a picture remark rebuilds.
2. **The quote comes first.** The resolution call returns the script line ids the remark
   refers to, or the whole video. Only when the quote names nothing does the pinned time
   decide, through the sentence being spoken at `at_ms`. The result is recorded in the
   `remark_targets` artifact and the step checkpoint, so the review can show what each
   remark named.
3. **A picture remark rebuilds with the scene method** (`_build_scene_method`,
   `workflows_produce.py`, reused unchanged for first productions): four plan/critic/
   rewrite/code lines, previews, sheet judge, one correction — the one durable step
   pattern. The owner's remarks go on top of the plan and code prompts as an owner block
   in the pattern of `owner_guidance_block`: the request wins over the general craft
   advice, never over the checked facts. The block carries the previous plan and the
   sentences the remarks name; frames of the old video at the named sentences go with it.
4. **The judge answers per remark.** A second vision call (`_scene_remark_judge`) answers
   for every candidate sheet, per remark, whether what the owner asked for is now visible
   (yes/no + why); candidates fulfilling the remarks are preferred, ties keep the sheet
   judge's pick. The answers are stored on the revision (`remark_checks`).
5. **Frames follow the constraint on `scene_agents.py`.** Only `run_revision_scene` may
   change there, so the first-production writers keep their signatures: the plan and code
   prompts receive the owner block, the previous plan and the named sentences with the
   old-video frame times and file names as text, and the actual old frames are sent as
   images to the remark judge, which compares the new sheet with the old picture. If a
   later ADR lifts the constraint, the frames can move into the code writer's prompt.

## Consequences

- A picture revision costs the scene method's calls (four lines, judge, remark judge)
  instead of one edit; unchanged audio and script stay exactly as before, because the
  script step and the replacement mechanism are untouched.
- A remark pinned at 0 ms no longer misdirects the edit when its quote names a sentence.
- Classification and resolution are checkpointed text calls; a restart repeats no model
  call, and a kill inside the scene method continues from the saved line checkpoints.
- Words-only remarks behave exactly as today, including the single-call remark edit.

## Verification

- `tests/production_creative/test_revise.py`: a picture remark runs the scene method with
  the remark in the plan and code prompts and the remark judge; a remark at 0 ms whose
  quote names a later sentence uses that sentence's id; a words-only remark keeps the old
  path; a SIGKILL restart after the lines finish repeats no scene-method model call.
- `tests/production_creative/test_worker_recovery.py`: the new durable steps survive
  SIGKILL and restart.
- Full offline suite: `timeout 2400 uv run pytest -q tests/production_creative -m "not
  live" -o faulthandler_timeout=300` — 164 passed, 5 deselected (2026-12-18, tested
  locally against the offline scripted models, not a live provider).

## Evidence

- `backend/src/studio/production/creative/workflows_revise.py`
  (`step_revise_remark_plan`, `step_revise_scene_method`, `_owner_remark_block`).
- `backend/src/studio/production/creative/workflows_produce.py`
  (`_build_scene_method` owner block/remarks kwargs, `_scene_remark_judge`,
  `_remark_preference`; first productions pass none of them and are unchanged).
- `docs/overnight-log.md:205-211` (the failure this answers).
## Refinement (2026-12-18, after the first live run)

The first live revision under this ADR (0b4aee55) showed two faults: the script step ran on every remark before the
classification, so four picture remarks rewrote the narration (the request pasted in as a sentence, model names turned
into "one system"); and the before/after check compared frames at each remark's pinned time (0 ms, an empty frame).
Now the classification runs in the start step (`creative.revise.start`), before the script step, so the order of
durable steps is unchanged for workflows already in flight; only `words` remarks reach `revise_script_words`, and with
none the base script, narration and audio are reused exactly. The before/after check takes frames at the named
sentences (start + 40 % of each video's own sentence bounds), three spaced frames for a whole-video remark, and the
pinned time only for `time` targets. The owner block tells the plan writer to read quantities literally ("most" is
not "all").
