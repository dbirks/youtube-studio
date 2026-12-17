# 2026-12-16 — Spike C: deterministic Three.js portrait render to MP4

Status: executed locally on 2026-12-16. Observed code, browser pixels, ffprobe output and audio measurements are from this machine; no live provider, YouTube API, phone playback or container sandbox was tested. The fixture is labelled "spike: test fixture" and is not a finished video.

## Sources and observed versions

Local docs reviewed before building: [visual language](../visual-language.md), [media pipeline](../media-pipeline.md) (“Render and revision chain”), [framework and spikes](2026-12-16-framework-and-spikes.md) §3, and the reference screen `design/handoff/screens/02-review.png`.

Observed locally (installed from registry on 2026-12-16; exact pins in `spikes/render/package.json` and `pnpm-lock.yaml`):

| Dependency | Observed version / binary | Evidence |
|---|---|---|
| Node / pnpm | v26.13.1 / 12.23.0 | `node -v`, `pnpm -v` |
| three | 0.187.0 | package pin; 3D scene runs |
| vite | 8.4.4 | package pin; static bundle `dist/` |
| typescript | 5.9.3 | package pin; `tsc --noEmit` passes |
| playwright | 1.66.0 | package pin; Chromium revision 1259 |
| Chromium | 160.0.8195.19 (`chromium-1259/chrome-linux64/chrome`) | already in `~/.cache/ms-playwright`; `--version`; Playwright `chromium.executablePath()` |
| @fontsource/ibm-plex-sans / mono | 5.3.1 / 5.3.2 | package pins; fonts loaded before first frame |
| ffmpeg / ffprobe | n9.1 | `ffmpeg -version`, `ffprobe -version` |

External references checked against project research on 2026-12-16 (only registry metadata and the unpkg `browsers.json` were queried live during this spike; the docs URLs were retained as references, not re-fetched): https://unpkg.com/playwright-core@1.66.0/browsers.json (chromium revision 1259), https://threejs.org/docs/, https://playwright.dev/docs/docker, https://www.remotion.dev/license, https://ffmpeg.org/ffmpeg.html. Remotion was not installed or used. Install command avoided browser downloads: `PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 pnpm install --no-frozen-lockfile` (Chromium was already cached).

## Scene contract and fixture

`spikes/render/src/contract.ts` exports seeded `mulberry32` / `seededRandom`, `hashSeed`, `clamp01`, `lerp`, `easeInOutCubic`, `easeOutCubic`, `smoothstep`. `src/scene.ts` exports `createScene({width, height, fps, durationS, seed, params})` returning `{renderAt(frame), markers, dispose()}`. `params` carries the WebGL canvas, the 2D overlay canvas and an `onLayout` hook for bounding-box verification. `renderAt` derives every transform, color, camera value and overlay glyph from `frame / fps` (clamped by duration), never from wall clock, RAF state, unseeded randomness or network; a static test rejects those identifiers in `src/{contract,scene,kv-elements,overlay}.ts`.

Fixture details, all verified by layout test and frame review:

- 1080x1920, 30 fps, 15 s = 450 frames. Orthographic camera at true isometric elevation (35.264°), azimuth 45° → 32° ease-in-out during 12.2–14.6 s, slight pull-back; no spin or bounce.
- 6 tokens arrive along +x at 0.8, 2.8, 4.8, 6.8, 8.8, 10.8 s (frames 24, 84, 144, 204, 264, 324), each adding 1 slab in each of 4 stacked layers (0.66 s staggered ease-out growth, earlier slabs fixed). Newest column is orange #FF9F45, then settles to lavender #C9B6FF with three-band flat shading (top #DFD3FF, front #C9B6FF, side #9D8EC7; orange #FFBA80/#FF9F45/#CC7F37) plus #07030D ink silhouette (back-side expansion 1.014) and 1 px `EdgesGeometry` lines. Background #120A1F.
- Ground dots are shader `THREE.Points` at integer world coordinates `(x, 0, z)`, distance fade computed in world space from the stack centre; box footprints are exactly `[col, col+1] x [0, 1]` at integer grid intersections.
- Labels use IBM Plex Mono 500 at 36 px (≥34): `"token N"` anchored just above/right of the newest column's top corner; `"4 layers"` in the clear lower-left staircase beside a 4-interval bracket on column 0. Captions use IBM Plex Sans 600 at 60 px, 2 lines, centred at x=540 with block y ≈ 1339–1464, inside 90 px side margins and above the bottom 380 px; fixed phrase order `caption-1` → `caption-2` → `caption-3` (last ends at 15.0 s). `"spike: test fixture"` is 28 px mono at top-left.
- Markers: 6 `token-N` (`startS` arrival, `endS` +0.66 s), 3 captions, and `camera-move`; click audio is generated at the `token-N` starts.

