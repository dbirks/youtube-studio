# ADR 0005: Adaptive UI over AG-UI

- Status: Accepted
- Date: 2026-12-16

## Context
The director should be able to surface useful questions, proposals and evidence in flexible forms.

## Decision
Use Vite/React for the native admin surfaces and AG-UI as the agent-to-interface event protocol. Allow declarative, typed agent-composed surfaces using approved components and actions. Evaluate A2UI as the component/schema transport (not yet chosen). Stable video capture, playback and publishing controls stay native; backend remains authoritative.

## Alternatives and consequences
Chat-only cannot express complex review context; arbitrary agent HTML/JS is unsafe and fragile. A2UI adds a protocol/catalog integration that needs a spike.

## Validation
Reconnecting clients see persisted run state; director can render a question, candidate comparison and evidence without arbitrary code or actions, and native controls keep working.

See [architecture](../architecture.md), [product requirements](../product-spec.md), and [research ledger](../research/README.md) for related contracts and experiments.
