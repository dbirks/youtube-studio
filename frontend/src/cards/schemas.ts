/**
 * Runtime validators for director card payloads (design handoff
 * "Director cards"). The server validates against an allowlisted schema;
 * the client validates again before rendering, because a card that fails
 * validation must render as fallback text with no actions.
 *
 * A validator returns the narrowed payload or null. Null means "do not
 * render this card's UI"; CardView then shows a fallback.
 */

import type { Card, CardKind } from '../api/types';

export interface Choice {
  id: string;
  label: string;
}

export interface QuestionPayload {
  prompt: string;
  choices: Choice[];
  /** What the director assumed so far, so nothing waits on David. */
  assumption_so_far: string | null;
  project: string | null;
  blocking: boolean;
}

export interface GalleryCandidate {
  revision_id: string;
  title: string;
  duration_ms: number | null;
  state: string;
}

export interface CandidateGalleryPayload {
  project: string | null;
  candidates: GalleryCandidate[];
}

export interface EvidenceSource {
  title: string;
  url: string;
  locator: string | null;
  retrieved_at: string | null;
}

export interface EvidencePayload {
  claim: string;
  status: 'sourced' | 'assumed' | 'disputed' | 'measured' | 'derived';
  source: EvidenceSource | null;
  used_in: string[];
}

export interface ChangeItem {
  video: string;
  field: string;
  before: string;
  after: string;
}

export interface ChangeToApprovePayload {
  target: string;
  summary: string;
  items: ChangeItem[];
  kept_fields: string[];
  skipped: string[];
}

export interface WorkRowPayload {
  goal: string;
  project: string | null;
  state: 'queued' | 'running' | 'stopped' | 'failed' | 'done';
  progress: number | null;
  detail: string;
  error: string | null;
  steps: string[];
}

export interface IdeaPayload {
  title: string | null;
  summary: string;
  source: string | null;
  brief_ref: string | null;
}

export interface FallbackPayload {
  text: string;
}

export type CardPayload =
  | { kind: 'question'; payload: QuestionPayload }
  | { kind: 'candidate_gallery'; payload: CandidateGalleryPayload }
  | { kind: 'evidence'; payload: EvidencePayload }
  | { kind: 'change_to_approve'; payload: ChangeToApprovePayload }
  | { kind: 'work_row'; payload: WorkRowPayload }
  | { kind: 'idea'; payload: IdeaPayload }
  | { kind: 'fallback'; payload: FallbackPayload };

/* ---------- small helpers ---------- */

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function str(value: unknown): string | null {
  return typeof value === 'string' ? value : null;
}

function strArray(value: unknown): string[] | null {
  if (!Array.isArray(value)) return null;
  const out: string[] = [];
  for (const item of value) {
    const text = str(item);
    if (text === null) return null;
    out.push(text);
  }
  return out;
}

function optionalStr(value: unknown): string | null {
  return value === undefined || value === null ? null : str(value);
}

/* ---------- per-kind validators ---------- */

function validateQuestion(input: unknown): QuestionPayload | null {
  if (!isObject(input)) return null;
  const prompt = str(input.prompt);
  if (prompt === null || prompt.length === 0) return null;
  if (!Array.isArray(input.choices)) return null;
  const choices: Choice[] = [];
  for (const raw of input.choices) {
    if (!isObject(raw)) return null;
    const id = str(raw.id);
    const label = str(raw.label);
    if (id === null || label === null) return null;
    choices.push({ id, label });
  }
  if (choices.length === 0) return null;
  const assumption = optionalStr(input.assumption_so_far);
  const project = optionalStr(input.project);
  const blocking = input.blocking === undefined ? false : input.blocking === true;
  return { prompt, choices, assumption_so_far: assumption, project, blocking };
}

function validateCandidateGallery(input: unknown): CandidateGalleryPayload | null {
  if (!isObject(input)) return null;
  if (!Array.isArray(input.candidates)) return null;
  const candidates: GalleryCandidate[] = [];
  for (const raw of input.candidates) {
    if (!isObject(raw)) return null;
    const revisionId = str(raw.revision_id);
    const title = str(raw.title);
    if (revisionId === null || title === null) return null;
    const duration =
      typeof raw.duration_ms === 'number' && Number.isFinite(raw.duration_ms)
        ? raw.duration_ms
        : null;
    const state = str(raw.state);
    if (state === null) return null;
    candidates.push({ revision_id: revisionId, title, duration_ms: duration, state });
  }
  return { project: optionalStr(input.project), candidates };
}

const CLAIM_STATUSES = new Set(['sourced', 'assumed', 'disputed', 'measured', 'derived']);

