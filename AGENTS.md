# YouTube Studio — development instructions

This is a private, single-owner personal learning studio, not a generic content farm. The purpose is to impart intuition about a system by discovering a useful mental object and communicating it accurately. Start with [product spec](docs/product-spec.md), [teaching philosophy](docs/teaching-philosophy.md), [architecture](docs/architecture.md), and [ADR index](docs/adr/README.md). Read relevant research notes and the visual/media specifications before changing those areas.

## Working agreement

- Work iteratively with David. Ask concise questions when a consequential decision is unclear, but deliver useful work and state reversible assumptions rather than blocking exploration.
- Implement and verify actual behavior; do not claim that a design, sample, provider, integration or video has been tested until it has been. Keep mock data visibly labelled. Report trade-offs and unverified assumptions.
- This project can use substantial self-hosted inference; aim for high-effort research and novel teaching, not just one-shot text generation. Provide practical controls for resource contention, cancellation, retries and progress. Do not mistake more calls for quality.
- Avoid a rigid roster or workflow: the director should be able to create task-specific agents and assign goals, scopes and tools. Server policy controls capability grants, external side effects and resource limits.
- The owner handles Kubernetes and Tailnet deployment. Deliver a runnable, configurable Docker image and GHCR CI when implementing; do not modify home-k8s as part of this project without an explicit request.
- Never commit secrets, raw private captures, OAuth tokens, model credentials or personal infrastructure details. Use environment variables/secret mounts and sanitized examples. Keep generated/sensitive media and workspaces outside the source tree. Never expose credentials to user-supplied or model-authored code or retrieved web content.
- Publishing a particular video requires explicit owner approval bound to its render/metadata and target channel; draft exploration and local rendering do not require repeated approval. Never publish as an unintended consequence of an agent's research.
- Follow the user's branch/commit instructions; David authorized direct main commits for the initial specification. Do not force push, overwrite unrelated changes, or assume long-running destructive actions are authorized. Use a coherent commit and note verification.

## Living decisions

- Significant architecture, product behavior, workflow, security boundaries and dependency choices belong in numbered Markdown ADRs under docs/adr/. Read accepted ADRs first. Follow the [ADR index and template](docs/adr/README.md). When changing an implemented/accepted decision, add a new ADR that supersedes it and link both. Do not rewrite history to hide an earlier decision.
- Proposed ideas and experiments are not accepted merely because they were discussed; express status and rationale. When David decides, update the ADR and dependent specs in the same change. Add trade-offs, evidence, and a verification plan.
- Keep product requirements, teaching philosophy, visual vocabulary and provider contracts current. Keep detailed investigation and measured results under docs/research/. Note source URLs, retrieval date, versions, and whether something was observed in docs, tested locally, or tested against a live provider.
- Separate durable editorial guidance (versioned, owner-reviewed changes) from project-specific feedback and speculative memories. Preserve raw feedback and the original project artifacts. Runtime agents may propose reusable skills/components but cannot silently rewrite accepted application policies or these instructions. Do not confuse development agent instructions with runtime director prompts.

## Implementation and testing

Once a vertical slice is started, pin dependency versions/lockfiles. Use typed, versioned data contracts and migrations. Test recovery, retry/idempotency, correct context attachment, sandbox isolation, media timing, and approval before considering the pipeline reliable. Render and review actual media artifacts, not just source. Prefer a small useful end-to-end workflow before expanding features. Record unresolved concerns in the research backlog.
