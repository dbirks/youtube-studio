# ADR-to-code audit, 2026-12-17

Documentation pass: every accepted/proposed ADR checked against what the code actually does.
Evidence is `file:line` in the working tree at the time of writing. Where code differs from an
ADR, the difference is recorded here and (where it is a new decision) in a new ADR; ADR history
is never rewritten. Status wording follows `docs/adr/README.md`: Accepted means David agreed.

| ADR | What the code does | Evidence (file:line) |
| --- | --- | --- |
| 0001 Personal learning studio, Shorts first | Single-owner app, no login; server binds 127.0.0.1 by default; portrait 1080×1920 Shorts renderer; mock/sample data labelled. | `backend/src/studio/config.py:40-42`; `docs/contracts/renderer.md:48`; `docs/contracts/app.md:130` |
| 0002 Director delegates dynamically | Director plans with pydantic-ai, invents tasks at runtime; capability registry + server-checked grants and depth; granted tools registered dynamically. Live run invented 12 tasks. | `backend/src/studio/director/policy.py:62-112`; `backend/src/studio/director/tools.py:91`; `docs/overnight-log.md:89` |
| 0003 Voice-first capture and collaborative revision | Chunked capture with segments and crash recovery; review screen with feedback; remarks anchored to revision + time. Real phone audio never tested (microphone simulated in tests). | `backend/src/studio/capture/runner.py`; `frontend/src/screens/review/`; `backend/src/studio/core/models_content.py:254-256`; `docs/overnight-log.md:90,98` |
| 0004 Three.js scene toolkit | Frame-driven deterministic renders from a scene kit; authored scene code runs in the isolated renderer, not the API process. | `renderer/src/kit/kit.ts`; `renderer/src/harness/page.ts`; `renderer/src/sandbox.ts` |
| 0005 Adaptive UI over AG-UI | **Partial.** Backend formats events as AG-UI CUSTOM SSE frames with cursor replay; frontend consumes via plain EventSource. Agent-composed declarative surfaces are not built (screens are static React routes); A2UI not evaluated. | `backend/src/studio/core/events.py:59-69`; `frontend/src/api/events.ts:158-164`; `frontend/src/AppRoutes.tsx` |
| 0006 Finished narration and verified captions | Kokoro/Phonon TTS (default `kokoro-82m`/`af_heart`), ASR word check (`qwen3-asr-1-7b`), word timing (`nemotron-3-5-asr-0-6b`), alignment, captions, second-opinion re-speech, retakes; 66-voice catalog with settings default. "Exact model selection open" is now decided in code + settings. | `backend/src/studio/voice/`; `backend/src/studio/core/services/voices.py:7-8`; `backend/src/studio/config.py:62-69`; refined by ADR 0016, 0017 |
| 0007 Agent-led judgment with programmatic integrity | Claims verified against source quotes; programmatic metadata validation; approval bound to full-intent digest (stale approval raises); renderer layout/motion checks. Reviewer agents judging rendered frames are in progress, uncommitted. | `backend/src/studio/director/claims.py:39-67`; `backend/src/studio/publish/validate.py`; `backend/src/studio/publish/intent.py:112`; `backend/src/studio/publish/operation.py:782`; `backend/src/studio/production/creative/vision_agents.py` (untracked) |
| 0008 Pydantic AI Harness and DBOS | `dbos==3.8.0` + `pydantic-ai-slim[openai]==2.82.0` pinned; director uses both; refined by 0012 to plain DBOS child workflows, which is what is built. | `backend/pyproject.toml:16-17`; `backend/src/studio/director/workflows.py:9,82` |
| 0009 Publishing boundaries | Intent digest covers all publishable fields; claims prevent double upload; stale approval raises; bulk edits prepare/apply with digest recheck. Tested only against a fake YouTube server; real Google API never called. | `backend/src/studio/publish/intent.py:112`; `backend/src/studio/publish/bulk.py:142,208,218`; `backend/tests/publish/fake_youtube.py`; `docs/overnight-log.md:100` |
| 0010 Living editorial guidance | **Partial.** Guidance versions + owner accept/edit/reject/project-only built; but no runtime code creates guidance proposals — only test seeds do, so the "director proposes" half is not wired. | `backend/src/studio/core/services/guidance.py:115-185`; `backend/src/studio/core/routes_editorial.py:90-100`; only constructor found: `backend/tests/core/seed.py:802` |
| 0011 Isolation and delivery (Proposed) | Built: OCI images + GHCR CI from main, images private (403 without login); renderer isolation per 0013; source fetch isolated in-process behind an SSRF guard rather than a separate worker (amends the wording). Status change proposed in the ADR file; not applied. | `Dockerfile`; `docker/renderer.Dockerfile`; `.github/workflows/ci.yml:164-195`; `compose.yaml:104-116`; `backend/src/studio/research/ssrf.py:45-136`; `docs/overnight-log.md:49,105` |
| 0012 Plain DBOS child workflows | Director tasks run as DBOS child workflows on two registered queues with deterministic effect keys; scripted crash/concurrency tests pass; live 2×SIGKILL test exists (live-marked); live director runs recorded. | `backend/src/studio/director/workflows.py:33-59`; `backend/src/studio/director/db_work.py:26-80`; `backend/tests/director/test_crash_and_concurrency.py`; `backend/tests/director/test_live_director.py:1,177` |
| 0013 Renderer isolation | One bubblewrap sandbox per job; limits in `config.json`; renderer service has no network, secrets or database; "sandbox unavailable fails loudly" tested. Validation gap: attack suite not run inside the built image and not in CI (CI runs `pnpm test` only). | `renderer/src/sandbox.ts:38-43,291`; `renderer/config.json`; `compose.yaml:104-116`; `renderer/tests/render.test.mjs:212`; `.github/workflows/ci.yml` renderer job; attack history `docs/overnight-log.md:99` |

## Differences found and what was done

- **0011 wording vs built source-fetch isolation**: in-process SSRF-guarded fetch instead of a
  separate constrained worker. Recorded as an implementation-status note in ADR 0011; status
  change proposed ("accepted by implementation, David has not confirmed"), not applied.
- **0010 director-side proposals not wired**: recorded as an open concern
  (`docs/research/README.md`), no ADR change — the ADR's owner-side machinery is built.
- **0005 partial**: AG-UI event shaping built, agent-composed surfaces not; recorded as an open
  concern.
- **0013 validation gap** (attack suite inside built image / CI): recorded as an open concern.
- **0006 open model selection**: decided in code; recorded in new ADR 0017.
- **0009 mechanism**: recorded in new ADR 0014.
- New decisions with no prior ADR: upload claims/leases (0014), frame skipping (0015),
  owner-voice takes (0016), model split (0017).

## Method

Read every ADR in `docs/adr/`, then the implementing code and tests; greps for each claimed
mechanism. Live-run evidence cited from `docs/overnight-log.md` where it exists. Not re-run in
this pass: backend/frontend/renderer test suites, live model calls, Docker builds.
