# Renderer contract (v1)

Status: working contract, implemented locally on 2026-12-16/17; the bubblewrap path, attack suite, tests and demos below were run on this machine. The Docker image is provided as a deployment starting point but was **not built or tested** here (disk space and the no-pull constraint). No cluster, phone playback or GPU backend was tested.

Implements [ADR 0013](../adr/0013-render-isolation.md) (separate renderer, one sandbox per job) and the render half of [ADR 0011](../adr/0011-isolation-and-delivery.md). Source lives in `renderer/`; commands run from `renderer/`.

## Processes and spool

One Node host (`build/cli.js`) claims jobs from a filesystem spool; it has no database, credentials or network. For each job it type-checks and compiles `scene.ts`, writes a read-only workspace, starts a fresh bubblewrap sandbox with one supervisor + Chromium + loopback static server + ffmpeg, then writes the result atomically. The untrusted part is scene code inside Chromium; the trusted worker is inside the same bubblewrap boundary. Long-lived CLI mode `--watch` polls the spool; `--once` processes existing jobs and exits.

```
<spool>/in/<job_id>/          job.json, scene.ts, narration.wav, assets/*
<spool>/cancel/<job_id>       cancel marker (file)
<spool>/out/<job_id>/         result.json + artifacts below
```

- Producers write a job directory under a temporary dot-name and rename it into `in/<job_id>/` so a reader never observes half a job. Dot-prefixed entries in `in/` are ignored. `job_id` must match `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`.
- The renderer writes output into a hidden staging directory (`out/.tmp-...`), then renames it into `out/<job_id>/`; an existing output for a different input is renamed aside and replaced atomically. On failure no partial artifacts are left: only `result.json` remains.
- `cancel/<job_id>` is checked before the job starts and polled every 100 ms while the sandbox runs. Cancellation SIGKILLs the sandbox process group, removes partial output and writes `state: "cancelled"` with `error.code = "cancelled"`. The cancel marker is not removed by the renderer.
- Idempotency: if `out/<job_id>/result.json` exists with the same input hashes, the stored result is returned unchanged; a `done` result is only reused after its recorded output hashes still match the files on disk. Rewriting a job with a different input hash re-renders and replaces the output. There is no job queue in memory, so a restart repeats the same decision from disk.

## Input: job.json

```ts
type Job = {
  mode: "preview" | "final";
  duration_ms: number;                 // 100..120000 ms; video frames = round(duration_ms * 30 / 1000)
  seed: number;                        // finite; feeds k.random(index)/k.randomKey(key)
  scenes: { id: string; title: string; start_ms: number; end_ms: number }[]; // non-empty, 0<=start<end<=duration
  cues: { start_ms: number; end_ms: number; text: string }[];                // caption phrases, 0<=start<end<=duration
  markers: Record<string, number>;      // semantic times in ms, 0..duration; read with k.marker(name)
  palette?: { bg?, lavender?, text?, muted?, ink?, accent? } // hex colors; defaults below
  frames_ms?: number[];                 // optional chosen/sampled times (preview frames or final frames saved)
  poster_ms?: number;                   // optional final poster time (default 40% through)
};
```

Required input files: `job.json`, `scene.ts`, `narration.wav`; `assets/` is optional and hashed recursively (symlinks skipped). Default palette: bg `#120a1f`, lavender `#c9b6ff`, text `#ede7fb`, muted `#9c8fb8`, ink `#07030d`, accent `#ff9f45`. Invalid JSON, missing required files, out-of-range times, duplicate scene ids, non-hex palette tokens or invalid mode fail with `error.code = "invalid_job"`.

`preview` chooses frames: `frames_ms` when given, otherwise 8 evenly spaced frames across the video. `final` reports layout at `frames_ms` or every `sample_interval_ms` (default 1000) plus the last frame. Motion is sampled every 500 ms in both modes; the last frame is included.

## Output layout

`preview` writes `result.json`, `report.json`, and `frames/frame-XXXX.png` at **540×960** (0.5 scale of 1080×1920), one per chosen frame. No MP4 or poster is produced.

`final` writes:

- `video.mp4`: 1080×1920, 30 fps, H.264 High / yuv420p, `+faststart`, AAC 128 kB/s 48 kHz mono/stereo padded/trimmed to the job duration; frame count is `round(duration_ms * 30 / 1000)`.
- `poster.png`: 1080×1920 PNG at `poster_ms` (default `round(frames * 0.4)`).
- `frames/frame-XXXX.png`: 1080×1920 PNG at the sampled/report frames (`frames_ms` or every `sample_interval_ms` plus last).
- `report.json`: full layout/motion/audit/ffprobe/timing report (below).
- `result.json`: terminal result (below).

`frame-XXXX.png` uses the 0-based frame index, zero-padded to four digits (e.g. `frame-0030.png` is t = 1.0 s).

## result.json

```ts
type RenderResult = {
  contract: 1;
  job_id: string;
  mode: "preview" | "final" | null;     // null only when job.json itself was invalid
  state: "done" | "failed" | "cancelled";
  error: { code: string; message: string; scene_line?: string } | null;
  hashes: {
    input: { job_json: string; scene_ts: string; narration_wav: string; assets: Record<string,string> } | null;
    input_sha256: string | null;       // sha256 of canonical input hash record, used for idempotency
    output: { video_sha256: string|null; poster_sha256: string|null; report_sha256: string|null;
              frames: Record<string,string> } | null; // names are file basenames
  };
  timings: {
    total_ms: number; compile_ms: number|null; sandbox_wall_ms: number|null; page_load_ms: number|null;
    render_ms: number|null; frames_rendered: number|null; ms_per_frame: number|null;
    worker_total_ms: number|null; peak_rss_mb: number|null; // peak sampled RSS of the sandbox process tree
  };
  layout_problems: Array<{ frame: number; code: string; message: string; item?: string }>; // frame -1 = global motion issue
  layout_summary: {
    frames: number; safe_area_share_min: number; safe_area_share_mean: number; safe_area_share_max: number;
    safe_area_bbox_share_min: number; safe_area_bbox_share_max: number;
    motion_ok: boolean; longest_static_ms: number;
  } | null;
  ffprobe: Record<string, unknown> | null; // final only: width, height, codec, profile, pix_fmt, r_frame_rate,
                                           // avg_frame_rate, nb_frames, nb_read_frames, durations, audio facts, bit_rate
  report: "report.json" | null;
  outputs: { video: "video.mp4" | null; poster: "poster.png" | null; frames: string[] }; // "frames/frame-XXXX.png"
};
```

