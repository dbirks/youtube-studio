# ADR 0008: Pydantic AI Harness and DBOS

- Status: Accepted
- Date: 2026-12-16
- Refined by: [0012](0012-durable-dispatch.md)

## Context
Owner typically uses Pydantic AI and has used DBOS. Long creative runs must survive process restarts.

## Decision
Use Pydantic AI, explore Harness for director and scoped delegation, and DBOS with PostgreSQL for durable orchestration/queues. Pin/test versions and feature compatibility; use DBOS child workflows or persisted inbox/continuations when Harness durable task control does not meet requirements. No claim that every Harness feature works durably.

## Alternatives and consequences
Custom orchestration increases maintenance; Temporal adds an external service; Pydantic graph alone is not a durable job system. DBOS fits this private application if failure tests pass.

## Validation
Demonstrate real parallel execution, durable checkpoint/recovery, long user input, replay-safe side effects and reconnecting UI using pinned versions. Record measured behavior before relying on it.

See [architecture](../architecture.md), [product requirements](../product-spec.md), and [research ledger](../research/README.md) for related contracts and experiments.
