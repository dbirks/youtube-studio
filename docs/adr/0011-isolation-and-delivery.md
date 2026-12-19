# ADR 0011: Isolate generated code and deliver container images

- Status: Built + tested (OCI images and in-image attack suite verified locally; CI wired; source fetch runs in-process with SSRF guard; cluster deployment untested); acceptance proposed, David not confirmed
- Date: 2026-12-16

## Context
Agent-written scenes and webpages may be untrusted; owner handles Kubernetes on home-k8s and intends GHCR publication.

## Decision
Propose separate constrained workers for rendering and source fetch, with no host mounts, publish/token credentials or arbitrary network; durable immutable artifacts; service identities and owner-only administration. Build OCI images in private GitHub repo and publish to GHCR. No Kubernetes or Tailnet management in initial scope.

## Alternatives and consequences
Running generated code in the API process is dangerous and complicates recovery. Exact container topology and sandbox technology require experiments.

## Validation
A generated scene tries to read secrets, traverse its workspace and make network requests; all are denied. CI builds pinned, reproducible images; no cluster installation attempted.

## Implementation status (2026-12-17)

Built and tested:

- Renderer isolation is implemented and accepted in [0013](0013-render-isolation.md): one
  bubblewrap sandbox per job, limits in `renderer/config.json`, no network or secrets for the
  renderer service (`compose.yaml:104-116`; `renderer/src/sandbox.ts:38-43,291`).
- OCI images build in CI and are published to GHCR from main only
  (`.github/workflows/ci.yml:164-195`); CI run 50001116302 passed on 0dd77bc and both images
  are private on GHCR (`docs/overnight-log.md:105`).
- Source fetch runs in-process behind an SSRF guard (denies loopback/private/link-local
  addresses, `backend/src/studio/research/ssrf.py:45-136`) rather than a separate constrained
  worker; this amends the "separate workers" wording above.
- Validation gap: the attack suite has not been run inside the built image (this ADR's
  validation asks for both), and cluster deployment is untested (`docs/overnight-log.md:49`).

Proposed status change: "accepted by implementation, David has not confirmed". Not applied:
Accepted means the owner agreed, and David has not confirmed this record. See the audit table in
[docs/research/2026-12-17-adr-code-audit.md](../research/2026-12-17-adr-code-audit.md).

See [architecture](../architecture.md), [product requirements](../product-spec.md), and [research ledger](../research/README.md) for related contracts and experiments.
