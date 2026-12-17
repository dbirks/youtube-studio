# ADR 0012: Plain DBOS child workflows for agent tasks

- Status: Accepted
- Date: 2026-12-16
- Refines: [0008](0008-pydantic-ai-dbos.md). Decided during implementation under David's "pick a reversible option" instruction; open to his review.

## Context
ADR 0008 chose Pydantic AI and DBOS and asked for evidence on durable delegation. [Spike A](../research/2026-12-16-spike-a-durable-director.md) ran both
the Harness's delegation and plain DBOS child workflows against real process kills.

## Decision
- The director plans with Pydantic AI typed outputs inside durable steps. Each task it invents runs as a plain DBOS child workflow on a queue, with a
  stable readable workflow id. Grants and depth are checked by the server before anything is queued.
- Every side effect is an explicit step with a deterministic key, so a repeated step cannot create a second artifact or event.
- Owner questions are stored rows with an assumption. Work continues on the assumption; an answer starts follow-up work.
- Never pin the application version across incompatible workflow changes. Old runs finish on old code, or are restarted from saved artifacts.

## Alternatives and consequences
Harness SubAgents and DynamicWorkflow also recovered, but cancelling one child failed the whole parent run and left its task marked running. We write
slightly more orchestration code and keep the Harness available for later use.

## Validation
Spike: 24 tests, passed in three full runs. Fake models only. The app must repeat the kill tests with real models.
