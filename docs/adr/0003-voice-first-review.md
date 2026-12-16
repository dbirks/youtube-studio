# ADR 0003: Voice-first capture and collaborative revision

- Status: Accepted
- Date: 2026-12-16

## Context
Owner prefers lengthy voice dumps and informal commentary while watching, not filling forms.

## Decision
Preserve raw audio and transcript; director triages into projects and asks questions without blocking progress when reasonable. Review defaults to latest completed video; candidate swipe/compare and timeline-aware annotations. Support synthetic narration and recording owner narration to preview. Keep immutable revisions and let feedback target a segment, alternative, mental model, or global style.

## Alternatives and consequences
Forms-only and a chatbot beside a list of jobs miss the creative review experience. Long recordings need chunking/recovery and durable context.

## Validation
A recording survives reconnect; a review spanning several videos retains per-revision time anchors and generates a new candidate without discarding the old.

See [architecture](../architecture.md), [product requirements](../product-spec.md), and [research ledger](../research/README.md) for related contracts and experiments.
