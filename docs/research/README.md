# Research ledger

As of 2026-12-16. This is a working investigation backlog, not a record of successful runtime tests. Each experiment should produce a dated note, source URLs, dependency versions, commands/fixtures, measured behavior, limitations, recommendations and resulting ADR(s). Keep credentials and personal audio out of git.

## Findings and next experiments

- [2026-12-16 framework, media and integration research](2026-12-16-framework-and-spikes.md): documentation-level findings and concrete exit criteria.

| Priority | Experiment | State |
| --- | --- | --- |
| P0 | Pydantic Harness x DBOS compatibility, dynamic scopes, crash/replay, parallelism | Docs checked; runnable spike needed |
| P0 | Frame-driven Three.js render, FFmpeg mux, sandbox | Docs/design checked; runnable spike needed |
| P0 | ASR, TTS, pronunciation, independent transcript and forced alignment | Docs checked; endpoints and benchmark needed |
| P0 | Review and capture interaction, Claude Design design rounds | Brief prepared; design not yet executed |
| P1 | AG-UI persistent event adapter + bounded generative surfaces/A2UI | Docs checked; protocol prototype needed |
| P1 | Director evaluation, conceptual/visual review and editorial learning | Rubric prepared; examples needed |
| P1 | Upload/reconciliation + playlist/caption API; metadata bulk edit | Docs checked; private test channel/credentials pending |
| P1 | Self-hosted inference compatibility, model profiles, structured outputs | Provider contracts proposed; endpoints pending |
| P2 | Proactive discovery suggestions, optional music, future channel support | Deferred |

## How to run spikes

Begin with a deterministic fake model and generated test fixture where possible. Then run the same contract against the real self-hosted models. Separate documentation facts from observed execution; pin versions or image digests, store non-sensitive reproducible fixtures, and note incompatibilities. Do not call actual publishing APIs without owner authorization for that action.