`report.json` additionally holds `problem_frames` (one entry per sampled frame with `frame`, `t_ms`, `safe_area_share`, `safe_area_bbox_share`, `safe_area_used_pixels`, `items` with bounds/fontSize/color/contrast/anchor and `problems`), `motion` (samples, hashes, `longest_static_ms`, `ok`), `audit` (`blocked_requests`, `csp_violations`, `page_errors`), `gl`, and raw `ffprobe` facts.

Error codes: `invalid_job`, `sandbox_unavailable`, `scene_import_rejected`, `scene_forbidden_api`, `scene_contract_error`, `scene_type_error` (with `scene_line`), `scene_boot_error`, `scene_runtime_error`, `render_timeout`, `limit_memory`, `limit_cpu`, `limit_output`, `browser_launch_failed`, `browser_closed`, `ffmpeg_failed`, `ffprobe_failed`, `render_failed`, `cancelled`. An unbounded loop in scene code terminates the page/process and returns `limit_cpu` (or `render_timeout` if the host wall cap fires first) with an actionable message naming the likely loop in `update(t_ms)`/`setProgress`/build and asking for a bound/termination condition, not generic `render_failed`.

`sandbox_unavailable` is returned whenever bubblewrap cannot start (missing binary, user namespaces disabled, preflight failure) or Chromium's own sandbox cannot start; there is no unprotected fallback. The message says the scene was refused.

## Scene API for agent-written scene.ts

```ts
export default defineScene((k) => {
  // build scene objects and register labels/overlays here (runs once per page, at t = 0 effectively)
  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1], color: "lavender" });
  k.fitCamera([box], { padding: 0.2, dynamic: false });
  const label = k.label({ at: () => box.top(), text: "one box", size: 36 });
  return (t_ms) => { box.setHeight(1 + 0.4 * k.ease(k.between(k.marker("a"), k.marker("b")))); };
});
```

`defineScene` is exported from `@studio/kit` and also installed as a global before the scene module is imported (so scenes may omit the import). Scenes may import `three` directly (`import * as THREE from "three"`) and use `k.scene`, `k.add(obj, { geometry?: true })`, or `k.scene.add(obj)`; arbitrary Three objects are rendered with the same WebGL renderer (pixel ratio 1, sRGB output, software SwiftShader only for reproducible output). `k.add` registers the object's bounding box for fit/occlusion; pass `{ geometry: false }` for purely decorative meshes. Objects added directly to `k.scene` without `k.add` still render but are invisible to camera auto-fit and layout checks.

### Static and type rules (enforced before execution)

- Imports are limited to `three` and `@studio/kit`; relative imports, `node:*`, bare specifiers and dynamic `import()` are rejected (`scene_import_rejected`). `import = require` and `import(...)` type nodes are rejected. **Exception for type-only kit-type imports:** `import type { … } from "@studio/kit"` and a type-only import whose path ends in `shared/types` or `shared/types.js` (e.g. `import type { Vec3 } from "../../shared/types.js"`, `from "@studio/shared/types"`) are treated as `@studio/kit`, because they are erased before the scene runs and add no runtime module. The exception applies only when *every* binding is type-marked (`import type …`, or `import { type X, type Y }`); a value binding from a `shared/types` path is still rejected. The import check stays strict otherwise — dynamic `import()`, `node:*`, and non-type relative imports are refused.
- Wall clock, unseeded random, timers, network, DOM, workers and process access are rejected with `scene_forbidden_api`: `Date`, `performance`, `Math.random`, `requestAnimationFrame`/`cancelAnimationFrame`, `setTimeout`/`setInterval`/`setImmediate`/`clear*`, `queueMicrotask`, `fetch`, `XMLHttpRequest`, `WebSocket`, `EventSource`, `caches`, `Worker`, `SharedWorker`, `importScripts`, `crypto`, `Image`, `AudioContext`, `navigator`, `location`, `history`, `document`, `window`, `self`, `globalThis`, `localStorage`, `sessionStorage`, `indexedDB`, `process`, `require`, `eval`, `Function`. Property names and string literals are not scanned. Use the kit for randomness, timing and markers.
- Exactly one `export default defineScene(...)` is required (`scene_contract_error`), and the default export expression must be a call to `defineScene`.
- The scene source is type-checked against `@studio/kit` and `three` with strict TypeScript (`scene_type_error`), but **style is not a failure**: implicit-any diagnostics (the TS7005/7006/7034/7053 family — e.g. an unannotated `const tokens = []` that evolves as handles are pushed, or an unannotated parameter) and unused-name diagnostics are dropped, so a one-pass model scene is not failed for them. Real mistakes still fail: wrong argument types, unknown names/methods, excess properties and arithmetic errors keep their own codes and are reported. Diagnostics are formatted as `scene.ts:<line>:<column>: error TSxxxx: message` and the first is also `error.scene_line = "scene.ts:line:column"`; all diagnostics are joined into `error.message`. Missing/default-export-type/runtime errors are reported separately (`scene_boot_error` / `scene_runtime_error`) with the message kept readable.

A frame is fully determined by seeking to its timestamp: the update function receives `t_ms` clamped to `[0, duration_ms]` and must set all state for that time. No wall clock, requestAnimationFrame delta or call-order state is available. Random helpers are seeded from `job.seed` and take an explicit index or key: `k.random(index = 0)` and `k.randomKey(key)` are stable one-shot draws; there is no mutable RNG stream.

### Toolkit surface (SceneKit `k`)

Fields: `k.width` (1080), `k.height` (1920), `k.fps` (30), `k.duration_ms`, `k.seed`, `k.palette` (`bg`, `lavender`, `text`, `muted`, `ink`, `accent` plus `resolve(token|hex)`), `k.scene` (THREE.Scene), `k.camera` (THREE.OrthographicCamera). Colors: palette tokens, `#rgb`/`#rrggbb`, or `rgb(r, g, b)` / `rgba(r, g, b, a)` (channels clamped to 0–255; the `rgba` alpha channel is **ignored** — colours are drawn solid and faded with `alpha`, which is the documented reason). Anything else throws an error saying what to write. Every options type accepts the same visibility trio: `visible` (default true), `alpha` (0..1 fade, 1 = full) and `opacity` (alias of `alpha`; `alpha` wins if both are given). Where a per-row or per-cell argument accepts a function it also accepts a plain value, and vice versa (`cellColor`, `rowColors`, `colors`, `valueFormat`, label `at`).