function validateEvidence(input: unknown): EvidencePayload | null {
  if (!isObject(input)) return null;
  const claim = str(input.claim);
  if (claim === null) return null;
  const status = str(input.status);
  if (status === null || !CLAIM_STATUSES.has(status)) return null;
  let source: EvidenceSource | null = null;
  if (input.source !== undefined && input.source !== null) {
    if (!isObject(input.source)) return null;
    const title = str(input.source.title);
    const url = str(input.source.url);
    if (title === null || url === null) return null;
    source = {
      title,
      url,
      locator: optionalStr(input.source.locator),
      retrieved_at: optionalStr(input.source.retrieved_at),
    };
  }
  return {
    claim,
    status: status as EvidencePayload['status'],
    source,
    used_in: strArray(input.used_in) ?? [],
  };
}

function validateChangeToApprove(input: unknown): ChangeToApprovePayload | null {
  if (!isObject(input)) return null;
  const summary = str(input.summary);
  if (summary === null) return null;
  if (!Array.isArray(input.items)) return null;
  const items: ChangeItem[] = [];
  for (const raw of input.items) {
    if (!isObject(raw)) return null;
    const video = str(raw.video);
    const field = str(raw.field);
    const before = str(raw.before);
    const after = str(raw.after);
    if (video === null || field === null || before === null || after === null) return null;
    items.push({ video, field, before, after });
  }
  if (items.length === 0) return null;
  return {
    target: str(input.target) ?? '',
    summary,
    items,
    kept_fields: strArray(input.kept_fields) ?? [],
    skipped: strArray(input.skipped) ?? [],
  };
}

const WORK_STATES = new Set(['queued', 'running', 'stopped', 'failed', 'done']);

function validateWorkRow(input: unknown): WorkRowPayload | null {
  if (!isObject(input)) return null;
  const goal = str(input.goal);
  if (goal === null) return null;
  const state = str(input.state);
  if (state === null || !WORK_STATES.has(state)) return null;
  const progress =
    typeof input.progress === 'number' && Number.isFinite(input.progress) ? input.progress : null;
  return {
    goal,
    project: optionalStr(input.project),
    state: state as WorkRowPayload['state'],
    progress,
    detail: str(input.detail) ?? '',
    error: optionalStr(input.error),
    steps: strArray(input.steps) ?? [],
  };
}

function validateIdea(input: unknown): IdeaPayload | null {
  if (!isObject(input)) return null;
  const summary = str(input.summary);
  if (summary === null || summary.length === 0) return null;
  return {
    title: optionalStr(input.title),
    summary,
    source: optionalStr(input.source),
    brief_ref: optionalStr(input.brief_ref),
  };
}

function validateFallback(input: unknown): FallbackPayload | null {
  /* The server writes { text: string } for a fallback card (contract:
   * "fallback | plain text | none"; the degraded form from
   * services/cards.py uses the same shape). A bare string is accepted too.
   * Empty text is not a card: it renders as nothing. */
  if (typeof input === 'string') {
    return input === '' ? null : { text: input };
  }
  if (isObject(input)) {
    const text = str(input.text);
    if (text !== null && text !== '') return { text };
  }
  return null;
}

type Validator = (payload: unknown) => CardPayload | null;

const validators: Record<CardKind, Validator> = {
  question: (payload) => {
    const result = validateQuestion(payload);
    return result ? { kind: 'question', payload: result } : null;
  },
  candidate_gallery: (payload) => {
    const result = validateCandidateGallery(payload);
    return result ? { kind: 'candidate_gallery', payload: result } : null;
  },
  evidence: (payload) => {
    const result = validateEvidence(payload);
    return result ? { kind: 'evidence', payload: result } : null;
  },
  change_to_approve: (payload) => {
    const result = validateChangeToApprove(payload);
    return result ? { kind: 'change_to_approve', payload: result } : null;
  },
  work_row: (payload) => {
    const result = validateWorkRow(payload);
    return result ? { kind: 'work_row', payload: result } : null;
  },
  idea: (payload) => {
    const result = validateIdea(payload);
    return result ? { kind: 'idea', payload: result } : null;
  },
  fallback: (payload) => {
    const result = validateFallback(payload);
    return result ? { kind: 'fallback', payload: result } : null;
  },
};

/**
 * Validate a card's payload for its kind. Returns null when the card must be
 * shown as fallback text with no actions (handoff "Director cards" rules).
 * A card the server already marked invalid always fails here.
 */
export function validateCard(card: Card): CardPayload | null {
  if (card.state === 'invalid') return null;
  const validator = validators[card.kind];
  if (!validator) return null;
  try {
    return validator(card.payload);
  } catch {
    return null;
  }
}

/**
 * Payload text for the fallback renderer: prefer the kind's plain-text
 * fields, else a JSON excerpt, else nothing.
 */
export function fallbackText(card: Card): string {
  const payload = card.payload as Record<string, unknown>;
  for (const key of ['text', 'prompt', 'summary', 'goal', 'claim']) {
    const value = str(payload?.[key]);
    if (value !== null && value.length > 0) return value;
  }
  try {
    return JSON.stringify(card.payload).slice(0, 280);
  } catch {
    return '';
  }
}
