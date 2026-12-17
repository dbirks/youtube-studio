# Research ledger

As of 2026-12-17. This is a working investigation backlog, not a record of successful runtime tests. Each experiment should produce a dated note, source URLs, dependency versions, commands/fixtures, measured behavior, limitations, recommendations and resulting ADR(s). Keep credentials and personal audio out of git.

## Findings and next experiments

- [2026-12-16 framework, media and integration research](2026-12-16-framework-and-spikes.md): documentation-level findings and concrete exit criteria.
- [2026-12-17 ADR-to-code audit](2026-12-17-adr-code-audit.md): what each accepted/proposed ADR's code actually does, with `file:line` evidence.

| Priority | Experiment | State |
| --- | --- | --- |
| P0 | Pydantic Harness x DBOS compatibility, dynamic scopes, crash/replay, parallelism | Done: spike merged; ADR 0012; crash/replay tests in `backend/tests/director/` |
| P0 | Frame-driven Three.js render, FFmpeg mux, sandbox | Done: spike merged; ADRs 0004/0013/0015; renderer tests + attack suite |
| P0 | ASR, TTS, pronunciation, independent transcript and forced alignment | Done: speech module merged; models decided in ADR 0017; known pronunciation gaps below |
| P0 | Review and capture interaction, Claude Design design rounds | Design handoff landed (`design/handoff/`); capture acceptance checks pass with simulated mic (`docs/overnight-log.md:98`) |
| P1 | AG-UI persistent event adapter + bounded generative surfaces/A2UI | Partial: AG-UI-shaped CUSTOM SSE events built (`backend/src/studio/core/events.py:59-69`); agent-composed surfaces and A2UI not built |
| P1 | Director evaluation, conceptual/visual review and editorial learning | Rubric prepared; live director run passed (`docs/overnight-log.md:89`); review agents in progress (uncommitted) |
| P1 | Upload/reconciliation + playlist/caption API; metadata bulk edit | Built against fake server (ADRs 0009/0014); private test channel/credentials still pending; real API never called |
| P1 | Self-hosted inference compatibility, model profiles, structured outputs | Models split and measured (ADR 0017); endpoint profiles configurable |
| P2 | Proactive discovery suggestions, optional music, future channel support | Deferred |

## Open concerns (2026-12-17)

Each item lists its source. Nothing here is fixed by this documentation pass.

1. **Real phone capture untested.** Microphone is simulated in tests; iOS records MP4, not WebM. Sources: `docs/overnight-log.md:21,47,90`.
2. **Real YouTube API never called.** Publisher tested only against a fake server. Sources: `docs/overnight-log.md:100`; `backend/tests/publish/fake_youtube.py`.
3. **Kubernetes/Tailnet deployment untested.** The renderer container needs unprivileged user namespaces on the cluster; untested there. Source: `docs/overnight-log.md:49`.
4. **Nobody has listened to the default voice** (Kokoro `af_heart`); "Engram" is spoken as "in-gram" and the recogniser often writes "n-gram". Sources: `docs/overnight-log.md:56-58,71,111`.
5. **Caption timing**: words inside a sentence are about 0.1 s off on average; captions start about 0.2 s late. Sources: `docs/overnight-log.md:58,71`.
6. **Live director weaknesses**: never explains Gemma-style PLE, config facts stay "assumed", arithmetic is called "measured", task token use recorded as 0. Source: `docs/overnight-log.md:89`.
7. **Script quality**: first two real scripts are correct but do not teach (no example, exact nine-digit numbers read aloud, unanswered opening question). Source: `docs/overnight-log.md:106`.
8. **Web search is DuckDuckGo Lite without a key** — unofficial, can stop working; a SearXNG instance or search API key would help. Sources: `docs/overnight-log.md:62`; `backend/src/studio/research/search.py:261-276`.
9. **No limit per model in the application**, only one for all parallel tasks (default 3). The slow model can become the queue for everything. Source: `backend/src/studio/director/config.py:146-152`; ADR 0017.
10. **Renderer attack suite not run in CI or inside the built image**, though ADR 0013's validation asks for both. Sources: `.github/workflows/ci.yml` renderer job (runs `pnpm test` only); `docs/adr/0013-render-isolation.md` validation section.
11. **No runtime creator for guidance proposals**: only test seeds construct `GuidanceProposal` rows, so the director-proposes-guidance loop of ADR 0010 is not wired. Source: grep of backend source; constructor at `backend/tests/core/seed.py:802`.
12. **Agent-composed AG-UI surfaces not built**; screens are static React routes; A2UI not evaluated. Sources: `frontend/src/AppRoutes.tsx`; `docs/adr/0005-agent-driven-ui.md`.
13. **Review-to-remarks gap**: nothing turned a spoken review into pinned remarks; repair brief written and in progress. Source: `docs/overnight-log.md:102`.
14. **GHCR images are private** (403 without login) — expected, but deployment must handle authentication. Source: `docs/overnight-log.md:105`.
15. **No authentication**: the server binds 127.0.0.1 by default and has no login; by design for a single owner, but anything on the machine can use it. Source: `backend/src/studio/config.py:40-41`.

## How to run spikes

Begin with a deterministic fake model and generated test fixture where possible. Then run the same contract against the real self-hosted models. Separate documentation facts from observed execution; pin versions or image digests, store non-sensitive reproducible fixtures, and note incompatibilities. Do not call actual publishing APIs without owner authorization for that action.
