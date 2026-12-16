# ADR 0011: Isolate generated code and deliver container images

- Status: Proposed
- Date: 2026-12-16

## Context
Agent-written scenes and webpages may be untrusted; owner handles Kubernetes on home-k8s and intends GHCR publication.

## Decision
Propose separate constrained workers for rendering and source fetch, with no host mounts, publish/token credentials or arbitrary network; durable immutable artifacts; service identities and owner-only administration. Build OCI images in private GitHub repo and publish to GHCR. No Kubernetes or Tailnet management in initial scope.

## Alternatives and consequences
Running generated code in the API process is dangerous and complicates recovery. Exact container topology and sandbox technology require experiments.

## Validation
A generated scene tries to read secrets, traverse its workspace and make network requests; all are denied. CI builds pinned, reproducible images; no cluster installation attempted.

See [architecture](../architecture.md), [product requirements](../product-spec.md), and [research ledger](../research/README.md) for related contracts and experiments.
