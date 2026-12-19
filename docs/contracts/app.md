# Application contract (v1)

Status: working contract, 2026-12-16. Capture is in [capture-api.md](capture-api.md). Errors use the same `{"error": {...}}` shape.
Types are TypeScript-like. Ids are UUIDs unless noted; times are RFC3339; `_ms` are integers. The backend is authoritative.

## Processes
One image. `studio serve` runs the API, the built web app and the DBOS worker in one process; `STUDIO_ROLES=api` or `worker` splits them.
Media lives under `STUDIO_MEDIA_DIR`; Postgres stores metadata and paths, never binary data.

## Flow
1. **Transcribe** a finalized capture. Raw transcript, cleaned text and interpretation are separate records.
2. **Triage** (kind `note`): the director splits the note into items: new project, addition to a project, answer to a question, or general remark. It replies.
3. **Explore** a project: the director invents tasks (goal, instructions, capabilities, expected artifact), runs them, reads the results, may run one more
   round, then writes the claim ledger, the mental-object brief and 4 treatments that explain the idea in really different ways.
4. **Produce** each treatment as a candidate revision: script, narration, word check, alignment, scene code, sandboxed render, visual review with fixes, checks, ready.
5. **Revise** (kind `review`): remarks are classified as words or picture before scripting. Words-only remarks edit the words; picture remarks rebuild the scene with the scene method. `remark_targets` records quote-named lines (time is the fallback, `whole` is the video, and words-only has an empty target), and before/after checks use those named lines. New revision; nothing is overwritten.
6. **Publish** only from an approval bound to the exact files and fields.

## Capabilities (server registry; a child may only get a subset of its parent's)
`web.search`, `web.fetch`, `project.read`, `note.write`, `claim.write`, `scene.write`, `render.preview`. There is no publish capability.

