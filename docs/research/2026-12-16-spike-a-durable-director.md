# 2026-12-16 Spike A — Pydantic AI Harness + DBOS durable director

Status: runnable local spike, tested against Postgres 18 and deterministic fake models only.
No live model endpoint, telemetry, Kubernetes, or browser audio/UI was exercised.

## Pinned stack and setup

- Pydantic AI `pydantic-ai==2.82.0` (`pydantic==2.14.4`, `pydantic-core==2.50.5`)
- Pydantic AI Harness `pydantic-ai-harness[dynamic-workflow]==0.82.0`
  - extra pulled `pydantic-monty==1.7.0`, `pydantic-monty-client==1.7.0`, `pydantic-monty-runtime==1.7.0`, `jsonschema==4.26.0`
- DBOS `dbos==3.8.0` (`sqlalchemy==2.1.10`, `psycopg[binary]==3.2.12`)
- Test/dev: `pytest==9.2.0`, `httpx==0.28.1`
- Runtime: uv `0.13.10`, CPython `3.13.16`, PostgreSQL `18.7`; dependencies locked in `spikes/durable-director/uv.lock`.
- Database: `studio_spike` via `SPIKE_DB_URL`; app tables in `public` (`dd_*`) and DBOS system tables in schema
  `dbos_spike_a` (no app data stored in DBOS tables). No installed `psql` client; used psycopg.
- Deterministic fake models: `FunctionModel` for director/children; no network or live model calls.

Code: `spikes/durable-director/durable_director/` (`contracts.py`, `fake_model.py`, `db.py`,
`task_runtime.py`, `harness_path.py`, `plain_path.py`, `worker.py`, `version_worker.py`, `version_v1.py`, `version_v2.py`)
and `tests/` (24 tests). Worker processes are real subprocesses launched with `python -m durable_director.worker`;
the parent test process opens fresh psycopg connections and uses `DBOSClient` for messages/cancel/enqueue.
Each test uses unique run, executor, and queue names; the pytest session drops/recreates our `dd_*` tables and
drops our `dbos_spike_a` schema so in-flight rows from an earlier suite cannot pollute queue budgets.

## Commands

```bash
cd spikes/durable-director
uv lock --check
uv sync                       # only needed on a fresh checkout
uv run pytest -q              # run twice consecutively
```

Verification results (two consecutive runs, final code):
- Run 1: `24 passed in 144.21s (0:02:24)`
- Run 2: `24 passed in 166.50s (0:02:46)`

Host load varied between/within runs (other work on the machine); wall-time numbers below are representative
observations from a low-load clean run, with ranges noted. Overlap counts/verdicts were invariant.

## What the spike implements

One director agent (fake `FunctionModel`) invents three `ChildTaskSpec`s at runtime: research, visual, counterexample.
Each spec has `task_id`, `kind`, `goal`, `capabilities`, `deadline_ms`, `expected_artifact`. Server-side
`CAPABILITY_REGISTRY` + `authorize_grants(parent, requested)` checks unknown capabilities first, then excess over the
parent grant; `GrantRefused` is raised and recorded before child work starts. Each child task row carries provenance
(`run_id`, `task_id`, parent task id/depth, method, workflow id, timestamps) and children write artifacts/events/app rows
in `dd_artifacts`, `dd_events`, `dd_questions`, `dd_effect_intents`, `dd_effects_safe|naive`.

Event ledger: append-only `dd_events` with primary key `(run_id, seq)` and unique `(run_id, event_key)`; a Postgres
trigger rejects UPDATE/DELETE; appends lock `dd_runs FOR UPDATE`, allocate `next_event_seq+1`, and insert in one
transaction, so readers never observe gaps from concurrent committed writers. Duplicate idempotency key returns the
original seq.

## Observed results by question

Numbers from a clean suite run (model delays: 0.65 s overlap, 0.8 s queue-limit, 0.7 s cancel; fake models only).

