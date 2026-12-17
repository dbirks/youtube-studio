# ADR 0013: Separate renderer process, one sandbox per job

- Status: Accepted
- Date: 2026-12-16
- Implements part of [0011](0011-isolation-and-delivery.md). Decided during implementation; open to David's review.

## Context
Agents write scene code. The [sandbox spike](../research/2026-12-16-spike-sandbox.md) showed seven attacks succeed without isolation and fail inside both bubblewrap and
a hardened container. Starting a container per job would need Docker or Kubernetes credentials inside the app, which is a worse thing to hold.

## Decision
- A `renderer` role takes jobs from a spool directory (job folder in, result folder out). It needs no database, no secrets and no network.
- It runs each job in its own bubblewrap sandbox: no network, cleared environment, read-only inputs, size-limited output, limits on time, memory, processes and CPU, with
  Chromium's own sandbox on.
- In deployment the renderer runs as a separate container with no network and no secrets, sharing only the spool volume. That is the second layer.
- If the sandbox cannot start, rendering fails with a clear message. It never falls back to running scene code unprotected.

## Alternatives and consequences
One container or pod per job gives similar limits but needs orchestration credentials. Bubblewrap inside a container needs unprivileged user namespaces; this is untested on
David's cluster and must be checked there.

## Validation
The attack suite runs against the production renderer, and again inside the built image.