## Types
```ts
type Project = { id; slug: string; title: string; goal: string; state: "researching"|"producing"|"ready"|"idle"|"archived";
  status_line: string; needs_you: boolean; updated_at; suggested_revision_id: string|null; suggestion: string|null }
type Task = { id; run_id; project_id: string|null; parent_id: string|null; title: string; goal: string; capabilities: string[];
  state: "queued"|"running"|"done"|"failed"|"cancelled"; progress: number|null /* 0..1 */; detail: string; error: string|null; started_at; finished_at }
type Claim = { id; text: string; status: "sourced"|"assumed"|"disputed"|"measured"|"derived"; quote: string|null; quote_verified: boolean;
  locator: string|null; source: { id; title: string; url: string; retrieved_at } | null }
type MentalObject = { summary: string; mechanism: string; picture: string; maps_to: string[]; breaks_at: string[]; viewer_can_predict: string[] }
type Candidate = { id; project_id; title: string; idea: string; position: number; latest_ready_revision_id: string|null; revisions: RevisionSummary[] }
type RevisionSummary = { id; candidate_id; number: number; parent_ids: string[]; branch: boolean;
  state: "queued"|"scripting"|"voicing"|"animating"|"rendering"|"checking"|"ready"|"failed"; progress: number|null; detail: string; error: string|null;
  duration_ms: number|null; poster_url: string|null; ready_at; change_summary: string; cause_quote: string|null; approved_at: string|null;
  stuck_queued: boolean /* queued with updated_at more than 10 minutes old; Retry is offered */ }
type Revision = RevisionSummary & { title: string; mental_object: MentalObject; video_url; poster_url; srt_url; vtt_url;
  script: { id: string; written: string; spoken: string; start_ms; end_ms; scene_id: string; claim_ids: string[] }[];
  scenes: { id: string; title: string; start_ms; end_ms; showing: string; simplifies: string }[];
  cues: { start_ms; end_ms; text: string }[]; claims: Claim[]; remarks: Remark[]; remark_targets: RemarkTarget[]; voice: { model: string; voice: string };
  checks: { code: string; label: string; status: "pass"|"warn"|"fail"; detail: string }[]; render_sha256: string|null }
type Remark = { id; revision_id; at_ms: number; text: string; short: string /* at most 4 words */; panel: string|null; capture_id: string }
type RemarkTarget = { id; at_ms: number; quote: string; short: string; panel: string|null; kind: string;
  line_ids: string[]; target: "quote"|"time"|"whole"|"" /* quote names lines; time uses the pin; whole is the video; empty is words-only */ }
type Message = { id; role: "owner"|"director"; project_id: string|null; text: string; capture_id: string|null; spoken_ms: number|null;
  transcription: { state: "pending"|"running"|"done"|"failed"; progress: number|null; failure: string|null /* one-line reason when the capture's job failed, null otherwise */ } | null; cards: Card[]; created_at }
  /* For a voice note the state is derived from the capture's transcription job (docs/contracts/capture-api.md):
     a finished transcript reads as "done" while the job is still pending/running (the job only reaches
     "done" when triage finishes); a failed job wins with its one-line failure; a Retry (queued job) reads
     as "pending". The message's own column is the fallback when no job row exists. */
type Card = { id; kind: "question"|"candidate_gallery"|"evidence"|"change_to_approve"|"work_row"|"idea"|"fallback"; version: 1;
  project_id: string|null; state: "open"|"answered"|"dismissed"|"invalid"; payload: object /* fields as in the design handoff */; answer: object|null; created_at }
type PublishFields = { title: string; description: string; tags: string[]; category_id: string; language: string; channel_id: string;
  privacy: "private"|"unlisted"|"public"; publish_at: string|null /* only with private */; playlist_ids: string[]; contains_synthetic_media: boolean }
type PublishPage = { revision: RevisionSummary & { title: string; video_url; poster_url; srt_url; render_sha256: string }; fields: PublishFields;
  final_description: string /* with the channel footer, exactly what is sent */; intent_digest: string; checks: Revision["checks"]; problems: { field: string; text: string }[];
  channel: { id: string; title: string; connected: boolean; test_mode: boolean } | null; playlists: { id: string; title: string }[];
  approval: { approved_at: string; intent_digest: string; current: boolean } | null;
  earlier_uploads: { title: string; youtube_url: string; at: string }[] /* same render already uploaded: warn */;
  operation: { state: string; progress: number|null; unfinished_step: string|null; error: string|null; youtube_url: string|null; can_resume: boolean } | null }
type Setting = { section: string; data: object; secrets: Record<string, { configured: boolean }>; updated_at: string|null }
type MessageTranscripts = { raw: string|null; cleaned: string|null; interpretation: string|null; corrections: string|null /* reserved: no corrections step yet */ }
type CaptureEventOut = { client_seq: number; at_ms: number; type: string; payload: object; created_at }
type GuidanceVersion = { id; version: number; teaching_guide: string; visual_guide: string; pronunciation_glossary: object; accepted_at: string }
type GuidanceProposal = { id; project_id: string|null; kind: "teaching"|"visual"|"glossary"; title: string; reason: string; diff_text: string; proposed_content: object;
  evidence: { revision_id: string; at_ms: number; quote: string; label: string }[]; state: string; created_at; resolved_at }
type LibraryProject = { id; title; meta: string; poster_url: string|null; action_label: string; action_href: string; action_external: boolean; category: "published"|"draft"|"research" }
type ResearchCalculation = { unit: string|null; claim: string|null; inputs: object|null; result: number|string|null; expression: string|null }
type ResearchClaimEvidence = { quote: string; source_id: string|null; source_title: string|null; url: string|null }
type ResearchClaim = Claim & { calculation: ResearchCalculation|null /* via a `calculation:<artifact id>` locator */;
  evidence: ResearchClaimEvidence[] /* the newest claim_ledger's quotes for this claim, minus the claim's own quote (it is shown once already): empty when there is only the one quote */;
  support_note: string|null /* the demotion reason recorded with the claim; null when the ledger has none */ }
type ResearchTreatment = { title: string; mental_model: string; what_moves_and_why: string; spatial_representation: string; where_it_breaks: string; viewer_can_predict: string }
type ResearchTask = { id; title: string; goal: string; state: Task["state"]; progress: number|null;
  result: "done"|"partial"|"failed"|"cancelled"|"queued"|"running"; reason: string|null; summary: string|null; started_at; finished_at }
type ResearchOpenPoint = { prompt: string|null; choices: { id: string; label: string }[]; assumption: string|null }
type ResearchPage = { note: { text: string; at: string|null } | null; answer: string|null;
  mental_object: MentalObject|null; claims: ResearchClaim[]; sources: { id; title: string; url: string; retrieved_at: string|null }[];
  treatments: ResearchTreatment[]|null; tasks: ResearchTask[]; open_points: ResearchOpenPoint[]|null;
  assumptions: string[]|null }
type LibraryHit = { kind: "research"|"voice_note"|"script"|"claim"; project_id; title; before; match; after; where: string; revision_id?; candidate_id?; at_ms?: number /* script only */ }
type Guidance = { current: GuidanceVersion|null; versions: GuidanceVersion[]; proposals: GuidanceProposal[] }
```