| # | Question | Method | Observed (measured) | Verdict |
|---|---|---|---|---|
| 1 | 3 children overlap? | Harness `SubAgents` + `SetToolMetadata(dbos child_workflow)` | start→end offsets: research 0.000→1.771 s, visual 0.115→1.918 s, counterexample 0.257→1.826 s; union 1.918 s; max simultaneous 3; all 3 pairs overlap | Yes, concurrent |
| 1 | 3 children overlap? | Harness `DynamicWorkflow` + `DBOSDurability` on parent & children | research 0.000→1.676 s, visual 0.220→1.621 s, counterexample 0.119→1.758 s; union 1.758 s; max simultaneous 3; all 3 pairs overlap | Yes; 3 hidden `__concurrent_unit` workflows |
| 1 | 3 children overlap? | Plain DBOS child workflows on queue (global concurrency 3) | research 0.000→1.214 s, visual 0.142→1.402 s, counterexample 0.214→1.453 s; union 1.453 s; max simultaneous 3; all 3 pairs overlap | Yes |
| 2 | SIGKILL mid model call, restart | Plain child workflow | Worker PID killed with SIGKILL; restart same executor completes. Model attempts: child-research 2 (first unfinished, rerun done), child-visual 1, child-counterexample 1; director model 1; `artifact.write.*` 1 each; `director.workflow.start` 2; `child.workflow.start` 4; artifacts 3, events 10 (seq 1..10, unique keys) | Completes; only killed model step reran |
| 2 | SIGKILL mid model call, restart | Harness `SubAgents` | Same: research model 2; visual/counter model 1; child-final models 1 each; `policy.check.research` 2; `director.workflow.start` 2; artifacts 3, events 10 | Completes; recorded steps reused |
| 2 | SIGKILL mid model call, restart | Harness `DynamicWorkflow` | research model 2; visual/counter model 1; final child models 1; artifacts 3; events 10; `director.workflow.start` 2 | Completes; concurrent-unit recovery works |
| 2 | SIGKILL after side effect before result recorded | Plain child workflow (`@DBOS.step` artifact+event) | Killed after artifact/effect/event inserted, before step result recorded; restart reruns `artifact.write.research` (attempts 2); model attempt 1 reused; artifacts 3, artifact event research 1, `dd_effects_safe` research 1, intent row pending at crash → done after restart; events seq 1..10 | Completes with no duplicate artifact/event; intent reconciles |
| 2 | Same crash | Harness `SubAgents` (`@DBOS.step` tool body) | `artifact.write.research` 2; `policy.check.*` 2 (workflow code reruns); model attempts 1 each; artifacts 3, events 10, intent done | Completes; recorded model steps reused; function-tool side effects need explicit `@DBOS.step` |
| 2 | SIGKILL while all 3 children run | Plain queue | All 3 first model attempts unfinished at kill; restart reruns all 3 first model attempts (each 2) and recorded artifact steps 1 each; artifacts 3, events 10 | Completes; no duplicates |
| 2 | SIGKILL while all 3 children run | Harness `SubAgents` | Each child model attempt 2; child-final models 1; policy checks 2 each; artifact steps 1; artifacts 3, events 10 | Completes |
| 2/4 | SIGKILL while waiting for owner answer | Harness `AskUser` token wait | Persisted `dd_questions` row (assumption included, status pending); restart kept same token; answer via `DBOSClient`/`resolve_external_event` after restart completed run; question model attempts 2 (ask+continue), question row 1 answered; `question.workflow.start` 2; `question.completed` event 1 | Durable wait works; answer after restart continues |
| 2/4 | SIGKILL while waiting for owner answer | Plain child `DBOS.recv_async` on topic | Question row/topic/workflow id persisted with assumption; restart kept same topic; parent/child recovered; answer via `DBOSClient.send_async(idempotency_key=topic)` after restart resumed child; all tasks completed; counterexample model attempt 1 reused; artifact 3, question events `question.asked`/`question.answered` once each | Works; no re-ask or duplicate event |
| 3 | Safe ambiguous retry | Idempotency key + operation intent (plain & harness) | `artifact_id`/`event_key` deterministic (`run:task:artifact`); intent pending before restart, done after; research artifact rows 1, artifact event 1, `dd_effects_safe` 1; step attempts 2 | Safe |
| 3 | Duplicate without idempotency | `SPIKE_IDEMPOTENCY=off` (plain) | research artifact rows 2, artifact events 2, `dd_effects_naive` research rows 2; total artifacts 4, events 11, some in-flight siblings also retried | Duplicate as expected |
| 4 | Persisted non-blocking question + late answer | Harness + plain | Both rows exist with status `pending`, assumption text, and token/topic; the workflow waits durably, the app/test process is not blocked; answer after restart continues and finishes; answer value included in plain child result (`owner_answer`) | Works for both dispatch paths |
| 5 | Cancel one child while siblings finish | Plain queue | Canceled counterexample child workflow with `DBOSClient.cancel_workflow_async` while it slept in a preemptible step; research/visual completed; counterexample task status `cancelled`; parent catches awaited cancellation and run completed; artifacts 2, events 9; sibling overlap pairs=1 | Child cancel works; parent stays live |
| 5 | Cancel one child while siblings finish | Harness `SubAgents` child workflow | Slow counterexample child workflow was CANCELLED; siblings completed; parent run status `failed` with `DBOSAwaitedWorkflowCancelledError("Awaited workflow ...counterexample-delegate was cancelled")`; slow task row stays `running`; events 8 | Cancellation propagates as parent error; provenance needs reconciliation |
| 5 | Queue concurrency limit | Plain, queue global concurrency 2, 3 children | research 0.000→1.249 s, visual 0.075→1.313 s, counterexample 1.413→2.449 s; observed max simultaneous 2; third started after first ended; all completed | Limit respected |
| 5 | Depth limit | Plain server `authorize_depth` (parent max depth 2) | Child at depth 1 requested depth 3; refused `"depth 3 exceeds max_depth 2"`; no depth>1 task rows; all depth-1 tasks completed; marker recorded | Enforced server-side |
| 5 | Grant refusal | Registry unit + plain end-to-end + harness child policy | unknown: `"capability 'research.teleport' is not in the server registry"`; excess: `"capability 'publish.youtube' is not granted to the parent (parent has [...])"`; plain status `refused` with 0 tasks; harness status `refused`, excess child had no task row (2 valid children still ran) | Unknown/excess refused before spawn |
| 6 | Event reader reconnect cursor | Plain 3 concurrent children, 12-event burst each | 46 generated events read across 39 fresh-connection batches (max batch 2, 121 connections) with cursor; final 1..46, no gaps, no duplicate keys; UPDATE/DELETE blocked by trigger; duplicate keyed append returned same seq, added one row | Pass |
| 7 | Workflow code changes (DBOS app version) | v1/workflow source vs v2 source, same executor id | computed versions `357a7bce...` vs `8d9602da...`; after v2 worker launched, old PENDING (`pending_slow`) stayed PENDING/v1 and old ENQUEUED (`fast`) stayed ENQUEUED/v1 for 2 s; old v1 worker restart recovered PENDING and drained ENQUEUED both SUCCESS | New version does not steal old in-flight work; drain old workers |
| 7 | Pinned app version + incompatible step reorder | v1→v2 with same pinned version, same executor | Replay failed: `DBOS Error 11: During execution of workflow ...pinned step 1, function version.step_a was recorded when version.step_b was expected. Check that your workflow is deterministic.` Workflow status ERROR | Never pin/unchanged version across incompatible workflow code |

