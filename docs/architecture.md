# Architecture working specification

Status: accepted direction, proposed implementation details. See [ADRs](adr/README.md) and [research backlog](research/README.md).

## Boundary and stack

Single-user, private self-hosted application on Tailnet. Vite React TypeScript SPA, Python backend (FastAPI, `backend/src/studio/core/routes.py`), Pydantic AI Harness for model/tool/agent layer, DBOS durable workflows with PostgreSQL; AG-UI as frontend interaction protocol, Three.js isolated animation worker whose scene code is written against the renderer's typed kit (`k.card` makes words things in a scene, `k.shots` moves the camera, `k.during` gives every object its time; stacks label as one ordered column at their side, rows of words stay rows — `docs/contracts/renderer.md`), FFmpeg for media. Support configurable OpenAI-compatible text/vision/ASR/TTS endpoint profiles (model, base URL, secret reference, capabilities), self-hosted inference first. Use the existing stack from home-k8s as context, not a hard dependency. Owner handles Kubernetes; provide Docker image(s), health checks/env contract/persistent paths and GHCR CI. No cluster manifests in this scope. Consider ability to swap orchestration/render provider pending spikes; no irreversible premature API pinning.

```mermaid
flowchart TD
    Owner[Owner / Vite React admin] <--> API[Application API and AG-UI event bridge]
    API <--> DB[(PostgreSQL app state + durable workflow store)]
    API --> Q[DBOS durable queue / director mailbox]
    Q --> Director[Project-aware Studio Director]
    Director --> Child[Task-specific subagents and artifact tools]
    Child --> Research[Search / documentation / experiments]
    Child --> Providers[Self-hosted LLM / VLM / ASR / TTS / aligner]
    Child --> Render[Isolated Three.js render workspace]
    Render --> Assets[(Versioned media / artifact store)]
    Child --> Assets
    Child --> Review[Independent evaluation and iteration]
    Review --> DB
    API --> Publish[Approval-checked YouTube publisher]
    Publish --> YouTube[YouTube channel and playlists]
```

## Director, delegation, durability

The owner interacts with one director identity. Conversation context is scoped globally and to the current project/artifact, saved server-side; new feedback is an event with raw/reconciled notes and context. Avoid using a single unbounded conversation as database. Persist project-specific evidence/decisions in typed records; summarize/retrieve only relevant memory. Independent workflows per project/candidate/subagent; director chooses how to break down work, asks nonblocking questions, plans, explores, evaluates, retries, and proposes new topics on configurable budget/cadence. Concurrent work must not block owner chat. Serialize mutations to the same project/revision via version check or mailbox; allow independent projects/variants to run concurrently. As built: finished research queues up to four productions, one per treatment, in one transaction with stable workflow ids (`backend/src/studio/director/production_intake.py`, `MAX_TREATMENTS = 4`); renders pass a gate holding one Postgres advisory lock per slot, one slot by default (`STUDIO_RENDER_SLOTS`), so one render runs at a time unless the owner raises it (`install_render_gate`, same file).

Provide a generic delegation contract: task goal and scope; parent/project/revision; instruction brief; model and configurable effort; selected capability IDs; read-only artifact refs; expected typed artifact/result/evidence; deadline/call/tool/depth limits; progress/diagnostics; spawn/result/cancel capability. Runtime verifies grants from a registry and parent's permitted subset; no arbitrary new privileged tool names. Agent may write scene code or experiment in its scoped workspace, not arbitrary admin code. No publishing access to research/design/render agents. Do not force fixed tasks/roster or hardcoded sequence. As built (ADR 0012): each invented task runs as a plain DBOS child workflow on a queue with a stable readable id; the API never runs workflows itself — it records the dispatch intent as a row in the `job_outbox` table in the same transaction as the state change (`backend/src/studio/core/jobs.py`, `OutboxJobLauncher`), and the worker claims pending rows and starts the workflow (`backend/src/studio/director/intake.py`). The Harness's built-in delegation was tried in the spike and not used: cancelling one child failed the whole parent run (ADR 0012). Tests must prove real concurrency and recovery, not assume feature compatibility. High effort default; manage GPU/CPU queues and request limits, deadlines/backoff/cancel, explicit incomplete state, resume/fork, reuse completed work.