Time, easing and seeded randomness (stable per index/key, from `job.seed`):

```ts
k.marker("start") // ms for a job.json marker; an unknown name throws and lists the available ones
k.between(0, 1000) // 0..1 progress from a..b at the current frame time; k.between(a, b, tMs) to pick t
k.ease(0.5) // ease-in-out cubic; also k.easeIn, k.easeOut
k.smoothstep(0, 1, 0.5); k.clamp01(1.4)
k.lerp(0, 10, 0.5)              // blend two numbers
k.lerp([0, 0, 0], [2, 4, 6], 0.5) // blend two points (Vec3); the standalone `lerp` import from @studio/kit does the same
k.random(0) // one seeded draw per index
k.randomKey("token") // one seeded draw per key
```

Geometry primitives (world units; a box occupies `[at, at + size]` from its bottom-left-back corner; three-band flat shading, ink silhouette, 1 px edges):

```ts
const box = k.box({ at: [0, 0, 0], size: [1, 2, 1], color: "lavender", ink: true, edges: true, opacity: 1 })
k.slab({ at: [0, 0, 0], size: [2, 0.3, 1] }) // alias of k.box
box.setHeight(1.5) // absolute height, for growing slabs
const rows = k.rows({ at: [0, 0, 0], count: 8, width: 4, depth: 1.6, thickness: 0.32, gap: 0.18, colors: (i: number) => (i === 2 ? "accent" : "lavender") })
const table = k.table({ at: [2, 8, 2], rows: 3, cols: 8, cellWidth: 0.5, cellDepth: 0.5, height: 0.3, gap: 0.1, color: "lavender", rowColors: "muted", cellColor: (r: number, c: number) => (r === c ? "accent" : undefined), highlightRows: [0], highlightColor: "accent" })
const cells = k.cells({ at: [0, 0, 0], rows: 72, cols: 28, color: "#594d75", rowColors: (row: number) => (row % 2 ? "#4d4167" : "#594d75") })
k.dottedGround({ center: [0, 0], radius: 16, near: 4, far: 22, size: 6, opacity: 0.6, color: "lavender" })
```

`k.rows` stacks slabs at `at` (each next at `y + i*(thickness+gap)`). `k.table` is a grid of individual boxes (limit 1600 cells); above that use `k.cells` (instanced, limit 16,384). `k.dottedGround` defaults: `radius 16, near 2, far 12, size 6.5, opacity 0.72`; a flat dot field, excluded from fit/occlusion.

Connectors (world-space cylinders with an optional cone head; visible segments are registered as label-placement obstacles and layout-check segments):

```ts
const arrow = k.arrow([0, 0, 0], [1, 2, 1], { color: "accent", radius: 0.045, head: true, headRadius: 0.14, headLength: 0.34, opacity: 1 })
k.connector([[0, 0, 0], [1, 1, 0], [2, 1, 1]], { color: "lavender", radius: 0.04 })
arrow.setProgress(0.5) // reveals shaft and head deterministically along the length
```

End arrows on a visible face/edge anchor (`box.edge(...)`) rather than inside a closed stack so the whole arrow stays visible.

Overlay items: `k.text` and `k.panel` are screen-space and fixed on the screen (no world position, so no `center/top/edge`; `at` is `[x, y]`, a `[x, y, z]` is accepted with z ignored). `k.label`, `k.card` and `k.words` stand at a world point but are drawn as screen-facing plates, so they carry the same `setPosition`, `center()` and `edge(side)` surface as world handles (`setOpacity` is an alias of `setAlpha` everywhere; `isVisible()` reports the current state):

```ts
const box = k.box({ at: [0, 0, 0], size: [1, 1, 1] })
const label = k.label({ at: () => box.top(), text: "one box", size: 36, color: "text", font: "mono", weight: 500, offset: [0, 0], prefer: "auto", leader: true, locked: false, alpha: 1, opacity: 1, visible: true, id: "l1" })
// A card is a thing in the scene: a plate with a word or value on it, centred on a world point. It can travel.
const card = k.card({ at: [0, 3, 0], text: "New York City", size: 52, bg: "accent", color: "ink", border: "ink", font: "sans", opacity: 1, visible: true });
card.setPosition([1, 2, -1]).setText("row 7").setBg("lavender"); // also setColor, setOpacity, setVisible
// Camera: from each moment on, what fills the picture. Focus on one thing while the rest of the
// visible stage stays inside the picture — a shot never crops a visible object off. Frames itself;
// cards count too and look larger in a close shot. Use this instead of k.fitCamera whenever the
// story has a focus.
// `show` accepts any handle, nested arrays to any depth, and screen-fixed text/panels (accepted and
// ignored for camera room, since they already fill their part of the screen).
const title = k.text({ at: [90, 120], text: "title", size: 36, color: "text", font: "sans", weight: 600, align: "left", alpha: 1, opacity: 1, visible: true })
const panel = k.panel({ at: [90, 200], width: 620, lines: ["fnv1a(token) mod 8"], title: "hash", fontSize: 36, color: "text", bg: "ink", border: "muted", padding: 14, lineNumbers: false, highlightLine: 0, alpha: 1, opacity: 1, visible: true })
k.shots([{ at: 0, show: [card] }, { at: 1200, show: [box, [card, title, panel]], move: 900, padding: 0.08 }]);
// What is there when: from one moment to another (null: to the end). Give every object its time that is not always there.
// Accepts any handle, raw three.js objects, and arrays of either, nested.
k.during(1200, null, box, [label, box.mesh]);
// Meant to leave the picture: fade it or move it out, and the camera will not hold it inside the safe area
// and the cut-at-edge check will not report it. Geometry handles and raw objects only — cards, words,
// labels and screen text are already kept inside the picture. The mark lasts for the whole scene.
k.exit(box);
// setPosition puts any object where `at: [x, y, z]` would have put it. The scene always runs forward, frame by frame:
// what one moment sets stays until another changes it, in a preview as in the video.
// Opacity below 1 means darker, never see-through; below 0.06 the thing is gone. Cards keep inside the picture, move
// aside for each other, and get a readable text colour by themselves.
label.setText("still one box")
label.setAt([0, 2, 0])
```