## Documentation claims vs observed (kept separate)

**Documentation claims (installed package READMEs/API source, not independently proven here)**:
- Harness SubAgents: under DBOS, without `include_self`/`dynamic_agents`/`task_control` the delegate tool runs
  inline in the parent workflow unless `SetToolMetadata(tools=['delegate_task'], dbos={'child_workflow': {}})` is used;
  task control durable tasks cannot ask/resume/take messages and some task-control options raise `UserError` outside
  Temporal; `ctx.in_flight` unavailable on DBOS. (`SubAgents` docs, pydantic-ai-harness 0.82.0.)
- Harness DynamicWorkflow: inside DBOS, subagents carrying `DBOSDurability` run in their own workflows so concurrent
  calls recover separately; durable trait `runs_concurrent_work=True`; docs note serialized vs concurrent behavior
  differs by engine. (DynamicWorkflow README / `_capability.py`.)
- Harness `AskUser`: token answerer runs in a recorded step and the run waits via `DBOSExternalEventWaiter`; answer
  arrives through `resolve_external_event`/DBOS message; it is durable on DBOS.
- DBOS: startup recovery looks for PENDING rows matching current executor id + current application version; queued
  dequeue only claims rows whose `application_version` equals the worker's version (or null/latest); `auto_upgrade`
  is enterprise-gated; errors are serialized in `workflow_output` (pickle base64) and surfaced by deserializing.
  (`_dbos.py`, `_sys_db.py`, `_recovery.py`.)
