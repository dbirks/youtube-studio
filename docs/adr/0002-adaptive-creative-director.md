# ADR 0002: Director delegates dynamically

- Status: Accepted
- Date: 2026-12-16

## Context
Different topics require different skills and evidence. The mental object is discovered, not assigned from a fixed catalog.

## Decision
One user-facing creative director composes a plan, defines task missions, selects tools and scoped resources from a vetted registry, delegates, checks outputs, and retries or pivots. Allow concurrent scoped work and independently proposed ideas. Provide incomplete results and questions when necessary; strive to produce something useful on each run.

## Alternatives and consequences
A fixed agent roster or fixed DAG is simpler but less creative. Delegation freedom requires runtime-enforced scopes, artifact provenance, budgets and clear traceability.

## Validation
A director can invent a novel task and useful visual, delegate two unlike tasks with different grants, reject an incomplete result, and recover from a worker failure.

See [architecture](../architecture.md), [product requirements](../product-spec.md), and [research ledger](../research/README.md) for related contracts and experiments.