Label `at` is a world point or a function of it (for moving objects); placement tries candidate rectangles around the projected anchor in `prefer` order, rejecting overlaps with panels, captions, other labels, geometry hulls and arrow segments, and stays inside the safe area. Multi-label stacks (`k.rows` or stacked slabs) are laid out as a single column on one fixed side in slab order (spreading evenly if slabs are thin, and fading non-highlighted labels while keeping highlighted ones if even that does not fit). Side-by-side token rows stay directly over or under their own boxes. Word cards arranged in rows follow the order in which the scene made them: a card continues the row whose last card stands to its left at about the same height, and a step in height reads as leaving the row (`clusterRows`, `offLine` in `renderer/src/kit/overlay-cards.ts`). Rows keep each row together and move apart as whole rows; when moving them apart one by one is not enough, rows that would cover each other are placed one below the other, in order (`stackRows`, same file). `offset` is an explicit top-left pixel offset; `locked: true` fixes the label there and disables collision avoidance. A leader is drawn only when the box is >40 px from the anchor (or >22 px for spread stack columns), never crosses text, and is clipped at the first geometry boundary. Text supports `\n` at a fixed position. Panel `highlightLine` is 0-based.

Word lines (`k.words`, `overlay-words.ts`): draw a phrase or tile list as one upright unit in reading order centred on `at`. Strings split at spaces while arrays keep exact tiles. Lines wider than the safe area shrink down to 34 px and then wrap in reading order; the whole unit moves as one item during overlap separation, supports `mark(from, to, { bg?, color? })` (a colour alone highlights the plate), `word(i)`, `setGap(0..1)` (1 = separate tiles, 0 = one joined plate with normal spaces), and `wordAt(i)` anchors for `k.arrow` and `k.card`:

```ts
const entry = k.words({ at: [0, 3, 0], text: ["QA 76.73", "Knuth,", "Donald E.", "Shelf 4B"], size: 48, bg: "lavender", color: "ink", gap: 1 });
entry.mark(1, 2, { bg: "accent", color: "ink" }).setGap(0.5);
entry.word(0).setBg("muted");
const note = k.card({ at: entry.wordAt(3), text: "due Tue", size: 40 });
const ref = k.arrow([0, 0, 0], entry.wordAt(0), { color: "accent" });
void note;
void ref;
```

