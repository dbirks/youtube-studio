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

export type ClaimStatus = 'sourced' | 'assumed' | 'disputed' | 'measured';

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

export interface RevisionCheck {
  code: string;
  label: string;
  status: 'pass' | 'warn' | 'fail';
  detail: string;
}

export interface Revision extends RevisionSummary {
  title: string;
  mental_object: MentalObject;
  video_url: string;
  poster_url: string;
  srt_url: string;
  vtt_url: string;
  script: ScriptLine[];
  scenes: Scene[];
  cues: Cue[];
  claims: Claim[];
  remarks: Remark[];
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
}

/* ---------- Messages and director cards ---------- */

export interface TranscriptionState {
  state: 'pending' | 'running' | 'done' | 'failed';
  progress: number | null;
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

export interface ShellResponse {
  badge: number;
  active_projects: Project[];
  running_tasks: number;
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

/* ---------- Server-sent events ---------- */

export type StudioEventName =
  | 'message.created'
  | 'message.updated'
  | 'project.updated'
  | 'task.updated'
  | 'revision.updated'
  | 'card.updated'
  | 'capture.updated'
  | 'publish.updated';

/** The AG-UI CUSTOM envelope from GET /api/events?after={seq}. */
export interface StudioEvent {
  seq: number;
  name: StudioEventName;
  project_id?: string | null;
  id?: string;
}
