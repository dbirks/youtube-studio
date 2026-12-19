# ADR 0017: Which model does which step, with measured speeds

- Status: Built and tested; the director and image/vision model choice is superseded by [0021](0021-one-model-after-deepseek-left-the-endpoint.md); David has not confirmed
- Date: 2026-12-17
- Refines: [0006](0006-narration-and-captions.md) (model/aligner selection was open), [0008](0008-pydantic-ai-dbos.md) (model choice per step)

## Context

The studio's steps differ: some need to see images, some write long text. Two self-hosted models
serve them, and both are settings the owner can change. David's instructions of 2026-12-16 about
DeepSeek and Qwen4 were about the workers that build this repository, not about the running
application, so they are not an approval of this split. Measured speeds on the
self-hosted endpoint: deepseek-v4-1-flash ≈34 tokens/s, qwen4-35b-a3b ≈176 tokens/s
(`docs/overnight-log.md:87`). DeepSeek sees images; qwen4-35b-a3b is used for text-only work.
The slow model broke the director's brief step: the longest allowed brief needed 8 minutes
against a 4-minute limit (`docs/overnight-log.md:87`).

## Decision (as implemented)

- Director planning/triage: `deepseek-v4-1-flash` (`backend/src/studio/director/config.py:20`).
- Image/vision work: `deepseek-v4-1-flash` (`backend/src/studio/director/config.py:21`;
  vision agents send PNG content, `backend/src/studio/production/creative/vision_agents.py:13,40-41`).
- Task agents (research, web search, scripting): `qwen4-35b-a3b`
  (`backend/src/studio/director/config.py:22`).
- Script and scene code: `qwen4-35b-a3b`; vision review `deepseek-v4-1-flash`
  (`backend/src/studio/production/creative/config.py:18-20` — in progress, uncommitted at
  writing). This supersedes the earlier plan to send all of produce-creative to DeepSeek
  (`docs/overnight-log.md:74`); live comparison moved script/scene to Qwen4.
- Speech: TTS `kokoro-82m` voice `af_heart`; ASR word check `qwen3-asr-1-7b`; word timing
  `nemotron-3-5-asr-0-6b` (`backend/src/studio/config.py:62-69`); 28 Kokoro + 38 Phonon voices
  selectable in settings (`backend/src/studio/core/services/voices.py:7-8`).
- Timeouts plan for the slow model: `MIN_TOKENS_PER_S = 18.0` with
  `timeout = max(timeout, 60 + max_tokens / MIN_TOKENS_PER_S)`, below the measured 34 tokens/s
  because two projects may share the server (`backend/src/studio/director/config.py:165-167,178`).

## Limits

The application has one limit for parallel tasks: `max_concurrent_tasks`, default 3, clamped 1–16
(`backend/src/studio/director/config.py:146-152`). There is no limit per model.

## Consequences

- Long briefs on the 34 tokens/s model need generous timeouts; the planner derives them from the
  allowed token length instead of a fixed cap.
- Text-heavy steps run ~5× faster on Qwen4; image work stays on DeepSeek.

## Verification

- Speeds measured 2026-12-17 on a single request (`docs/overnight-log.md:87`); recorded in the
  build log, not re-measured in this pass.
- Timeout derivation test: `backend/tests/director/test_model_timeouts.py`.
- Per-step routing exercised with scripted models in backend tests; live director runs recorded
  in `docs/overnight-log.md` (first complete run, 13 minutes, passed: `:89`).

## Evidence

`backend/src/studio/director/config.py:20-22,146-152,165-167,178`;
`backend/src/studio/production/creative/config.py:18-20`;
`backend/src/studio/config.py:62-69`; `docs/overnight-log.md:74,87`.
