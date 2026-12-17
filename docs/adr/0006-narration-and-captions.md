# ADR 0006: Finished narration and verified captions

- Status: Accepted
- Date: 2026-12-16

## Context
Finished candidates should be playable, calm, accurately narrated and never show lazy misspellings.

## Decision
Default to editable synthetic voice with configurable self-hosted providers; permit owner-recorded narration. Maintain a reviewed canonical spoken script, independently compare actual audio transcript, force-align approved words, and form calm phrase captions. On discrepancy repair script/audio and rerun checks. Do not silently trust ASR or TTS. Exact model/aligner/provider selection is open.

## Alternatives and consequences
Live ASR-only captions are unreliable; alignment alone can align incorrect pronunciation. Mixed verification and human approval cost compute but support quality.

## Validation
Technical fixture covers model names, acronyms, numbers and punctuation, verifies actual speech, exact display text, valid time ranges, caption render, and re-alignment after owner narration.

Refined by: [0016](0016-narration-in-owners-voice.md) records owner-voice takes per line; [0017](0017-model-split.md) records the TTS/ASR/aligner model selection that was open here.

See [architecture](../architecture.md), [product requirements](../product-spec.md), and [research ledger](../research/README.md) for related contracts and experiments.
