# Architecture decision records

Records agreed product and architectural decisions. Accepted means the owner agreed to the direction, not that any implementation has been validated. Proposed means open to review. Research results may trigger a new ADR. Do not renumber or silently rewrite history; mark supersession in both records.

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](0001-personal-learning-studio.md) | Personal learning studio, Shorts first | Accepted |
| [0002](0002-adaptive-creative-director.md) | Director delegates dynamically | Accepted |
| [0003](0003-voice-first-review.md) | Voice-first capture and collaborative revision | Accepted |
| [0004](0004-threejs-visual-language.md) | Three.js scene toolkit rather than video templates | Accepted |
| [0005](0005-agent-driven-ui.md) | Adaptive UI over AG-UI | Accepted |
| [0006](0006-narration-and-captions.md) | Finished narration and verified captions | Accepted |
| [0007](0007-judgment-and-integrity.md) | Agent-led editorial judgment with programmatic integrity | Accepted |
| [0008](0008-pydantic-ai-dbos.md) | Pydantic AI Harness and DBOS | Accepted |
| [0009](0009-publishing-boundaries.md) | Single channel, playlists, explicit publishing approval | Accepted |
| [0010](0010-living-editorial-guidance.md) | Living teaching and visual guidance | Accepted |
| [0011](0011-isolation-and-delivery.md) | Isolate generated code and deliver container images | Built + tested (in-image attack verified locally; cluster untested); acceptance proposed, David not confirmed |
| [0012](0012-durable-dispatch.md) | Plain DBOS child workflows for agent tasks | Accepted |
| [0013](0013-render-isolation.md) | Separate renderer process, one bubblewrap sandbox per job | Accepted |
| [0014](0014-one-upload-per-approval.md) | One upload per approval, claimed on the database clock | Built + tested; acceptance proposed, David not confirmed |
| [0015](0015-renderer-skips-unchanged-frames.md) | Renderer skips frames whose state did not change | Built + tested; acceptance proposed, David not confirmed |
| [0016](0016-narration-in-owners-voice.md) | Narration in the owner's own voice, line by line | Built + tested (backend + frontend Narrate screen + offline tests); acceptance proposed, David not confirmed |
| [0017](0017-model-split.md) | Which model does which step, with measured speeds | Built + tested; director/vision models superseded by [0021](0021-one-model-after-deepseek-left-the-endpoint.md); David not confirmed |
| [0018](0018-claims-checked-against-their-quotes.md) | Every claim is checked against its quote before anything is built on it | Built + tested (offline claim-support tests recorded); acceptance proposed, David not confirmed |
| [0019](0019-how-scripts-and-scenes-are-written.md) | Scripts and scenes are written from the owner's words, the checked facts and one example — not from pages of rules | Built + tested (offline script/scene gates recorded); acceptance proposed, David not confirmed |
| [0020](0020-picture-remarks-rebuild-the-scene-with-the-scene-method.md) | A picture remark rebuilds the scene with the scene method; the quote names the sentence | Built + tested (offline revision/recovery tests recorded); acceptance proposed, David not confirmed |
| [0021](0021-one-model-after-deepseek-left-the-endpoint.md) | One model for every text and image step after DeepSeek left the endpoint | Built + tested (model-default tests and live Qwen4 remark recorded); acceptance proposed, David not confirmed |

Note (2026-12-18): ADR 0011 and ADR 0016 were updated from observed code and local verification
(in-image attack suite in `docker/renderer.Dockerfile` and committed `frontend/src/screens/narrate/`),
pending David's confirmation. An earlier code-vs-ADR audit table lives in
[docs/research/2026-12-17-adr-code-audit.md](../research/2026-12-17-adr-code-audit.md) (predates
2026-12-18 additions including ADRs 0018–0021, guidance learning, and review-to-remarks).

## Template

Use the next available four-digit ID and a descriptive slug. Include title, status (Proposed / Accepted / Superseded / Rejected), date, context, alternatives, decision, consequences, verification criteria and evidence. Link predecessor/successor when relevant. Update specifications and tests with accepted changes.