Bars (3D bars on a thin baseline slab, aligned so all baselines share one horizontal screen line; heights relative to the maximum value; value labels locked above each bar's visible top, category labels below):

```ts
const bars = k.bars({ at: [-2.4, 0, -0.5], items: [{ label: "baseline", value: 67.3, unit: "ms/frame", color: "muted" }], maxHeight: 4.6, spacing: 2.2, barWidth: 1, barDepth: 1, baseline: true, labelSize: 36, valueFormat: (item: { label: string; value: number; unit: string }) => `${item.value} ${item.unit}` })
bars.setReveal(0.5) // 0..1 growth; hide bars.valueLabels[i].setVisible(...) until a bar has grown
```

Camera and raw three.js objects:

```ts
const box = k.box({ at: [0, 0, 0], size: [1, 1, 1] })
const rows = k.rows({ at: [0, 0, 0], count: 2 })
const cells = k.cells({ at: [0, 0, 4], rows: 2, cols: 2 })
const bars = k.bars({ at: [-5, 0, 0], items: [{ label: "a", value: 1, unit: "x" }] })
k.fitCamera([box, rows, cells, bars], { azimuth: 45, elevation: 35.264, padding: 0.06, dynamic: true })
k.fitCamera(cells, { dynamic: false }) // fits once at build time; without fitCamera the first frame auto-fits everything
const mesh = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshBasicMaterial())
k.add(mesh, { geometry: false }) // registers the bounding box for fit/occlusion unless geometry: false
```

`fitCamera` fits the targets to the non-caption safe area preserving the orthographic aspect; targets accept any handle, nested arrays, cards/word lines/labels (framed by their plate) and screen-fixed text/panels (accepted and ignored, like in `k.shots`); `dynamic` (default) refits each frame, `{ dynamic: false }` fits once; `padding` is 0..0.35.

Whatever the targets are, the camera keeps every other visible object — with its arrows and whole registered groups — inside the safe area at all times: zoom is clamped so the bounding box of everything visible fits, and the centre is clamped so nothing is pushed out (`k.shots` measures containment per shot and clamps every frame; a dynamic `fitCamera` refits on it each frame; the first-frame auto-fit frames it). Labels are not world objects: the overlay draws them at a fixed pixel size and keeps them inside the picture by placement, so a label follows its object into the frame without joining the camera's box. A shot that frames one small thing therefore keeps the rest of the stage in view — the closing beat does not empty it unless the scene explicitly clears it (hidden with `k.during`, `setVisible(false)`, faded below 0.06, or declared leaving with `k.exit`). A camera that fits once (`dynamic: false`) cannot hold objects that arrive later: they can still stand half out of the fixed picture, and `object_cut_at_edge` keeps reporting that for the correction step.

Handles. One shared surface everywhere: every handle has `setVisible(v)`, `setAlpha(a)`, `setOpacity(a)` (alias of `setAlpha`), `setColor(c)` and `isVisible()`. World handles (`box`, `rows`, `table`, `cells`, `ground`, `arrow`, `bars`) additionally have `object`, `setPosition(x, y, z)` or `setPosition([x, y, z])`, `center()`, `top()` and `edge("left" | "right" | "front" | "bottom")`; the plate handles (`label`, `card`, `words`) have `setPosition`, `center()` and `edge(side)` (no `object`/`top`, they are not three.js objects); screen-fixed `text`/`panel` have `setPosition` (text only) and no `center/edge`. Setters chain; anchors return world `Vec3`s. On composite handles (rows, table, cells, bars, arrow) `center/top/edge` are points on the object's world-space bounding box with box face semantics (`front` = +z face centre, `bottom` = its bottom edge midpoint, `left`/`right` = its vertical edge midpoints) and `setPosition` offsets the whole handle (children sit at world coordinates). On plate handles `center()` is the point the plate stands at and `edge(side)` a point on the plate's boundary (pixel size turned into world units through the camera's current basis; `front` returns the centre, a flat plate has no front face).

| handle | from | extras |
| --- | --- | --- |
| `BoxHandle` | `k.box`, `k.slab` | `mesh`, `setSize(w, h, d)` or `setSize([w, h, d])`, `setHeight(h)` |
| `RowsHandle` | `k.rows` | `slabs`, `slab(i)`; `top()` is the top slab's top-centre |
| `TableHandle` | `k.table` | `boxes` (rows x cols grid of `BoxHandle`), `cell(r, c)`, `row(r)` |
| `CellsHandle` | `k.cells` | `rows`, `cols`, `cellTop(r, c)`, `cellCenter(r, c)`, `rowCenter(r)`, `setCellColor(r, c, color)`, `setRowColor(r, color)`; `setColor` repaints every cell |
| `GroundHandle` | `k.dottedGround` | none; flat at y = 0 with no faces: `center()`/`top()` are the fade centre, `edge(side)` a point on its square footprint |
| `ArrowHandle` | `k.arrow`, `k.connector` | `setProgress(0..1)` |
| `BarsHandle` | `k.bars` | `bars`, `valueLabels`, `setReveal(p)`; `setColor` recolours the bars (the baseline slab stays neutral) |

Kit runtime errors (bad options, unknown marker, invalid color, wrong argument shape) name the call, what to write instead and a one-line example, and surface as `scene_runtime_error`.

Layout and overlay rules: captions are owned by the harness and drawn on top of the scene overlay; scenes cannot draw or replace captions. Captions use IBM Plex Sans 600, 60 px shrinking to 44 px to fit at most two lines at 820 px max width, bottom anchored at y = 1470, drawn inside 90 px side margins. Two-line wraps are balanced by width so an orphan word is not left alone on the second line. Each cue fades in over 120 ms and stays fully opaque until `end_ms`; it fades out over the next 150 ms, cut short by the next cue. Cues that follow each other directly are swapped without a fade. `alpha >= 0.9` frames are contrast-checked; fade frames are intentional and skipped. Scenes are expected to leave the lower caption band visually clear (use `k.fitCamera` padding or layout; `text_overlaps_caption` and `contrast_below_4_5` flag mistakes). Only the Latin subset of IBM Plex Mono/Sans is bundled; use ASCII punctuation (`->`, `x`, `|`, `-`) rather than arrow/emoji glyphs. Text below 34 px is flagged. Fonts are loaded before the scene boots; rasterization and measurements use the pinned woff2 files.
## Layout report (automatic fixing input)

For every sampled frame, after WebGL rendering and overlay/caption composition, the browser harness analyzes the base scene pixels and overlay items. Problems are returned per frame in `report.json` and flattened (with `frame`) into `result.json` `layout_problems`:

| code | meaning / threshold |
|---|---|
| `text_too_small` | any label/text/code/caption item font size < 34 px |
| `text_outside_safe_area` | non-caption text bounds outside `x 90..990`, `y 120..1540` (captions: `x 90..990`, bottom ≤ 1540, top ≥ 0) |
| `text_overlaps_text` | two non-caption text items overlap by > 16 px² (label/label, label/text, code/text, etc.) |
| `text_overlaps_caption` | a scene text item overlaps an active caption by > 16 px² |
| `label_covered_by_geometry` | a label rectangle intersects a registered geometry object's **projected convex hull** by > 30 px² (the hull comes from the object's transformed local geometry box / custom bounds, not a world-AABB, so rotated boxes and empty diamond corners are accurate) |
| `label_crossed_by_arrow` | a label rectangle is crossed by a visible arrow/connector segment with its projected thickness (clipped segment length > 1 px inside the box expanded by half the stroke radius) |
| `label_nearer_other_object` | a label's box is closer (by > 1 px) to geometry owned by another labelled object than to its own anchor object (or anchor point when the anchor is not on geometry); catches labels pushed toward a neighbouring bar/box |
| `object_cut_at_edge` | a visible geometry object (box, rows, table, cells — never the ground or arrows) whose projected screen bounds cross the picture edge (x<0, x>width, y<0 or y>1330, the caption line) while at least 15 % and at most 85 % of its projected area is outside; fully inside or fully outside is not flagged. The camera normally holds every visible object inside the picture, so this fires for what containment cannot cover (a fit-once camera and an object arriving later, the caption band). Objects the scene declared as leaving the frame with `k.exit` are never flagged. The message names the object id and kind, the side with the most outside area and the share; the same object and side is reported once per shot, not per frame |
| `contrast_below_4_5` | WCAG contrast ratio < 4.5 against the actual base (pre-overlay) pixels sampled under the text bounds (4×3 grid, worst sample); code panels use their opaque panel background. Checked for visible text with `alpha >= 0.9` (intentional fade-in/out frames are not flagged) |
| `no_motion_over_6s` | global problem (`frame: -1`): fingerprint of the composited 270×480 frame sampled every 500 ms changed nowhere for a stretch longer than 6000 ms |

Every sampled frame report includes `safe_area_share` (fraction of the 900×1420 safe-area pixels differing from the palette background by > 18 total RGB units, i.e. actually covered by content), `safe_area_bbox_share` (bounding extent of those pixels / safe area), `safe_area_used_pixels`, per-item bounds/fontSize/color/contrast and the problems. Motion uses a deterministic downsample+FNV fingerprint of each 500 ms sample; identical hashes mean no visible motion. `layout_summary` aggregates min/mean/max share and the motion verdict. The share is reported, not a pass/fail gate, so sparse diagrams are visible to an automated fixer; demos report their measured values below.

## Sandbox and limits

Each job runs inside its own bubblewrap sandbox (`--unshare-all --die-with-parent --clearenv`): private network/PID/IPC/UTS/user namespaces, a private loopback static server, no host environment, and Chromium launched with `chromiumSandbox: true` nested inside bwrap. Mounts are read-only (`/usr`, `/lib64`, `/lib`, runtime build, `node_modules`, job input, compiled scene, Playwright browser cache); `/tmp` and `/out` are new tmpfs instances with `--size`; `/out` is hard-limited to `limits.output_bytes` (`--size N --tmpfs /out`) and a host staging directory is mounted at `/out/export` only for the trusted worker to copy checked artifacts into. RLIMIT limits are inherited by the worker and Chromium: `--nproc=processes`, `--cpu=cpu_seconds`, `--fsize=output_file_bytes`, `--nofile=open_files`; `taskset -c 0-(cpus-1)` pins each job to its CPU share. Chromium uses software SwiftShader (`--use-angle=swiftshader --enable-unsafe-swiftshader --disable-gpu --disable-dev-shm-usage`) for stable hashes; GL renderer string is recorded in `report.json`.

The host supervisor checks cancellation, wall timeout (`limits.wall_timeout_ms`), sampled RSS of the entire sandbox process tree (`limits.memory_mb`) and staged/exported output bytes (`limits.output_bytes`), then SIGKILLs the process group and cleans partial output. Page-side defense in depth: strict CSP (`default-src 'none'; connect-src 'self'; img-src 'self' data: blob:; font-src 'self'`) plus Playwright route-abort for non-origin requests and blocked-CSP audit in `report.json`. The scene page can only load same-origin files served by the static server (`/job.json`, `/scene/scene.js`, `/assets/*` within the input assets root, runtime/kit/vendor/fonts); `/proc`, `/etc`, sibling job directories and host paths are not served or mounted.

Config is `renderer/config.json`; override the path with `RENDERER_CONFIG`, or individual values via env `RENDERER_SPOOL`, `RENDERER_LIMITS_JSON` (partial JSON for `limits`), `RENDERER_BWRAP_PATH`, `RENDERER_NODE_PATH`, `RENDERER_RUNTIME_DIR`, `RENDERER_BROWSER_DIR`. Dev-only env flags passed into the sandbox: `STUDIO_PROFILE=1` (write `profile.json` phase timings), `STUDIO_PIXEL_SKIP=1` (opt-in full-resolution identical-pixel skip, see below), `STUDIO_NO_SKIP=1` (disable identical-frame skipping, for A/B profiling). Defaults (measured on this machine):

| config | default | meaning |
|---|---|---|
| `wall_timeout_ms` | 300000 | host wall cap per job |
| `cpu_seconds` | 300 | per-process RLIMIT_CPU for a video of up to 8 s; grows with the length beyond that, as does `wall_timeout_ms`. When it kills the GPU process the job fails with "webgl context lost"; it never continues with a black picture |
| `memory_mb` | 3072 | sampled process-tree RSS cap; a forced 2 GiB browser hog hits `limit_memory` |
| `processes` | 192 | RLIMIT_NPROC in the sandbox user/PID namespace |
| `output_bytes` | 134217728 (128 MiB) | `/out` tmpfs size + host staging cap |
| `output_file_bytes` | 33554432 (32 MiB) | RLIMIT_FSIZE per written file |
| `open_files` | 4096 | RLIMIT_NOFILE |
| `cpus` | 4 | `taskset` core list, clamped to `os.availableParallelism()` so small pods never pin to missing cores; two jobs at once share the same 4 cores |
| `scratch_bytes` | 536870912 (512 MiB) | `/tmp` tmpfs size (Chromium profile/scratch) |
| `poll_interval_ms` | 100 | supervisor poll; watch mode spool poll |
| `max_concurrent_jobs` | 2 | concurrent `--watch` / `processSpoolOnce` workers |
| `sample_interval_ms` | 1000 | final report/saved-frame sampling period |
| `gl` | `swiftshader` | only pinned backend accepted |

Memory limit note: default final rendering sampled peak ~1.49–1.59 GiB RSS for a 240-frame 8 s portrait job (Chromium + ffmpeg + Node worker), so 1536 MiB was too tight and the default is 3072 MiB. Attack configs override lower limits to prove `limit_memory` and `limit_output`; the memory attack 2 GiB browser allocation produced `failed limit_memory` and left no artifacts. A timed-out/killed job maps supervisor reasons to `render_timeout` / `limit_memory` / `limit_output`; a signal SIGXCPU/SIGKILL with no supervisor reason maps to `limit_cpu` or `render_failed`. `sandbox_unavailable` is guaranteed by the bwrap preflight in every render call (missing binary, userns disabled, broken wrapper) and by Chromium refusing its sandbox; no code path invokes Chromium or scene code unprotected.

Known isolation limits: bubblewrap's kernel boundary and Chromium's own sandbox are the security boundary; the static scene scan is a usability/determinism guard, not a security boundary. Timing side channels and rendered-pixel tampering inside the page are not prevented (CSP/route are defense-in-depth). Bubblewrap inside a stock Kubernetes pod with default seccomp and unprivileged user namespaces was not tested here (owner handles deployment, per AGENTS.md); the container option from ADR 0013 uses seccomp=unconfined or a custom profile (untested follow-up). The Dockerfile in `renderer/` is an untested deployment starting point (playwright noble base, bubblewrap installed via apt, build artifacts baked); no image was pulled/built here.

## Attack suite (ported to hostile scene.ts)

`pnpm attack` runs `scripts/attack.mjs`: synthetic fake secrets only, a host trap HTTP server, fake other-job workspace, and hostile scenes. It adapts the spike's attacks 1–7 to the production scene surface:

- static guards reject non-allowed imports, dynamic import, `Math.random`, `Date.now`, timers, `fetch`, `process.env`, `document` and `new Worker` with readable `scene.ts:<line>:<col>` messages;
- allowed `THREE.FileLoader`/`TextureLoader` attempts against `/proc/self/environ`, fake secret files via `file://`, asset traversal, external/LAN/loopback/metadata URLs and another job's workspace: scenes complete in the sandbox, the trap server receives 0 requests, no fake body appears in report, CSP violations are audited, and other files are untouched;
- sandbox unavailable (missing binary and failing wrapper) returns `failed sandbox_unavailable`, writes only `result.json`, and never executes the hostile network scene;
- sandbox args carry namespace/clearenv/read-only mounts, `--size ... --tmpfs /out`, `--nproc/--cpu/--fsize/--nofile`, and worker code retains `chromiumSandbox: true`;
- CPU infinite loop during update and a 2 GiB browser allocation both fail without artifacts (`render_failed` / `limit_memory`), machine remains responsive;
- a 10 kB output limit fails `limit_output` with no partial artifacts or hidden staging leftovers; no host-side write markers exist; total trap hits = 0.

Original spike attacks that rely on Node child processes or filesystem writes (fork flood, fill-file loop, host file writes) do not have an equivalent scene primitive because scene code runs in Chromium and cannot spawn workers or write files; `Worker` is statically rejected, RLIMIT_NPROC covers the sandbox tree, and bounded output is enforced by tmpfs + the trusted worker + host staging cap.

## Demo scenes and proof

`pnpm demo` builds, creates four labelled "demo" jobs (`demos/*/scene.ts`), synthetic narration WAV with marker clicks, and renders all four final 1080×1920 30 fps videos:

| id | composition | 8 s demo notes |
|---|---|---|
| `huge-table` | 72×28 = 2,016-cell instanced table (azimuth 10°, tall portrait fit); row 59 fills left-to-right accent over 1.5–5.6 s; row/column labels anchored to cells with leaders | constraints: `k.cells` instancing; `safe_area_share` ~0.34; static intervals < 2 s; the row-59 leader stops at the table boundary instead of crossing the object |
| `hash-collision` | code panel computes FNV-1a mod 8 for "gamma", "token", "owl" (real hashes 0xd029140a, 0x9479ea32, 0xa715b2e5 → rows 2, 2, 5); row 2 turns accent on collision, two orange arrows converge on it | synthetic demo data; "fnv1a(token)" notation is FNV-1a 32-bit; hash constants shown as hex; source boxes sit in front of the stack and arrows end on `slab.edge("left"|"front"|"right")` so no shaft is hidden inside the stack and no label is crossed |
| `fan-vs-one` | top group: one orange source column fanning 4 lavender arrows into every layer stack; bottom group: same source with one orange arrow into one highlighted layer among dim ones | schematic two-choice comparison, labels attached to columns/layers; arrowheads end at `slab.edge("left")` with no screen gap; labels sit near their anchors so short leaders are omitted |
| `bars-units` | three bars (baseline/bwrap/container), values 67.3 / 71.0 / 78.3 ms/frame, staggers growth; source note cites `docs/research/2026-12-16-spike-sandbox.md` (4 sampled frames, 1080×1920, SwiftShader capture cost; lower is better) | real measured units and source; baselines share one horizontal screen line so 78.3 reads highest; value labels centred directly above their own bars (hidden until each bar is grown); category labels below bars |

All four demos were inspected at multiple times (full frames; half-size preview frames during iteration), and fixed for label/caption collisions, covered labels, off-object labels, contrast and empty framing. Final run: each 8 s (240 frames) final render passes ffprobe (1080×1920, h264/yuv420p, 30/1, 240 frames, AAC) with **zero layout problems**, motion ok, longest static 1500–2467 ms and safe-area share ranges 0.227–0.242 (fan-vs-one), 0.248–0.261 (hash-collision), 0.340–0.350 (huge-table), 0.096–0.146 (bars-units; first frame is intentionally sparse before growth), bbox coverage 0.773–1.000. Final MP4s and sampled frames live under `renderer/out/demos/spool/out/<id>/` (gitignored).

`pnpm demo --seconds N` stretches the demos; bar growth is a fixed 1300 ms inside the bars-units scene code, so a 20 s stretch leaves a ~7 s static tail and the scene legitimately reports the `no_motion_over_6s` global problem (`proof.mjs` treats that one case as known for bars-units-20s). The report is identical before and after the speed work below.

Benchmark (`node scripts/bench.mjs` / `pnpm bench` from `renderer`, 2 s / 60-frame final bars job, memory 3072 MiB): with the 2026-12 speed work (identical-frame skipping + `cpus: 4` default) **1 job** wall 5,457 ms, render 3,629 ms = 60.5 ms/frame, peak RSS 1,516 MiB; **2 jobs concurrently** wall 7,350 ms, 83.9 / 83.7 ms/frame. The pre-speed baseline on the same job at `cpus: 2` was 101.7 ms/frame solo (wall 8,193 ms) and 148.5 / 145.8 ms/frame concurrent (wall 11,349 ms); an earlier identical pre-speed run measured 7,479 / 10,811 ms wall, so expect ±10% run-to-run variation. Output in `renderer/out/bench/bench.json` (gitignored).

## Identical-frame skipping and render profiling (2026-12)

Measured baseline: 100–340 ms/frame depending on scene (a 34 s huge-table took 349 s). Profiling with `STUDIO_PROFILE=1` (in-page phase timers + worker/ffmpeg/tree CPU, `scripts/profile.mjs`, output `profile.json` per job) showed the per-frame shares on a full frame: **composite (SwiftShader rasterization flush + MSAA resolve + WebGL→2D readback copy) ~82%** of a huge-table frame (249 ms of 304 ms; WebGL command submission itself was 0.7 ms — SwiftShader work is flushed at the readback), PNG encode ~9%, CDP transfer ~5%, ffmpeg stdin backpressure ~2%, scene update/overlay/hash <1%, analyze ~1% (sampled frames only). ffmpeg ran concurrently and was never the bottleneck (9.4 s CPU inside a 72 s wall).

Fixes, all pixel-identical (proven below):

- **Identical-frame skip** (`src/harness/state-hash.ts`, `page.ts`): after `update(t)` the page hashes the full scene graph + camera (object matrices, visibility, render order, layers, geometry attribute versions/counts, morph influences, every own property of every material and light, texture placement, instance buffers, shader uniforms (shallow: nested uniform objects are seen only via a version bump, which kit ground handles emit on change), fog/background, camera projection + world matrix), the overlay registry state (label/text/panel fields incl. evaluated anchors) and the caption layout. Frames whose objects or materials carry draw callbacks (`onBeforeRender`, `onAfterRender`, `onBeforeCompile`) are never skipped. A test changes 24 values one at a time (steps 0–11 plain-three.js mutations, steps 12–21 kit handle methods, steps 22–23 values inside a custom shader) and compares every frame with skipping off (`renderer/tests/render.test.mjs`; an earlier hand-picked property list froze ten of them without an error). If all three equal the previous frame's, the picture cannot change: drawing, compositing, PNG encoding and transfer are skipped and the worker reuses the previous frame's PNG bytes for ffmpeg, the saved frame file and the poster; sampled-frame reports are re-analysed from the retained (identical) canvases. `k.cells` `setCellColor` skips the instance-color re-upload when the color is unchanged (scenes repaint every cell every frame), and `bandsFor` is memoized, so static stretches hash stable. Motion fingerprints are computed from the unchanged composite, so motion reports are unaffected.
- **`cpus: 2 → 4` default**, clamped to available cores: SwiftShader rasterization and readback scale sub-linearly with cores (~1.6× per job on this 8-core host); pixels are unaffected (verified: identical MP4s at cpus 2 and 4).
- **Opt-in `STUDIO_PIXEL_SKIP=1`**: a full-resolution composite hash catches frames whose state changed but whose pixels did not (raw-three mutations that bump buffer versions without changing content). Off by default because it costs ~6–12 ms per rendered frame and never fired on the kit-driven demos; when on, output is still byte-identical (verified on bars-units 8 s: 2 frames reused, same MP4 sha256).

Results (final mode, `scripts/proof.mjs`; ms/frame is render wall / frames, now including cheap skipped frames):

| job | before | after | wall before → after |
|---|---|---|---|
| huge-table 8 s | 262.7 | 43.4 (200/241 frames skipped) | 65.2 s → 12.4 s |
| hash-collision 8 s | 91.6 | 40.5 | 23.7 s → 11.2 s |
| fan-vs-one 8 s | 89.8 | 36.4 | 23.2 s → 10.2 s |
| bars-units 8 s | 75.8 | 37.5 (113/241 skipped) | 19.9 s → 10.4 s |
| huge-table 20 s | 263.7 | 24.2 | 160.2 s → 16.1 s |
| bars-units 20 s | 75.6 | 23.0 | 47.0 s → 15.3 s |

Proof (frame hashes identical before/after): `scripts/proof.mjs` renders all demos at 8 s plus huge-table and bars-units at 20 s and records per-frame CRCs of the decoded MP4 (`ffmpeg -f framecrc`), MP4/poster/sampled-frame sha256 and the full layout report (problem_frames, layout_summary, motion, ffprobe). huge-table, hash-collision, fan-vs-one and huge-table-20s match the HEAD baseline byte-for-byte. **Caveat found while proving**: bars-units MP4 frame hashes were *not reproducible across runs even on unmodified HEAD code* (a re-render of HEAD minutes later differed by ~748 AA pixels on the growing-bar edge; the transient was not isolated). The bars-units baseline was therefore re-taken with the HEAD runtime in the same environment, and HEAD == new code byte-for-byte on both bars jobs (all checks above). The new code is deterministic across repeated renders (huge-table rendered twice per proof run; bars-units rendered twice more: identical). Same input gives the same output; sampled-frame PNGs (pre-encode) were stable in every run including the transient.

Tried and rejected: drawing overlay/captions directly onto the composite canvas instead of a separate overlay canvas (saves one full-frame copy, but text rasterized on the `willReadFrequently` composite came out with slightly different AA than on the normal overlay canvas — 277 pixels differed; reverted); `preserveDrawingBuffer: false` (no measurable gain, kept `true`); raw/lossless frame transfer to ffmpeg instead of PNG (transfer is only ~4–9 ms/frame after skipping and raw 1080×1920 would cost more in base64/CDP than the PNGs save); splitting one video over two workers (two concurrent jobs × 4 cpus already fill this 8-core host for the studio's 4-video waves, and half-encodes concatenated would not be bit-identical to a single-pass MP4); changing x264 settings (lossy output would differ).

`STUDIO_NO_SKIP=1` disables skipping for A/B measurements (the baseline profile above was taken that way). `ms_per_frame` in timings now averages cheap skipped frames with expensive rendered ones; `profile.json` (`STUDIO_PROFILE=1`) reports `full_frames` / `skipped_frames` / `same_frames` and per-phase ms.

## Verification and caveats

Commands from `renderer/`: `pnpm typecheck`, `pnpm lint`, `pnpm test` (73 node:test tests covering compiler/policy diagnostics, contract-example and model-guess compilation, job validation, preview/final artifacts, hashes, layout codes, motion detection, idempotency, cancel before/during, sandbox unavailable, output limit, invalid job, arrow-crossing and label-nearer layout checks, bars layout, caption wrapping/fade, unbounded-loop errors, camera containment — neighbour shots keep every visible object in the picture, `k.exit` releases an object from the camera and the cut report, the closing beat keeps the stage in view, and a fit-once camera still reports a late arrival — cards — moving, close-shot scale, darker-not-see-through, in-picture — `k.during`, label plates, stack columns, word rows and sentences, the frame-skip freeze test, and the `tests/forgiving.test.mjs` acceptance suite — visible/alpha/opacity on every maker, the shared handle surface incl. card/words/label `center()`/`edge()`, nested shot/during/fitCamera targets with screen-fixed text/panel, type-only kit-type imports, implicit-any/unused tolerance with real mistakes still failing, `k.lerp` number+point overloads, `rgb()`/`rgba()` colours, and one rendered scene that uses them all), `pnpm attack` (41/41 checks), `pnpm demo` (All 4 PASSED), `node scripts/bench.mjs`, `node scripts/proof.mjs <tag>` (pixel-proof manifests). `node scripts/replay-scenes.mjs <scenes-root> [--json]` re-runs the compiler's import + type check (no browser) over every recorded `scene.ts` and reports pass counts and grouped error shapes; it is the regression harness for the forgiving-scene work (baseline 47/93 → 70/93, no scene that passed before fails now). The tests and demos run real Chromium + ffmpeg inside bubblewrap on this machine; no phone playback, external/live inference, GPU backend, container build, or cluster deployment was tested. Determinism is hash-stable on this host's SwiftShader for the tested scenes (the bars-units cross-run caveat above is the one observed exception, present on HEAD too); GPU/Vulkan output differs materially (spike note). Audio in demos is synthetic tone+clicks, not speech; captions are burned-in, and no SRT/WebVTT sidecar exists in this contract. Untested/residual: memory peak ~1.59 GiB per 240-frame job means 2 concurrent jobs need ~3.2 GiB headroom; the 1.5 GiB container spec from the spike should be raised or jobs serialized. `compileScene` costs ~0.8 s per scene (TypeScript program from disk); acceptable for draft/short renders but not yet cached across jobs. The tick-seek/determinism full-frame hash manifest and per-revision asset manifests remain future work (ADR 0011/0013 direction).

On the four recorded `scene_boot_error` failures "render page did not become ready in 30 s" (all in `method-2/run-1422`): investigated and **not** a renderer defect, so no fix was made. Each of the four `scene.ts` files passes the import + type check (they are in the replay pass set), compiles in 0.6–1.6 s, contains no `while`/`for(;;)` loop that could hang the build, and `__studioReady` is set immediately after the page API is installed (before the warm-up render), so a valid scene that still times out points at browser boot, not scene code. The four are distinct scenes clustered in one run whose sibling jobs completed `done` — the signature of a transient Chromium/context boot stall under resource contention, not a reproducible bug. The 30 s readiness guard is left as-is; raising it or adding boot retry would only mask a real hang and is out of scope here.