- Harness subagent docs explicitly warn non-`@DBOS.step` function tools run again on recovery; model/MCP/tool steps
  already recorded are reused.

**Observed vs docs nuance**:
- Confirmed: `DBOSDurability` model requests/AskUser waits recover from recorded steps; dynamic workflow spawned 3
  `director_dynamic__concurrent_unit` child workflows with concurrent execution; plain queue dequeue respected
  global concurrency; new app version left old PENDING/ENQUEUED rows untouched while same-version old worker drained
  them; `DBOSUnexpectedStepError` occurred exactly on pinned-version replay with reordered steps.
- Not tested from docs: Harness `TaskControl` durable errors/limitations, `DynamicAgents`, `auto_upgrade` enterprise
  behavior, `DBOS.patch` migration path, sharded/enterprise DBOS, real model provider retry-after behavior.
- We did **not** observe Harness durable delegation failing once wired correctly: `SubAgents` with explicit child
  workflow metadata and `DynamicWorkflow` both survived SIGKILL at model call, artifact side effect, children running,
  and owner-question wait (harness question via `AskUser`; dynamic crash only mid-model). The exact error seen from an
  early setup mistake is recorded below.

## Surprises and operational notes

- **Workflow registration order**: importing workflow modules after `DBOS.launch()` produced
  `DBOS Error 4: Could not execute workflow ...child...: plain_child_workflow is not a registered workflow function`
  on restart recovery, and the app-version hash omitted them. All workflow modules/agents must be imported/constructed
  before `DBOS.launch()` (agents are built at import time; fake model delay placed in DBOS steps). This is an app
  wiring requirement, not a Harness feature failure.
- **Function-tool side effects are not automatically DBOS steps under DBOSDurability**: adding `write_artifact` as a
  plain `tools=[...]` function under `SubAgents` executed it inline and retried on recovery; wrapping the effect in an
  explicit `@DBOS.step(name="harness.child.artifact")` gave checkpoint/replay behavior. Plain path decorates
  model/artifact/question steps explicitly. Side effects must be step-wrapped and idempotent.
- **Harness cancellation is not self-contained**: cancelling the child workflow caused sibling child workflows to keep
  running and finish, but the parent run failed with `DBOSAwaitedWorkflowCancelledError`; the child agent's
  `after_run` did not run, so the app task row stayed `running` with no cancellation outcome. Plain path caught the
  awaited-cancel error in the director workflow, recorded `cancelled`, and continued. Harness path needs an explicit
  cancel listener/reconciliation if used.
- **Hidden concurrent-unit workflows**: `DynamicWorkflow` under DBOS creates `...__concurrent_unit` workflows; their
  IDs are derived hashes from the run's workflow id/keys (stable but not human-readable), whereas plain dispatch uses
  stable explicit `run.child.task` IDs. Recovery of dynamic units worked in our mid-model kill test.
- **DBOS error serialization**: `workflow_status.error` was NULL for an ERROR workflow; the actual exception is
  pickle/base64 in `workflow_output.error` and must be deserialized with `DBOSDefaultSerializer` (or via DBOS status API).
- **Legacy test artifact hazard**: a stale PENDING child workflow from an earlier killed/failed test consumed a slot in
  the shared queue concurrency budget (global_concurrency counts PENDING queue rows). Unique queue names per run and
  session schema reset fixed this; a real deploy must isolate queues/permissions or account for stuck PENDING jobs.
