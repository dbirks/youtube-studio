# ADR 0007: Agent-led editorial judgment with programmatic integrity

- Status: Accepted
- Date: 2026-12-16

## Context
Editorial quality cannot be fairly captured by one hardcoded score; objective defects and publish boundaries are different.

## Decision
Use independent, evidence-grounded reviews for explanatory clarity, fidelity, animation and caption quality. Check technical contracts, invariants and artifact identities programmatically. Director decides whether further work is needed; expose unresolved concerns and manual override for subjective judgments. Only owner approval of an exact revision authorizes publishing.

## Alternatives and consequences
Rigid scalar quality thresholds reward proxies. Pure agent approval does not guarantee media completeness or publication safety.

## Validation
Introduce subtly incorrect explanation, missing asset and stale approval; reviewers should explain the conceptual defect, deterministic validation blocks missing asset and stale approval, owner can inspect evidence.

See [architecture](../architecture.md), [product requirements](../product-spec.md), and [research ledger](../research/README.md) for related contracts and experiments.