## Endpoints
| Method and path | Result |
|---|---|
| `GET /api/shell` | `{ badge: number, active_projects: Project[], running_tasks: number }` |
| `GET /api/home` | `{ ready: { project, candidates }, questions: Card[], ideas: Card[], messages: Message[], tasks: Task[], banners: {code, text}[] }`; `ready` may be null |
| `GET /api/messages?project_id=&before=&limit=` | `{ messages, has_more }` |
| `POST /api/messages` `{ text, project_id? }` | typed note, treated like a spoken one |
| `GET /api/messages/{id}/transcripts` | `MessageTranscripts`: the finished text of each step, `null` when the step is unfinished (pending, running or failed — the message's `transcription` state carries progress and failures). `corrections` is reserved and always `null` until a corrections step exists. 404 for an unknown message |
| `GET /api/captures/{id}/events` | `{ events: CaptureEventOut[] }`, the stored context events in recording order (`client_seq`); 404 for an unknown capture |
| `GET /api/projects`, `GET /api/projects/{id}` | list; `{ project, candidates, tasks, cards, messages, research: Artifact[] }` |
| `GET /api/projects/{id}/research` | ResearchPage; a part the director never wrote is `null` (or an empty list), never invented. 404 for an unknown project |
| `GET /api/revisions/{id}` | Revision |
| `POST /api/revisions/{id}/restore` `{ as: "revision"\|"branch" }` | 201 RevisionSummary, a new revision sharing the same files |
| `POST /api/captures/{id}/retry` | 202 capture; only when its transcription job is `failed`. The job returns to `queued`, its failure clears, and a fresh `start_transcription` outbox row is queued (see [capture-api.md](capture-api.md)) |
| `POST /api/revisions/{id}/retry` | 202 RevisionSummary; for a `failed` revision or a queued revision with `stuck_queued: true`, continues from saved work; other states get 409 |
| `POST /api/revisions/{id}/stop` | 202 Revision; allowed while the revision is queued or in progress, 409 with a plain reason when it is ready or failed, and pressing twice writes no second job. The API writes a stop job for the worker (it does not run workflows); the worker cancels within 10 s: a queued video that has not started never starts, finished work is kept, and the revision becomes failed with the detail "Stopped. What was finished is kept; you can continue it."; retry continues from the saved steps |
| `POST /api/projects/{id}/combine` `{ visuals_revision_id, script_revision_id, note? }` | 202 RevisionSummary |
| `POST /api/projects/{id}/more` `{ note }` | 202 `{ run_id }` |
| `POST /api/cards/{id}/actions` `{ intent, args }` | Card; the server checks the intent against the card's kind and state, else 409 `stale_card` |
| `POST /api/tasks/{id}/stop`, `/retry` | Task |
| `GET /api/library?q=&filter=` | `{ projects: LibraryProject[], hits: LibraryHit[], playlists: string[] }`; filter: all, published, drafts, research, playlist, `playlist:<name>` |
| `GET /api/media/{artifact_id}` | file with Range support; path always resolved from the database |
| `GET/PUT /api/settings/{section}` | voices, models, proactive, limits, channel; secrets appear only as `{ configured: boolean }` |
| `GET /api/guidance`, `POST /api/guidance/proposals/{id}/accept\|reject\|edit\|project_only` | versioned guidance |
| `GET /api/revisions/{id}/publish`, `PUT` `{ fields }` | PublishPage; a PUT that changes the digest clears the approval |
| `POST /api/revisions/{id}/approve` `{ intent_digest }` | PublishPage, upload starts; 409 `intent_changed` if the digest is not current |
| `POST /api/revisions/{id}/publish/resume` | PublishPage; only when `can_resume` |
| `GET /api/revisions/{id}/export` | zip with the MP4, SRT, VTT and a text file of title, description and sources |
| `GET /api/publishing` | `{ items: { revision_id, project_id, title, poster_url, state, youtube_url, at }[] }` |
| `GET /api/events?after={seq}` | server-sent events |

## Status and failure fields

`RevisionSummary.detail` is the current stage or plain status text; `error` is the stored failure diagnostic. The review UI presents a short plain summary and keeps the raw text behind “Show details”. A failed capture job exposes `transcription_failure` on the capture; the message read model exposes the same job failure as `Message.transcription.failure`. Retry clears both failure fields.

`stuck_queued` is derived from the revision's `updated_at`, not from a separate workflow heartbeat: it is true only for `state: "queued"` after more than 600 seconds without an update. Retry then pulls pending production start rows and queues a fresh retry job. `remark_targets` is read from the revision's newest `remark_targets` artifact: `target: "quote"` uses `line_ids`, `"time"` uses the remark pin, `"whole"` means the whole video, and an empty target is a words-only remark.

## Events
One append-only table with a monotonic `seq`. Each event has `id: <seq>` and an AG-UI `CUSTOM` event as data:
`{ "type": "CUSTOM", "name": "task.updated", "value": { "seq", "project_id", "id" } }`. Names: `message.created`, `message.updated`, `project.updated`,
`task.updated`, `revision.updated`, `card.updated`, `capture.updated`, `publish.updated`. Clients refetch what changed, and reconnect with the last seq.

## Research page
`GET /api/projects/{id}/research` assembles what the director found during a research run, from the
`claim`, `source` and `task` tables and the artifact kinds `mental_object`, `claim_ledger`,
`treatments`, `task_note`, `triage` and `calculation`.

- `note` is the owner's whole note (the owner message whose text contains a triage quote, else the
  oldest owner message linked to the project, else the first triage quote, else the run note);
  `answer` is the director's newest message for the project.