- **Session timing inflation**: with many accumulated DBOS/system rows or busy host, task wall time inflated from
  ~1.5 s to ~3–6 s while overlap/max-concurrency counts stayed exact. Metrics in the table above are from a clean
  low-load run; do not compare durations across different host loads without noting it.
- Harness `AskUser` answerer step returned `None` and the wait was resolved by `resolve_external_event` through a
  DBOS client; question row remained one row with same token after kill/restart (the recorded answerer step did not
  ask again). Plain wait used `DBOS.recv_async` directly with a unique topic and `DBOSClient.send_async` idempotency key.

## Limitations / unverified assumptions

- Deterministic `FunctionModel` only; no live provider latency, streaming, tool-call noise, authentication or token
  counting. The overlap is real worker/DBOS wall observation for a configured 0.65 s sleep, not model inference timing.
- Side effects are app-table rows/events (local Postgres), not real external network calls; the idempotency/intent
  pattern is demonstrated against the DB, not an external API reconciliation.
- Single worker executor per test except version tests (one v1/v2 worker process at a time) and SIGKILL restart. No
  multi-pod rolling deploy/Conductor/hash-ring test; no K8s/Tailnet.
- Depth limit test covers the plain/server `authorize_depth` contract; Harness `SubAgents.max_depth` built-in nested
  delegation was not separately exercised (docs describe the default 3-level cap). Cancellation was tested on plain
  children and Harness SubAgents, not DynamicWorkflow's internal concurrent units or TaskControl.
- AskUser durable token wait is tested; `TaskControl` background/cancel/ask limits on DBOS and `DynamicAgents` are
  untested docs claims. DynamicWorkflow durable recovery was tested only at mid-model kill, not every crash point.
- Event ledger is local Postgres with a trigger; HTTP/SSE/AG-UI reconnect and cursor replay are not tested (this spike
  tests the DB cursor read model and reconnect logic). Question owner UI is simulated by DB row update + DBOS message.
- App-version tests use synthetic v1/v2 workflow modules and explicit/pinned versions; automatic production app-version
  hashing from source plus enterprise auto-upgrade and mixed-version executors were not exercised.

## Recommendation: which dispatch method the app should use

**Use plain DBOS child workflows on queues with stable explicit workflow IDs as the primary durable dispatch method.**
Reasons observed: same concurrency (3 simultaneous), clean durable recovery at every kill point, explicit queue
concurrency and cancellation semantics (catch awaited cancellation, mark task cancelled, keep director alive), stable
human-readable workflow ids, simpler provenance/status reconciliation, and a smaller layered API surface. Keep the same
director contract and server-side grant/depth checks before enqueueing.

Use Pydantic AI / Harness selectively where it adds value without being the sole durable orchestration mechanism:
- Pydantic AI director Agent for typed planning (`DirectorPlan` structured output) inside a durable model step.
- Harness `AskUser` durable token wait (it worked and persisted/continued well) if a single director run should block on
  an owner answer; alternatively persist the question and wait with plain `DBOS.recv_async` + `DBOSClient` (also worked).
- Harness SubAgents/DynamicWorkflow are viable optional delegation paths on DBOS when wired with explicit child
  workflow metadata / durability capabilities, but require extra care for function-tool steps, cancellation propagation,
  hidden unit workflow IDs, and task status reconciliation. Do not rely on Harness task control until its durable
  messaging/ask limitations are tested for the app's specific needs.

Suggested ADR follow-ups (not edited here):
- Amend or supersede ADR 0008's validation/decision notes with this evidence: accepted recommendation to dispatch through
  plain DBOS child workflows on queues with stable stable IDs; if Harness durable delegation is used, require imported
  agents/workflows before launch, `SetToolMetadata(dbos child_workflow)` (or explicit `@DBOS.step` tools), cancellation
  reconciliation, and idempotent operation intents/content-addressed artifacts.
- Add/update backlog entries: Harness TaskControl/DynamicAgents durable behavior, enterprise auto-upgrade/mixed-version
  drain policy, real-provider timing/tool-call behavior, and production queue stuck-PENDING cleanup. ADR 0002's
  "recover from a worker failure" is supported by our SIGKILL tests for the plain dispatch path; Harness features carry
  documented/experimental caveats.