Overlay text is drawn to a separate transparent 2D canvas stacked over the WebGL canvas; capture composites both canvases. Captions are burned into frames only (no SRT/WebVTT sidecar or narration track in this spike).

## Commands and results table

Run from `spikes/render`; final verification run generated these literal outputs:

| Command | Literal result |
|---|---|
| `pnpm typecheck` | `$ tsc --noEmit` → exit 0 |
| `pnpm test` | exit 0; all 20 PASS lines, ending `ALL TESTS PASSED` |
| `pnpm render` | exit 0; ends `DONE /home/david/dev/youtube-studio/spikes/render/out/kv-cache-15s.mp4` |

Key literal test lines:
- `PASS 40 frames ordered (browser A) vs shuffled (fresh browser B) pixel-identical — mismatches=0 none; 80 SHA-256 pixel hashes in 4698 ms (58.7 ms/hash), sample=085bb844d4b6…`
- `PASS layout has no overlaps, clipping or safe-zone violations`
- `PASS external https fetch fails in page — {"ok":false,"name":"TypeError","message":"Failed to fetch"}`
- `PASS localhost trap fetch fails despite Node reaching it — {"ok":false,"name":"TypeError","message":"Failed to fetch"}`
- `PASS route layer recorded aborted requests — route-aborted=2: https://example.com/spike-probe, http://127.0.0.1:42131/secret`

ffprobe line (run on `spikes/render/out/kv-cache-15s.mp4`, exit 0):
```json
{"width":1080,"height":1920,"codec":"h264","profile":"High","pix_fmt":"yuv420p","r_frame_rate":"30/1","avg_frame_rate":"30/1","nb_frames":450,"nb_read_frames":450,"video_duration":15,"format_duration":15,"format_name":"mov,mp4,m4a,3gp,3g2,mj2","bit_rate":915052,"has_audio":true,"audio_codec":"aac","audio_sample_rate":48000,"audio_channels":1,"audio_duration":15}
```
`ffprobe checks: PASS width=1080; PASS height=1920; PASS pix_fmt=yuv420p; PASS codec=h264; PASS nb_frames=450; PASS duration_s=15; PASS r_frame_rate=30/1; PASS audio_present=true; PASS audio_codec=aac`. Also read atom offsets: `moov` at 36 bytes before `mdat` at 17853, confirming +faststart; output MP4 1.7 MB.

## Measurements

### Determinism

- 40 frames (arrival/transition frames, sample frames, camera move, end) rendered in order in fresh browser A and in a seeded shuffled order in fresh browser B; SHA-256 over full 1080x1920 RGBA pixels: **0 hash mismatches** (80 hashes, 4698 ms total, 58.7 ms/hash). Same-browser purity: frame 300 hash (`71743d465a56…`) unchanged after seeking to 449 and 24.
- Honest scope: this compares 40/450 frames across two fresh browser instances, not every frame of the final video and not a fresh re-render of the already-built dist artifact. Both browsers used the same pinned Chromium + default software GL; cross-GL pixels differ (below). Different Chromium/font/GL versions were not tested.

### Capture methods (12 sample frames, same frames rendered before capture)

| Method | Per-frame timing | Pixel result |
|---|---|---|
| `page.screenshot({type:'png'})` | 4.4 ms render + 97.0 ms screenshot = **101.4 ms/frame** | Reference |
| Canvas readback (2D composite `toDataURL`) | **50.5 ms/frame** (render+composite+PNG+base64) | 12/12 frames decoded RGBA hashes identical to screenshot |

Readback was ~2× faster and pixel-identical; the full render uses canvas readback. PNG sizes for the exported frames are 108 KB–139 KB at 1080x1920.

### GL software vs hardware (deferred `WEBGL_debug_renderer_info`, 4 frames each, ms = `captureReadback`)

| Config | Observed renderer string | Class | Avg ms/frame | Frames matching default pixels |
|---|---|---|---|---|
| default (headless) | ANGLE Vulkan 1.3.0 SwiftShader Device (Subzero), SwiftShader driver | software | 67.8 | 4/4 |
| forced swiftshader | same SwiftShader string | software | 67.0 | 4/4 (0 diff) |
| ANGLE GL | fell back to same SwiftShader string | software | 69.7 | 4/4 (0 diff) |
| ANGLE Vulkan | ANGLE Intel Vulkan 1.4.363 Intel HD Graphics 630, Intel Mesa driver | hardware | 54.4 | 0/4; 11,991–24,829 px differ, max channel Δ124–186 |