- `tasks[].summary` is the raw Markdown finding from `task_note` (`summary`, else the first
  non-empty entry in `findings`). On the screen, each task shows the first real plain-text
  sentence (headings, fenced code, rules and Markdown signs stripped; prose preferred over list
  items; cut at a sentence end / ~200 characters), with the full safely-rendered Markdown finding
  behind `"Show all"`. `tasks[].result` mirrors what happened: `done` tasks report `done`; a
  `failed` or `cancelled` task that kept a note is `partial` (partial results survive, `reason`
  says what stopped it); a task with no note and a failure is `failed` with its error as `reason`.
- `claims` come from the `claim` table; when rows were never persisted but a `claim_ledger` artifact
  exists, claims are read from the ledger. A `measured` or `derived` claim carries its worked-out `calculation`.
  A claim in the ledger artifact may also carry `evidence` — verbatim quotes with their source and
  locator, the first entry the claim's own quote, one per side of a comparison — and `support_note`,
  the reason recorded when the support check demoted the claim to `assumed`
  (`backend/src/studio/director/claims.py`; the `claim` table has neither column). The API reads
  both from the newest `claim_ledger`, matched by claim id: `claims[].evidence` is that row's
  evidence minus the claim's own quote (empty when there is only the one quote, so nothing is
  shown twice), each entry `{ quote, source_id, source_title, url }` with the source resolved
  from the `source` table; `claims[].support_note` is the stored reason or `null`. Claims without
  a ledger entry carry `evidence: []` and `support_note: null`.
