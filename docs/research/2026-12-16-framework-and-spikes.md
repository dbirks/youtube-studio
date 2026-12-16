# 2026-12-16 — Framework, media and integration research

Status: documentation research only; no live inference, rendering, DBOS recovery, UI playback or YouTube API calls have been executed in this repository. Pin versions before using framework examples. Public docs may reflect different releases.

## 1. Pydantic AI Harness and DBOS

The fit is promising because the director's workflow is dynamic, not precompiled. Harness describes scoped subagents and dynamic workflows; DBOS integration adds durable model/tool execution and workflow/queue recovery. This is not equivalent to automatically making every Harness feature durable. Current documentation for durable task control describes limitations on interactive messaging/asking/resuming background subagents; options such as max-running-task limits and forwarding deferred calls depend on backend support. Documentation snapshots for dynamic workflows differ on whether a branch executes serially in DBOS or as concurrent separate workflows. Do not assume concurrency from an async API. Version-pin and test these cases. Treat app record, DBOS execution history and browser activity stream separately. User questions are durable application records; an answer can schedule a continuation even if built-in task messages are incompatible. Keep an immutable event ledger with monotonic per-run sequence and reconnect cursor; persisted artifact IDs, not ephemeral stream fragments, are authoritative.

Sources (checked 2026-12-16):
- https://pydantic.dev/docs/ai/harness/subagents/
- https://pydantic.dev/docs/ai/harness/dynamic-workflow/
- https://pydantic.dev/docs/ai/harness/step-persistence/
- https://pydantic.dev/docs/ai/capabilities/durable_execution/dbos/
- https://pydantic.dev/docs/ai/capabilities/durable_execution/overview/
- https://docs.dbos.dev/python/tutorials/queue-tutorial
- https://docs.dbos.dev/python/tutorials/workflow-communication

Spike A: one director dynamically requests 3 independent child tasks (research, visual, counterexample, invented at runtime); distinct validated capability grants and output refs. Use an instrumented fake model to prove actual overlapping wall time, then one configured inference backend. Kill API and workers between a side effect and its recorded result, mid-model call, during child tasks and after a user-question wait. Replay with same stable task/operation IDs; verify no duplicate logical artifacts, external effects or visible events, completed work reused, transient failures retry, unrecoverable tasks expose useful partial progress. Use transactional outbox or explicit operation reconciliation for non-idempotent external calls, not presumed exactly-once I/O. Verify cancellation, quota/backpressure, dynamic grants, depth limit, task provenance, and continuation with owner input. Record pinned versions and failure traces. If Harness durable parallel tasks fail, preserve the same director contract and dispatch bounded DBOS child workflows; don't substitute a fixed DAG.

## 2. Adaptive UI and voice-first workspace

AG-UI is an agent/UI event protocol, not a complete persistence or authorization solution. Pydantic AI exposes AG-UI integration; verify actual versions, streaming and supported activity events, plus which messages are persisted/reconstructed. A2UI describes declarative, catalog-based component surfaces. Applying that model allows the director to show evidence, comparison cards, free-form questions and proposed actions while the React client owns component implementations. Native transport events and component protocol need integration, not two competing sources of truth. Server verifies every action against durable state and permissions; never accept client tool claims or fabricated history. Agent may generate only constrained data, not scripts, iframe content or arbitrary endpoints.

Sources:
- https://pydantic.dev/docs/ai/integrations/ui/ag-ui/
- https://pydantic.dev/docs/ai/integrations/ui/overview/
- https://a2ui.org/guides/defining-a-catalog/
- https://github.com/a2ui-project/a2ui/blob/main/specification/v1_0/docs/a2ui_protocol.md

Spike B: a native review player with stable candidate navigation, latest completed selection, scrub/timestamp-aware voice comments. Feed a synthetic AG-UI stream where the director composes a question, a comparison and an evidence inspector using typed data; evaluate an A2UI adapter vs a small internal catalog. Disconnect/reload in the middle of a run; recover canonical state and pending questions without duplication. Test invalid/unrecognized surfaces, stale revision actions and unauthorized client requests. Test long mic recording (20+ minutes as a benchmark fixture, not restriction), chunk retry and resume, speech mixed with technical identifiers, and feedback crossing revision/seek boundaries. Capture recordings locally/stream in segments and preserve full source with ordered offsets. UI need not speak back.

## 3. Three.js and deterministic media

Use the [visual language](../visual-language.md) as inspiration; existing TechRadar animation is for interactive presentation, not necessarily frame-seekable. In particular, wall clock, requestAnimationFrame and uncontrolled random choices need adaptation. Use scene graph and camera with absolute time and seeded randomness; anchor geometry to projected grid in world space. Keep captions and text in safe composition zones; render at final portrait size. Compare a small direct Three.js/Playwright exporter (preferred initial spike) with Remotion's frame-driven approach if it reduces assembly work; review actual licensing and prerequisites before adopting. Browser execution is not a security boundary for untrusted generated code by itself.

Sources:
- https://threejs.org/docs/
- https://playwright.dev/docs/docker
- https://www.remotion.dev/docs/three
- https://www.remotion.dev/license
- https://ffmpeg.org/ffmpeg.html
- https://github.com/dbirks/techradar/tree/main/2026/victoriametrics/design

