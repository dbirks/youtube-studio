/**
 * Application contract types (docs/contracts/app.md, v1, 2026-12-16).
 *
 * The backend is authoritative; these are the client's mirror of the typed
 * records. Ids are UUIDs, times are RFC3339 strings, `_ms` values are integer
 * milliseconds. Keep in sync with the contract when it changes.
 */

/* ---------- Projects ---------- */

export type ProjectState = 'researching' | 'producing' | 'ready' | 'idle' | 'archived';

export interface Project {
  id: string;
  slug: string;
  title: string;
  goal: string;
  state: ProjectState;
  status_line: string;
  needs_you: boolean;
  updated_at: string;
  suggested_revision_id: string | null;
  suggestion: string | null;
}

/* ---------- Tasks ---------- */

export type TaskState = 'queued' | 'running' | 'done' | 'failed' | 'cancelled';

export interface Task {
  id: string;
  run_id: string;
  project_id: string | null;
  parent_id: string | null;
  title: string;
  goal: string;
  capabilities: string[];
  state: TaskState;
  /** 0..1 while the backend reports progress, else null. */
  progress: number | null;
  detail: string;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

/* ---------- Claims and the mental object ---------- */

export type ClaimStatus = 'sourced' | 'assumed' | 'disputed' | 'measured' | 'derived';

export interface ClaimSource {
  id: string;
  title: string;
  url: string;
  retrieved_at: string;
}

export interface Claim {
  id: string;
  text: string;
  status: ClaimStatus;
  quote: string | null;
  quote_verified: boolean;
  locator: string | null;
  source: ClaimSource | null;
}

export interface MentalObject {
  summary: string;
  mechanism: string;
  picture: string;
  maps_to: string[];
  breaks_at: string[];
  viewer_can_predict: string[];
}

/* ---------- Candidates and revisions ---------- */

export type RevisionState =
  'queued' | 'scripting' | 'voicing' | 'animating' | 'rendering' | 'checking' | 'ready' | 'failed';

export interface RevisionSummary {
  id: string;
  candidate_id: string;
  number: number;
  parent_ids: string[];
  branch: boolean;
  state: RevisionState;
  /** 0..1 while work is running, else null. */
  progress: number | null;
  detail: string;
  error: string | null;
  duration_ms: number | null;
  ready_at: string | null;
  change_summary: string;
  cause_quote: string | null;
  approved_at: string | null;
  /** True when a queued revision has made no progress for over ten minutes
   * (its workflow was lost): Retry is offered, as for a failed one. Optional
   * in fixtures written before the field existed. */
  stuck_queued?: boolean;
  /** Poster of the finished render, or null until it exists. Thumbnails use
   * this instead of loading the whole revision (contract: RevisionSummary). */
  poster_url: string | null;
}

export interface Candidate {
  id: string;
  project_id: string;
  title: string;
  idea: string;
  position: number;
  latest_ready_revision_id: string | null;
  revisions: RevisionSummary[];
}

export interface ScriptLine {
  id: string;
  written: string;
  spoken: string;
  start_ms: number;
  end_ms: number;
  scene_id: string;
  claim_ids: string[];
}

export interface Scene {
  id: string;
  title: string;
  start_ms: number;
  end_ms: number;
  showing: string;
  simplifies: string;
}

export interface Cue {
  start_ms: number;
  end_ms: number;
  text: string;
}

/** David's remark, pinned to the revision and time it was made at. */
export interface Remark {
  id: string;
  revision_id: string;
  at_ms: number;
  text: string;
  /** At most 4 words; shown on the timeline. */
  short: string;
  panel: string | null;
  capture_id: string;
}

/** What one remark named (ADR 0020): the remark_targets artifact entry. */
export interface RemarkTarget {
  id: string;
  at_ms: number;
  quote: string;
  short: string;
  panel: string | null;
  kind: string;
  /** The spoken sentence ids the remark's quote refers to. */
  line_ids: string[];
  /** "quote" (the quote names sentences), "time" (the pin decides),
   * "whole" (the whole video) or "" (a words remark). */
  target: string;
}

export interface RevisionCheck {
  code: string;
  label: string;
  status: 'pass' | 'warn' | 'fail';
  detail: string;
}

export interface Revision extends RevisionSummary {
  title: string;
  mental_object: MentalObject;
  /** Null until the video file exists (or when it went missing); the UI
   * must then say so instead of rendering an empty black player. */
  video_url: string | null;
  poster_url: string | null;
  srt_url: string | null;
  vtt_url: string | null;
  script: ScriptLine[];
  scenes: Scene[];
  cues: Cue[];
  claims: Claim[];
  remarks: Remark[];
  /** What each remark named (the revision's remark_targets artifact): the
   * sentence ids a remark refers to, or the whole video. Optional in fixtures
   * written before the field existed. */
  remark_targets?: RemarkTarget[];
  voice: { model: string; voice: string };
  checks: RevisionCheck[];
  render_sha256: string | null;
}

/* ---------- Library (contract: GET /api/library) ---------- */

/** One project card: thumbnail, title, one meta line and a single action. */
export interface LibraryProject {
  id: string;
  title: string;
  /** One line, e.g. "4 candidates · 3 revisions" or "published Nov 21". */
  meta: string;
  poster_url: string | null;
  /** The card's one action: "Review", "On YouTube ↗" or "Research". */
  action_label: string;
  action_href: string;
  /** External links (YouTube) open in a new tab. */
  action_external: boolean;
  /** Which filter chips match this card (backend-side filtering hint). */
  category: 'published' | 'draft' | 'research';
}

export type LibraryHitKind = 'research' | 'voice_note' | 'script' | 'claim';

/**
 * One text hit. `before`/`match`/`after` split the text around the match so
 * the screen can highlight it as React nodes — never HTML from the server.
 */
export interface LibraryHit {
  kind: LibraryHitKind;
  project_id: string;
  title: string;
  before: string;
  match: string;
  after: string;
  /** Where it came from, e.g. "Research note" context or "rev 3"; may be "". */
  where: string;
  /** Script hits only: where the match sits in the video. */
  revision_id?: string | null;
  candidate_id?: string | null;
  /** Script hits only: the time to open Review at. */
  at_ms?: number | null;
}

export interface LibraryResponse {
  projects: LibraryProject[];
  hits: LibraryHit[];
  /** Distinct playlist names across the live library; one filter chip per
   * name ("Playlist: LLM inference"), none when there are no playlists. */
  playlists: string[];
}

/* ---------- Messages and director cards ---------- */

export interface TranscriptionState {
  state: 'pending' | 'running' | 'done' | 'failed';
  progress: number | null;
  /** One-line reason when the capture's transcription job failed. */
  failure: string | null;
}

export interface Message {
  id: string;
  role: 'owner' | 'director';
  project_id: string | null;
  text: string;
  capture_id: string | null;
  spoken_ms: number | null;
  transcription: TranscriptionState | null;
  cards: Card[];
  created_at: string;
}

export type CardKind =
  | 'question'
  | 'candidate_gallery'
  | 'evidence'
  | 'change_to_approve'
  | 'work_row'
  | 'idea'
  | 'fallback';

export type CardState = 'open' | 'answered' | 'dismissed' | 'invalid';

/**
 * Card payload fields are per-kind (design handoff "Director cards"); the
 * concrete shapes and runtime validators live in src/cards/schemas.ts.
 */
export interface Card {
  id: string;
  kind: CardKind;
  version: 1;
  project_id: string | null;
  state: CardState;
  payload: Record<string, unknown>;
  answer: Record<string, unknown> | null;
  created_at: string;
}

/* ---------- Endpoint responses ---------- */

/**
 * One piece of work the studio is doing right now (GET /api/shell and
 * /api/home `activity`, one computation in studio.core.services.shell).
 * The header pill, the Home panel and the sidebar all count this list.
 */
export type ActivityKind = 'task' | 'transcription' | 'phase';

export interface ActivityItem {
  kind: ActivityKind;
  id: string;
  /** Plain words, e.g. "Planning research tasks" or "Transcribing your note". */
  label: string;
  detail: string;
  state: string;
  /** RFC3339 when the backend knows when this piece of work began. */
  started_at: string | null;
  project_id: string | null;
  project_title: string | null;
  /** Set for kind "task": the task row behind the item (Stop/Retry act on it). */
  task_id: string | null;
  progress: number | null;
}

export interface ShellResponse {
  badge: number;
  active_projects: Project[];
  running_tasks: number;
  /** Optional in fixtures written before the field existed. */
  activity?: ActivityItem[];
  expectation?: string | null;
}

export interface HomeReady {
  project: Project;
  candidates: Candidate[];
}

export interface HomeBanner {
  code: string;
  text: string;
}

export interface HomeResponse {
  /** Latest project with finished candidates; null on a first run. */
  ready: HomeReady | null;
  questions: Card[];
  ideas: Card[];
  messages: Message[];
  tasks: Task[];
  banners: HomeBanner[];
  /** The same single activity list as /api/shell (optional in fixtures). */
  activity?: ActivityItem[];
  expectation?: string | null;
}

export interface MessagesResponse {
  messages: Message[];
  has_more: boolean;
}

/**
 * The contract names `research: Artifact[]` but does not define Artifact in
 * v1, so it stays opaque here until the contract grows it.
 */
export type Artifact = Record<string, unknown> & { id?: string };

export interface ProjectResponse {
  project: Project;
  candidates: Candidate[];
  tasks: Task[];
  cards: Card[];
  messages: Message[];
  research: Artifact[];
}

/* ---------- Narration (docs/contracts/app.md "Narration in the owner's voice") ---------- */

/** One recorded take of one script line; the word check runs server-side. */
export interface NarrationTake {
  id: string;
  capture_id: string;
  /** /api/captures/{capture_id}/audio — the take's audio. */
  media_url: string;
  duration_ms: number | null;
  created_at: string;
  /** checking | ok | differs | failed (contract: NarrationTake.state). */
  state: string;
  heard: string | null;
  /** Contract shape: [{"expected": str|null, "heard": str|null}, ...]. */
  differences: Array<{ expected: string | null; heard: string | null }>;
  problem: string | null;
}

export interface NarrationSegment {
  segment_id: string;
  text: string;
  start_ms: number;
  end_ms: number;
  takes: NarrationTake[];
  chosen_take_id: string | null;
}

export interface Narration {
  revision_id: string;
  segments: NarrationSegment[];
  /** True when every line has a chosen take. */
  ready: boolean;
  /** Lines with no chosen take; they keep the synthetic voice. */
  missing: number;
  /** The revision a narration build queued, once it exists. */
  result_revision_id: string | null;
}

/* ---------- Server-sent events ---------- */

export type StudioEventName =
  | 'message.created'
  | 'message.updated'
  | 'project.updated'
  | 'task.updated'
  | 'revision.updated'
  | 'card.updated'
  | 'capture.updated'
  | 'publish.updated'
  | 'narration.updated';
/** The AG-UI CUSTOM envelope from GET /api/events?after={seq}. */
export interface StudioEvent {
  seq: number;
  name: StudioEventName;
  project_id?: string | null;
  id?: string;
}