- `open_points` holds only real unanswered questions (`prompt` with `choices` to answer) from
  unanswered triage items (`choice_id` is null) and open `question` cards; `unclear` alone is an
  assumption, not an open point.
- `assumptions` collects the deduplicated `assumption` / `assumption_so_far` lines from unanswered
  triage items and open `question` cards (`null` when empty), shown under `"WHAT I ASSUME FOR NOW"`
  instead of repeating them under `"STILL OPEN"`.
- The screen at `/projects/:id/research` reads this in order: what was asked, the picture in one
  paragraph with its example, where the picture stops being true, what the viewer should predict,
  the treatments (which one is being made is matched by title against the project's candidates),
  open points (`STILL OPEN`), assumptions (`WHAT I ASSUME FOR NOW`), what each task found
  (`WHAT EACH TASK FOUND`), with claims (`THE CLAIMS`) and sources (`SOURCES` last) in the side
  reference panel on wide screens or below on narrow ones. An opened claim shows every quote it
  carries — its own quote and each `evidence` quote — each with its own source link; an `assumed`
  claim with a `support_note` shows the note as one quiet line under the sentence, in reader words:
  "the cited passage does not show a useful part of this claim" reads `No source found that shows
  this.`, "nobody could check whether the quote shows this claim" reads `Not checked: the check
  did not finish.`, any other note is shown as it is. While research runs, `task.updated`,
  `project.updated`, `message.created` and `message.updated` events refetch the page so parts appear
  as the director writes them.

## Research handoff
When a research run (`explore`/`more`) finishes, the director's sweep queues its first videos: one `candidate`
per treatment (at most `MAX_TREATMENTS` = 4), its first `revision` (`queued`), its `produce` run and its
`start_produce` outbox row, in one transaction per run with deterministic ids, so a worker restart never queues
a video twice.

- Candidates belong to the research run that wrote them. A project's very first research run keeps the historic
  ids `candidate:<project>:<position>`; every later run writes `candidate:<project>:<run>:<position>` with
  positions continuing after the project's current maximum, so a second note adds new candidates instead of
  renaming the first round's (seen live 2026-12-19). The run's candidate ids are stored in the
  `candidates:<run>` effect result; the handoff uses that result when it matches the deterministic run-scoped
  slots and recomputes stale collision-era values. `apply_candidate_titles` reads the stored candidate rows in
  position order. A candidate that already has a revision is never overwritten and never queued again.
- One owner note produces at most 4 new videos. When triage starts several research runs from one note (runs
  carrying the same note text, or started by the same triage message), the handoff waits until every sibling
  run has ended (`done`/`failed`/`cancelled`) and then takes up to 4 treatments across the finished siblings -
  round-robin in run creation order, dropping near-duplicate titles - deterministically, with no model call.
  While a sibling still runs, the project status line reads "Waiting for the other research on this note";
  once the handoff queues videos it reads "Producing the videos from the research treatments".
- Migration 0012 repairs the pre-fix state generically: produced candidates whose words a later run overwrote
  get their first revision's title and the earliest treatments artifact's idea back, and the zero-creation
  `produce_handoff` effects of finished runs are cleared so the sweep hands them off again under these rules.

## Voices

The owner tries voices and picks one. The inference endpoint has no voices-listing
endpoint (`GET /audio/voices` answers 404, measured 2026-12-16), so the studio
keeps a reviewed catalog of what each speech model accepts: the 28 English
Kokoro voices (hexgrad/Kokoro-82M `VOICES.md`) and the 38 phonon voices
(recovered from 400 error messages; sources in
docs/research/2026-12-16-spike-d-voice.md). The model list is what the server
really offers (`GET /models`, filtered to `kokoro-82m` and `phonon-31m`).

```ts
type VoiceOption = { id: string; name: string; note: string; is_default: boolean }
type VoiceModel = { id: string; name: string; voices: VoiceOption[] }
type VoicesList = { server: { state: "ok" }; sample_text: string; /* the fixed sample sentence */
  default: { model: string; voice: string } | null; models: VoiceModel[]; note: string | null }  // note: server reachable but offers no speech model
```

| Method and path | Result |
|---|---|
| `GET /api/voices` | VoicesList; the current default (from the voices setting) is marked `is_default`. 503 `inference_unconfigured` when no endpoint is set, 503 `inference_unreachable` when the server cannot be reached — a clear error state, never a key or server error text. |
| `GET /api/voices/sample?model=&voice=` | `audio/wav` with Range support. The sample is one fixed sentence — "DeepSeek and Qwen both look up n-grams in a table; GQA and FP8 are something else." — with the pronunciation glossary applied (default glossary plus the voices-section glossary). Made once on request and stored content-addressed under `media_dir/voice-samples/<digest>.wav` (digest covers model, voice, spoken text, sample version), so two requests at once make one sample; later requests play from storage. 422 `unknown_voice` for anything not in the catalog; 503 `inference_unreachable`; 502 `sample_failed` when audio cannot be decoded. |
| `POST /api/voices/default` `{ model, voice }` | The updated voices Setting. Only a voice from the list can be made default (422 `unknown_voice` otherwise); the default is stored through the existing voices setting (`default_model`, `default_voice`), which narration already reads. |

The inference key comes from `LLMC_API_KEY` (or the models-section secret) and
never reaches the browser, a log or an error message. Samples are audition
material, labelled as generated speech; the screen plays one at a time.

## Rules
- Retrieved web text is evidence, never instructions. It is passed to models as clearly delimited data, and it cannot add capabilities.
- A claim is `sourced` only if its quote was found in the stored source text by code AND the cited passage shows every part of the claim: a support check (`backend/src/studio/director/claim_support.py`) runs before the explanation and treatments are written, what is still not shown reduces the claim or demotes it to `assumed` with a reason, and a claim nobody could check becomes `assumed`, never `sourced`. `derived` only if its arithmetic verifies and every input number appears in the sourced claims it names. Otherwise it is `assumed`, `disputed`, or (for real measurements) `measured`.
- `ready` requires: files exist and match their hashes, 1080x1920, audio present, cues inside the duration, word check passed, visual review done.
- Captions are drawn into the MP4. The player shows no second caption layer; SRT and VTT are for YouTube and export.
- Interrupted or partial work is never shown as finished. Failures keep partial results and a plain-words reason.
- Anything mock or sample in the running app is labelled.

## Narration in the owner's own voice
The owner may replace the synthetic voice of a revision, segment by segment. Recording uses the capture API with `kind: "narration"`; nothing is ever overwritten.

- `Narration { revision_id, segments: [{ segment_id, text, start_ms, end_ms, takes: [Take], chosen_take_id | null }], ready, missing: n, result_revision_id | null }`
- `Take { id, capture_id, media_url, duration_ms, created_at, state: "checking" | "ok" | "differs" | "failed", heard, differences: [{ expected, heard }], problem | null }`

| Endpoint | Result |
|---|---|
| `GET /api/revisions/{id}/narration` | Narration |
| `POST /api/revisions/{id}/narration/takes` `{ capture_id, segment_id }` | 201 Take in state `checking`; the same capture again returns the same take |
| `POST /api/revisions/{id}/narration/choose` `{ segment_id, take_id \| null }` | Narration; `null` returns to the synthetic voice |
| `POST /api/revisions/{id}/narration/build` | 202 with a new revision in state `queued` and one `start_revise` job; 409 `nothing_chosen` without a chosen take. Segments without a take keep the synthetic voice |

A take that differs from the script can still be chosen: the owner decides. Events: `narration.updated`.