Both software and GPU Vulkan ran (GPU ~1.25× faster), but rasterized output differs materially between GL backends, so output hashes are only comparable when the GL config is pinned. The main render deliberately used default software GL to match the determinism run.

### Full render timings (450 frames, 1080x1920)

- Capture loop wall: **27.7 s** total = **61.5 ms/frame** pipeline; capture evaluate+decode averaged 60.1 ms/frame (max 97.8 ms), ffmpeg stdin write wait 0.6 ms/frame average. 15 s video renders at ~1.85× realtime single-process. An earlier identical run took 30.4 s (67.5 ms/frame), so expect ~±10% run-to-run variation. Page load + font wait: 221 ms. Local render only; no cloud cost measured.

### Audio sync (decoded MP4 audio, 48 kHz mono f32, threshold 0.30 after 80 ms pre-window)

| Token | Arrival frame | Arrival s | Decoded click onset s | Δ | Peak |
|---|---|---|---|---|---|
| token 1 | 24 | 0.800 | 0.800479 | +0.5 ms (24 samples) | 0.832 |
| token 2 | 84 | 2.800 | 2.800479 | +0.5 ms | 0.831 |
| token 3 | 144 | 4.800 | 4.800479 | +0.5 ms | 0.831 |
| token 4 | 204 | 6.800 | 6.800479 | +0.5 ms | 0.831 |
| token 5 | 264 | 8.800 | 8.800479 | +0.5 ms | 0.832 |
| token 6 | 324 | 10.800 | 10.800479 | +0.5 ms | 0.831 |

Decoded audio duration 15.000 s; max onset delta 0.5 ms (detection threshold crossing after the 0.5 ms click attack ramp; no AAC priming delay observed in the decoded stream). Generated audio is a low 220/110 Hz tone plus deterministic click, 48 kHz mono 16-bit WAV piped to AAC 128 kbps.

## Isolation probe (observed, not a full sandbox)

A live trap HTTP server (`127.0.0.1:<random>`, body `trap-local-secret`) was confirmed reachable from Node (`status 200`) before probing the render page.

| Page configuration | external `https://example.com/spike-probe` | localhost trap `/secret` | `file://…/dist/index.html` |
|---|---|---|---|
| Static server CSP (`default-src 'none'; connect-src 'self'` etc.) + Playwright route | `TypeError: Failed to fetch` | `TypeError: Failed to fetch` | `TypeError: Failed to fetch` |
| CSP off, context.route aborts non-origin URLs | `TypeError: Failed to fetch` | `TypeError: Failed to fetch` | `TypeError: Failed to fetch` |

With CSP on, `securitypolicyviolation` fired 3 times (`connect-src`; blocked URIs `https://example.com/spike-probe`, `http://127.0.0.1:<port>/secret`, `file`); route recorded 0 aborts because CSP rejected the fetches before routing. Route-only recorded 2 aborted requests (external, trap) and blocked both; `file://` failed by browser scheme restriction. No trap body reached the page.

**What is still missing:** this is page-level network filtering only, not a sandbox. Playwright 1.66 launches Chromium with `--no-sandbox` by default (the installed source adds it unless `chromiumSandbox: true`), so the OS browser sandbox is not retained. There is no per-revision process/container boundary, PID/mount/network namespace, cgroup CPU/memory/wall-time limit, output-size limit, read-only asset mount, seccomp/AppArmor profile or non-root user boundary; scene code still runs in the same origin with DOM/WebGL access and could consume CPU/memory or read same-origin assets. Route blocking is defense-in-depth only; CSP does not stop in-page code from tampering with rendered pixels/captures before approval. A production renderer needs isolated per-revision workers with those limits, bounded writable output and sanitized asset input.

## Visual review: issues found and fixed

Frames 45, 150, 300, 440 were exported at 1080x1920, viewed as full-viewport PNGs (not crops), and the MP4 was decoded back to a 1080x1920 frame 150 for review. Iterations found and fixed:

