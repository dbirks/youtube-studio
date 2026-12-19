# ADR 0021: One model for every text and image step after DeepSeek left the endpoint

- Status: Accepted by the orchestrator as a reversible choice (2026-12-18, `docs/overnight-log.md`); David has not confirmed
- Date: 2026-12-18
- Supersedes in part: [0017](0017-model-split.md) (director and image/vision steps on `deepseek-v4-1-flash`)

## Context

On 2026-12-18 the self-hosted endpoint stopped serving `deepseek-v4-1-flash`: every director call failed with
`404 model "deepseek-v4-1-flash" is not currently available`, so a spoken review remark never became a revision.
The endpoint's model list (observed live the same day) offers one general model, `qwen4-35b-a3b`, plus speech models
(`kokoro-82m`, `qwen3-asr-1-7b`, `nemotron-3-5-asr-0-6b`, `kitten-asr-medium`) and small special-purpose models.
`qwen4-35b-a3b` accepted an image and described a real scene frame correctly (shape, colour, position, the caption
text), tested live.

## Decision

The defaults for the director, image tasks and the scene vision steps (previews, sheet judge, remark judge, revision
compare) are `qwen4-35b-a3b` (`backend/src/studio/director/config.py`, `backend/src/studio/production/creative/config.py`).
They stay settings: the settings table (`director_model`, `image_model`) and `STUDIO_CREATIVE_VISION_MODEL` override
them, so DeepSeek can come back without a code change.

## Consequences

- Every step uses one model; the planning speed bound in `MIN_TOKENS_PER_S` stays conservative (Qwen4 is faster).
- The judges that compared two models' views now see with the same model that writes the scenes; the strict judge
  question (ADR 0019, `e388915`) matters more, because a model is lenient with its own kind of output.

## Verification

- `tests/director/test_policy_and_claims.py::test_models_from_settings_table` asserts the new defaults.
- Live: a spoken remark in the Docker app produces a revision with Qwen4 as director (`docs/overnight-log.md`).