Store stable run/version IDs and workflow IDs; distinguish DBOS workflow code (deterministic/replayed) vs I/O steps. As built: every model/render step of a production is its own DBOS step with an idempotent checkpoint, and every research model call is its own DBOS step, so a crash or retry repeats only the unfinished step and continues from saved work (`backend/src/studio/production/creative/workflows_produce.py`, `backend/src/studio/director/explain.py`). External side effects are at-least-once in ambiguous failure windows even if durable steps are saved; use idempotency keys, content addressed artifacts, persisted operation intent, retry and reconciliation. Persist event log with monotonic sequence/event IDs, store current status snapshots and source artifacts; reconnecting client receives replay from cursor without duplicates. Do not rely on live SSE alone or a browser-request lifecycle to keep jobs running. Cancel and retry scoped jobs; do not mark interrupted/partial work as completed. Version workflow/agent profiles and instructions; pin versions, drain or route older in-flight workflows across incompatible changes. No sensitive reasoning/debug logs in UI; report actual actions, progress, findings and relevant errors. Observe durations/model/queue/render/retry stats for homelab load and debugging; no external telemetry without owner configuration.

## Persistence and artifacts (proposed logical records)

- Owner/channel connection, playlist mapping, topic/collection (separate from playlist), preferences/provider/voice profile, editorial guideline/skill version.
- CaptureSession/audio chunks, transcript variants/segments, structured notes, captured view/playhead events; feedback sessions target immutable revisions and referenced artifacts.
- LearningProject (topic, goal, audience, state), research artefacts and source snapshots/links, Claim with evidence/qualification; mental-model brief and alternatives; DirectorSession and message/events, delegation Task with parent and capability snapshot.
- ProductionBatch (exploration or revision), Candidate identity, immutable Revision with parent(s) for combining variants, scene source/marker/timing manifest, render settings/seed, asset refs, script/spoken text/caption alignment, audio tracks, MP4 and previews, Review findings/incomplete status; dependency edges/checksums.
- Approval bound to exact render hash + approved publication intent (metadata/target/schedule), PublishOperation with stable intent and resulting YouTube IDs, upload-session/processing status, caption and playlist memberships; bulk edit preview and audit records.
- Durable workflow IDs/queue and event log; application data separate from DBOS internal storage schema. Postgres metadata plus filesystem-backed media (object store optional later). No raw binary blobs in prompts or event history; reference versioned files. Content-address/cache immutable inputs where useful. Disk quota/cleanup/retention explicit; keep source media and DB backups coordinated. Private raw audio retention configurable; never put artifacts in source repository.

Use domain validations and access control, persist state atomically. Separate workflow recovery from saved creative state. Approval cannot be forged from a UI-submitted assistant message or agent output. File paths scoped, sanitization; network fetch isolated with no service credential leaks or access to private/loopback networks; prompt injection from retrieved content is untrusted evidence, not instructions; sandbox authored renderer code from all secrets. Do not expose arbitrary shell/browser/cluster privileges in app.

## AG-UI and generative surfaces

Use an authenticated API that keeps canonical history and data on server, rather than trusting the client's reported tools or assistant turns. AG-UI for events (message, tool/action/progress/status, state snapshots/deltas and supported custom events), separate persisted workspace actions and events with cursor replay. Owner can review latest completed video even while other variants render. Client is an observer of durable jobs and sends typed user actions; never sole state holder. Validate state changes, session CSRF/origin protection and authorization even on Tailnet. AskUser can persist questions; questions are not necessarily blockers, surface alternatives and deliver useful result with assumptions. UI from allowlisted component/action catalog, declarative JSON A2UI-like or A2UI itself after spike; no raw code execution in admin. Render Markdown, video, image, citations, diagrams, charts, inputs, comparisons, progress, etc from registered React components. Persist schema/version, data refs and action intent; error fallback to plain text; readable responsive. Explicit approval actions are fixed trusted components, not renderer-issued arbitrary code. See [UX and design brief](ux-design-brief.md).

## Quality and publishing

Hard checks only for objective integrity, synchronization, evidence/artifact existence, format/security, and approved target. Do not reduce teaching quality or creativity to code-based gates: reviewer agents judge actual rendered output, independent source checks, mental-model usefulness and competing explanations; director iterates or surfaces limits; David decides. See [teaching philosophy](teaching-philosophy.md) and [media pipeline](media-pipeline.md). Publishing only after explicit approval, separate credentialed publisher, reversible metadata diff, retry/reconcile uploads and playlist/caption failures without duplicate posts. [Publishing requirements](publishing.md).

## Verification approach

First prove one end-to-end draft, then 4 candidates, long voice feedback with multi-context, restart/recovery, independent actual-media review, approval-checking publisher. Use mocked/test providers clearly labelled before live endpoints. Keep runtime code separate from development documentation and versioned editorial policy.

Status update (2026-12-17): the earlier statement that no framework spike, live provider or rendering benchmark had been executed is no longer true — spikes were merged (`spikes/`), live provider runs are recorded in [docs/overnight-log.md](overnight-log.md), and renderer benchmarks were measured. What each ADR's code actually does is in the [ADR-to-code audit](research/2026-12-17-adr-code-audit.md); open concerns are in [docs/research/README.md](research/README.md). This document remains a working specification; where it and the code differ, the audit table records the difference.
