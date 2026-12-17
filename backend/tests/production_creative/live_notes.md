# Live creative run notes

Run: `STUDIO_LIVE_ROUND=1 uv run pytest tests/production_creative/test_live_creative.py -m live`
After the orchestrator's database split: offline tests get a fresh session database and
live runs use `studio_creative_live`, which is never truncated across runs.

## First facts from the log (produce run, 2026-12-17)

```
[live round 1] waiting for candidate revision...
[live progress] queued Queued (+0s)
[live progress] scripting Reading the treatment and claim ledger (+5s)
[live progress] voicing Recording the narration (+72s)             # script ok
[live progress] animating Building the scene and reviewing preview frames (+107s)  # narration + timing ok
[live progress] rendering Rendering the final video (+847s)        # scene code compiled/previewed/reviewed ok
[live progress] checking Running final checks (+937s)
[live progress] ready Running final checks (+946s)
[live round 1] candidate ready in 946.4s; revising...
[live progress] scripting Reading your remarks and editing the script (+1s)
[live progress] voicing Recording edited lines and keeping unchanged segment audio (+11s)
[live progress] animating Editing the scene code for the requested change (+36s)
[live progress] rendering Rendering the revised video (+66s)
[live progress] checking Running final checks (+175s)
[live progress] ready Running final checks (+183s)
```

One live test run passed in `1131.64s` (18m 51s): candidate revision ready in `946.4s`,
revision 2 ready in `183.0s`, old revision still plays (`revision1_still_plays: true`),
duration `68069 ms`, revised duration `68069 ms`, spoken remark heard verbatim as
`"Make the 24 rows label bigger and easier to read on a phone, and keep it beside the row while the reveal slows down a little."`
at `60315 ms`; `change_summary` says `Partly: ... after-00.png ... (before before-00.png, after after-00.png)`.

Artifacts:
- MP4 produce: `backend/out/production_creative/live/round-1/produce-video.mp4`
- MP4 revise: `backend/out/production_creative/live/round-1/revise-video.mp4`
- Frames opened for produce (10): `backend/out/production_creative/live/round-1/frames_produce/frame-00-*` through `frame-09-*`
- Frames opened for revise (10): `backend/out/production_creative/live/round-1/frames_revise/frame-00-*` through `frame-09-*`
- Summary: `backend/out/production_creative/live/round-1/summary.json`

Checks on both: format, duration, captions, caption_text, loudness, disclosure, final_frames
pass; `words`, `layout`, `claims`, `visual_review` warn (layout/visual/claim warnings are
explicitly warnings under the corrected hard-check rule); revision additionally
`change_requests` warn. `final_frames` sampled 10 final-MP4 frames with min luma 17.86 and
83 distinct images (produce) / 85 (revise).

## Model comparison evidence (script and scene code)

Saved in `backend/out/production_creative/live/model-compare.json` and `scene-compare.json`
(real endpoint, same live input from `backend/out/director/live-report-20261217-054033.md`,
correct facts from `docs/research/2026-12-16-topic-ngram-ple-factcheck.md`):

| task | deepseek-v4-1-flash | qwen4-35b-a3b | choice |
|---|---|---|---|
| script, same prompt | 116.88 s, 5865 output tokens, valid | 12.84 s, 2636 output tokens, valid | qwen4 (same valid shape, 9x faster) |
| scene first pass, same timed script | 58.7 s, 4189 tokens, 10 TS errors | 14.6 s, 3149 tokens, 3 TS errors | qwen4 for generation, with DeepSeek for vision review |

Qwen's scene generation also overran a 12000-token budget when reasoning (`reasoning_tokens: 12000`,
finish_reason `length`); generation runs with `effort=none` and the compile-fix loop supplies
line-number diagnostics. Vision review/comparison/pick stay on DeepSeek (needs images).

## What is still weak (from opening the 10 final-MP4 frames of each)

The frames are full 1080x1920 final-MP4 extracts at 10 evenly spaced times (about 0:03 to 1:04),
phone-size copies were reviewed inside the pipeline visual review.

- The 40-layer stack is a very tall thin column occupying the middle/lower frame with large
  empty dark space above; the "MoE backbone" label uses a long leader to the right edge.
- Frames 0-4 barely change visually while captions advance: the token-pairs block sits next to
  the tower and only the caption text changes. The scene is slow to introduce the mechanism.
- Frames 5-7 show the 24-shard grid appear and then stay visually identical through the "256
  values + 8 scale bytes" caption; the row anatomy/24-row read is not drawn as a changing object.
- The "24 shards (3 orders x 8 heads)" annotation is detached at the top-left, far from the grid.
- The prefetch phase (frames 8-9) crowds labels at the lower left ("Prefetch queue",
  "Hash-bucket lookup", "Token pairs"), with "Prefetch Compute"/"Prefetch queue" overlapping;
  at frame 9 "203 GB" sits against "MoE backbone"; the striped prefetch tower/queue has no
  clearly visible rows moving from the shard grid into host memory.
- Revision 2 changed only the late part: frames 0-7 are byte-identical to production
  (same SHA-256 filenames); frame 8 adds "24 rows" bold orange at top-left, overlapping the
  "24 shards" annotation and not beside the row stack; the slowed reveal is not verifiable
  from one frame. The vision comparison marked the single request `partly`, which is stored
  as a `warn` and the revision is still ready — the old revision remains ready and its MP4
  plays unchanged.
- The word check is a warning, not a failure: `En-gram` heard as `ngram`, `DeepSeek's` heard
  as `deep` (plus an added `six` in the ASR output); visual/layout warnings remain in the
  revision's checks for the owner to read.

These weaknesses are look/script issues left to the other two jobs (scripting/** and scene
refinement); this package records them as warnings and keeps the chain moving to `ready`.
