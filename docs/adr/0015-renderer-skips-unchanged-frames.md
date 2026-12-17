# ADR 0015: The renderer skips frames whose state did not change

- Status: Built and tested; acceptance proposed — accepted by implementation, David has not confirmed
- Date: 2026-12-17
- Refines: [0004](0004-threejs-visual-language.md) (frame-driven rendering stays deterministic)

## Context

Profiling showed compositing dominated render cost (~82%); a 60-frame scene cost 100–340 ms per
frame (`docs/contracts/renderer.md:215,219`). Many consecutive frames of a scene graph are
identical apart from the clock-driven camera or caption timing, so re-compositing them is wasted
work. Evidence of the outcome: "Renderer: 2 to 10 times faster by skipping unchanged frames"
(`docs/overnight-log.md:99`).

## Alternatives

- Render every frame unconditionally: correct but 2–10× slower.
- Hash only an explicit list of interesting properties: rejected; the first version with a
  hand-picked property list froze 10 of 11 kinds of plain-three.js change without any error
  (`docs/overnight-log.md:99`).
- Pixel-compare every frame: exact but costs as much as re-compositing; kept as opt-in
  `STUDIO_PIXEL_SKIP=1` for full-resolution composite hashing (`renderer/src/worker.ts:400`).

## Decision

After `update(t)`, the renderer hashes three things and reuses the previous frame's encoded bytes
when all three equal the previous frame:

1. Scene graph + camera state and the overlay registry (`hashSceneState`,
   `renderer/src/harness/page.ts:232-235`; FNV-64, `renderer/src/harness/state-hash.ts:1-7`).
2. Caption layout (`hashCaptions`).
3. Overlay state via `runtime.hashOverlayState()` (`renderer/src/harness/page.ts:232-235`).

Missed changes are excluded by two rules instead of a list of interesting properties. Every own
property of every material and light is hashed, with texture placement and morph influences
(`hashOwnProperties`, `renderer/src/harness/state-hash.ts`). An object or material with an
`onBeforeRender`, `onAfterRender` or `onBeforeCompile` callback is never skipped, because a callback
can change the picture after the hash was taken.

## Consequences

- 2–10× faster renders (benchmark in `docs/contracts/renderer.md:215`).
- A 64-bit hash has a collision risk of about 2^-64 per frame pair; the risk is accepted and
  documented in `renderer/src/harness/state-hash.ts:1-8`.
- Motion fingerprints are computed from the unchanged composites, so timing stays exact.

## Verification

- `renderer/tests/render.test.mjs:404` — "frame skipping never freezes a change made with plain
  three.js": a test changes eleven plain-three.js properties one at a time and compares every
  frame against a skip-off run (`STUDIO_NO_SKIP=1`, `docs/contracts/renderer.md:223`).
- Contract text and the eleven-property test were added after the freeze bug was found
  (`docs/overnight-log.md:99`).
- Not re-run in this documentation pass; CI run 50001116302 passed on 0dd77bc
  (`docs/overnight-log.md:105`).

## Evidence

`renderer/src/harness/state-hash.ts:1-8,117-122`; `renderer/src/harness/page.ts:232-235`;
`renderer/src/worker.ts:400,676`; `docs/contracts/renderer.md:215,219,223`.