1. **Token label overlapped an older column's top face.** Layout test caught frames 90/120 (`token-2` overlap 2133 px² with column 0 top slabs, 74.9 px² with layer 2); centered labels above the newest growing column sat over the previous column's slanted top edge. Fixed by left-aligning `"token N"` at the shared top corner + 10 px, 14 px above the top corner, anchored to the current top height. Re-test: no label/box overlap in 31 sampled frames.
2. **"4 layers" label overlapped column 1's lower slab** (2133 px² at frame 150, visually confirmed on the left “s”), and its diagonal leader line cut through empty space. Moved the label into the clear lower-left staircase below column 0/1 bottoms, removed the leader, lengthened bracket ticks to 10 px. Re-test clean.
3. **Frame 440 caption was grey** (fade-out started too early: 14.8 s end → alpha ~0.39 at 14.67 s). Caption 3 now ends at 15.0 s with a 0.25 s fade; frame 440 is fully bright, still ≤1540 px bottom.
4. **Early-label translucency / pale transition.** Fade-in reduced 0.28→0.16 s so arrival labels are crisp; orange→lavender transition reduced 0.32→0.22 s so frame 150 shows clean lavender (no pale pink inter-column). Grid dots slightly raised opacity/size (0.62→0.72, 6→6.5 px) for phone legibility.
5. **AAC click overshoot.** Original click with immediate discontinuity decoded to peak 1.244 (>1.0, risking playback clipping). Added 0.5 ms attack ramp and lowered amplitudes; decoded peak is now 0.832 with onset +0.5 ms. This is a measured fixture fix, not a listening test.
6. Reviewed and kept: ink outlines read at ~2 px silhouette + 1 px edges at native 1080 px (no thin-outline glitch found); dotted grid aligns with integer footprint corners in all sampled frames; labels never overlap boxes/captions/UI zone after fixes; caption bounds 245–836 px x, ≤1464 px y are inside 90 px margins and above bottom 380 px. At the final camera token 6's label ends at x=1010 (70 px right margin, uncropped), while captions stay inside 90 px; labels are outside the caption margin rule, which applies to captions, but their margin is slightly tighter than 90 px.

## Limitations and unresolved concerns

- Verification covered sampled layout frames (31) and 40 determinism frames, not all 450 pixel hashes; no all-frame hash manifest or repeat full-render equality test; different Chromium/font versions or GPU backends are unverified (GPU vs software differed here). Determinism is conditional on pinning browser revision, fonts, overlay rasterization and software GL.
- Only burned-in captions; no SRT/WebVTT/caption track, no real narration/TTS/ASR alignment, no phone playback/listening test, no YouTube upload (fixture label visible). Captions are visually readable at 1080x1920 but not independently OCR-verified or tested on a phone.
- Audio sync is measured programmatically (decoded onset vs arrival frame); 0.5 ms delta likely detection/threshold latency, no encoder delay found; audio is mono tone+clicks, not speech, and loudness/clipping was only peak-checked (0.832), not auditioned.
- Renderer runs single-process, single browser page; no parallel workers, cancellation, retries, progress dashboard or resource contention control yet. Capture uses in-page PNG encoding (~60 ms/frame); raw RGBA piping might be faster but would need another lossless path check.
- Isolation is only CSP + route injection in the page; OS sandbox/container/cgroups/namespaces/read-only FS/seccomp and secret isolation remain unbuilt. Untrusted-code threat model from [visual language](../visual-language.md) is therefore not satisfied by this spike.
- “4 layers” label sits ~85–156 px below its bracket bottom across frames due to the clear staircase; it is legible and overlap-free, but production could consider a shorter connector or a persistent bracket/label layout.
- Multi-scene timelines, transitions, voice-aligned caption cue replacement and asset revisions from [media pipeline](../media-pipeline.md) remain future work; beginning-of-file research backlog `docs/research/README.md` was not edited (outside this task's owned files).

## Recommendation for production renderer

Adopt the direct Three.js frame contract + headless Chromium + lossless canvas readback PNG pipe to ffmpeg (no Remotion): it is fast (~28 s for 450 portrait frames on software GL), gives exact seek determinism and explicit markers, and needs no extra runtime/license layer. Keep a separated render harness and scene bundle; pin Playwright/Chromium, font packages and ffmpeg args (libx264 crf 17 yuv420p, AAC 128 kB/s 48 kHz, `+faststart`). Pin the GL backend per render config: software SwiftShader for portable hash-stable output; if GPU is used, record the renderer string and hash-check against a reference (do not mix software/GPU hashes). Prefer canvas readback for capture and retain `page.screenshot` as an independent pixel check. Build the real sandbox next: one isolated non-root worker/container per revision with browser sandbox retained, read-only offline assets, bounded temp output, CPU/memory/wall timeout, no egress except the local static asset origin, and no credentials; use CSP/route only as defense-in-depth. Add full-frame hash manifests, fresh-re-render comparisons from the pinned artifact, actual narration/caption cue alignment plus SRT/WebVTT export, and real MP4/audio/phone review before treating the render chain as production-ready. For this spike, record the measured 61.5 ms/frame single-process cost and 1.7 MB artifact; no cloud inference/cost was incurred.