Spike C: create one 15-second, 1080x1920 technical animation with isometric floor dots, aligned connectors, distinct labels, rotating or moving object only if explanatory, source caption overlay, and separate audio. Seek to frames in shuffled order and compare image hashes or visual tolerance in equivalent renderer/runtime; capture 30 fps; transcode/mux into playable video and validate dimensions/duration/frame count/audio sync. Test browser restart/re-render from artifact and inputs. Render four later topics with different composition patterns (e.g. attention weighted contributors, KV cache, quantization, and speculative decoding; examples are test fixtures not final topics). Validate the grid at several camera positions, text contrast and native-size playback on phone. Verify generated code cannot access secrets, unauthorized network, filesystem or other jobs, and can be resource-limited/cancelled. Document rendering speed, cost and quality. Prefer direct rendering first, not gratuitous library choice.

## 4. Voice and captions

Qwen3-ASR documents a separate forced aligner providing timing for audio plus supplied text; alignment is not proof those words were actually spoken. Keep canonical written display text, corresponding spoken form and pronunciation mapping, independent acoustic transcript and alignment artifacts. Compare ASR/audio to approved script and flag omissions, mispronunciations and hallucinated words. Use explicit timing units in all contracts; show calm phrase-sized chunks, not frenetic per-word animation. Owner narration can legitimately diverge: propose an updated script for review, then align and re-render. TTS selection and self-hosted ASR/server URLs are unknown; avoid prescribing a hardcoded provider.

Sources:
- https://github.com/QwenLM/Qwen3-ASR/blob/main/README.md
- https://github.com/m-bain/whisperX
- https://ffmpeg.org/ffmpeg-filters.html

Spike D: known spoken fixtures for acronyms, version numbers, punctuation, model names, Qwen/KV/GQA, tensor shapes, code identifiers and numbers. Compare Qwen forced alignment against another option such as WhisperX on the same recordings, with manually annotated subset; measure missed words and boundary errors. Intentionally create extra, omitted, substituted and badly pronounced words and see whether independent comparison finds them. Phrase-segment canonical text, validate ranges, render high-contrast subtitle overlays, listen/watch actual export, verify SRT/VTT if export supported. Test owner-recorded narration over a preview with retiming and take recovery. Compare available synthetic voices with owner, including pace, pronunciation, prosody, language, and consistency. Provider selection is a follow-up decision.

## 5. Editorial quality and mental objects

Separate correctness, helpfulness, visual clarity, source attribution, and actual audio/render review. Independent reasoning agents can test counterexamples and compare drafts; a judge should cite evidence and identify concrete fixes rather than issue arbitrary numerical gates. Use factual claim ledger/evidence, explicit inference vs fact, and reviewer disagreement. Store scoped owner feedback and offer proposed reusable guidance changes; do not infer permanent preference from every comment.

Sources:
- https://pydantic.dev/docs/ai/harness/trajectory-judge/
- https://pydantic.dev/docs/ai/evals/evaluators/llm-judge/
- https://pydantic.dev/docs/ai/harness/memory/

Spike E: four complete videos from one chosen brief demonstrating genuinely different mental objects or visual explanations, each with evidence, script, animation, narration, timing and captions. Compare naive script-first version vs mental-object-first versions using rubric in [teaching philosophy](../teaching-philosophy.md). Inject false but plausible visual relationship, subtle wrong technical detail, and overcomplicated example as adversarial cases; require reviews to pinpoint and repair. Get owner preference on creative differences; do not score creative quality solely in code.

## 6. YouTube publishing

The API is a normal video upload flow; Shorts eligibility/classification depends on YouTube's current rules, media and duration, not a separate guaranteed Shorts upload switch. Test in a deliberately approved private/unlisted flow, not on a live public channel by default. Quotas, OAuth scopes, project audit/upload restrictions and caption API behavior require rechecking. Preserve all existing metadata when updating fields in a resource part; preview bulk descriptions, protect against unrelated field loss and show per-video reconciled results. Store upload-session correlation and remote IDs; ambiguous timeout requires reconciliation, not blind reupload. Separate burn-in captions and optional upload caption tracks.

Sources:
- https://developers.google.com/youtube/v3/docs/videos/insert
- https://developers.google.com/youtube/v3/docs/videos/update
- https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol
- https://developers.google.com/youtube/v3/docs/playlistItems/insert
- https://developers.google.com/youtube/v3/docs/captions/insert
- https://support.google.com/youtube/answer/15424877

Spike F: fake API first, then explicitly authorized private upload: exact revision approval, interrupted resumable upload, final-response ambiguity, remote status/processing, metadata round-trip, optional aligned caption track, playlist membership, visibility and link. Demonstrate approval invalidation on changed media or publish manifest and that bulk edits preview diff, are reversible where feasible, and preserve unrelated metadata. No autonomous public upload.

## 7. Remaining owner inputs (work can proceed with fixtures)

- Confirm self-hosted endpoint protocol(s), model IDs and access pattern for LLM/ASR/TTS; no secrets in repo. Whether to expose a provider/model setting or only admin config is a design round decision.
- Listen to voice audition candidates and decide default narrator. Consider whether subtle music adds or subtracts from clarity.
- Choose a first real topic/voice dump, and optionally the desired TechRadar visual reference after inspecting the design brief. Claude Design rounds refine final style and layout.
- Choose publication visibility default and channel when ready; supply credentials only via runtime secrets. No need for Kubernetes work here.
