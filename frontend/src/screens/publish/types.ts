/**
 * Publish screen types.
 *
 * The publish contracts (PublishFields, PublishPage, …) are documented in
 * docs/contracts/app.md but not yet exported from src/api/types.ts (owned by
 * another slice). They are mirrored here verbatim from the contract; when the
 * shared file gains them, delete these and import instead. Local extensions
 * are marked LOCAL EXTENSION.
 */

import type { RevisionCheck, RevisionSummary } from '../../api/types';
import { formatClockTime } from './format';

export type PublishPrivacy = 'private' | 'unlisted' | 'public';

export interface PublishFields {
  title: string;
  description: string;
  tags: string[];
  category_id: string;
  language: string;
  channel_id: string;
  privacy: PublishPrivacy;
  /** RFC3339; only meaningful with privacy "private". */
  publish_at: string | null;
  playlist_ids: string[];
  contains_synthetic_media: boolean;
}

export interface PublishChannel {
  id: string;
  title: string;
  connected: boolean;
  test_mode: boolean;
}

export interface PublishPlaylist {
  id: string;
  title: string;
}

export interface PublishApproval {
  approved_at: string;
  /** Digest the approval is bound to. */
  intent_digest: string;
  /** False once fields changed after approval (approval cleared). */
  current: boolean;
}

export interface PublishProblem {
  field: string;
  text: string;
}

export interface EarlierUpload {
  title: string;
  youtube_url: string;
  at: string;
}

export interface PublishOperation {
  state: string;
  /** 0..1 while work runs, else null. */
  progress: number | null;
  unfinished_step: string | null;
  error: string | null;
  youtube_url: string | null;
  can_resume: boolean;
  /**
   * The server's plain-words warning, e.g. the fields changed after the
   * upload had already started with the earlier text. Null when nothing
   * needs saying.
   */
  warning: string | null;
  /** True while the runner waits for its next try after a mid-run failure. */
  will_retry: boolean;
  /** RFC3339 of the next try when will_retry, else null. */
  retry_at: string | null;
}

export interface PublishRevision extends RevisionSummary {
  title: string;
  video_url: string;
  poster_url: string | null;
  srt_url: string | null;
  render_sha256: string;
}

export interface PublishPage {
  revision: PublishRevision;
  fields: PublishFields;
  /** Description with the channel footer, exactly what is sent. */
  final_description: string;
  intent_digest: string;
  checks: RevisionCheck[];
  problems: PublishProblem[];
  channel: PublishChannel | null;
  playlists: PublishPlaylist[];
  approval: PublishApproval | null;
  /** Same render already uploaded: warn before publishing again. */
  earlier_uploads: EarlierUpload[];
  operation: PublishOperation | null;
  /**
   * LOCAL EXTENSION: true when the PUT just cleared an approval, so the
   * screen can say so in plain words (the server sends it on every page).
   */
  approval_cleared: boolean;
}

/* ---------- Local constants (not in the contract) ---------- */

/** YouTube title limit; the backend validator uses the same number. */
export const TITLE_MAX_CHARS = 100;
/** YouTube description limit. */
export const DESCRIPTION_MAX_CHARS = 5000;

export const PRIVACY_LABELS: Record<PublishPrivacy, string> = {
  private: 'Private',
  unlisted: 'Unlisted',
  public: 'Public',
};

/**
 * Upload pipeline ladder, from the backend publish state machine
 * (STATE_ORDER in backend/src/studio/publish/operation.py). The contract's
 * operation.state is a plain string; this maps known states onto the ladder.
 * Unknown states render as a single plain row instead.
 */
export const PUBLISH_STEPS: { key: string; label: string }[] = [
  { key: 'verified', label: 'Files verified' },
  { key: 'session_created', label: 'Upload session opened' },
  { key: 'uploading', label: 'Uploading the video' },
  { key: 'uploaded', label: 'Upload finished' },
  { key: 'processing', label: 'YouTube is processing' },
  { key: 'captions_done', label: 'Captions uploaded' },
  { key: 'playlists_done', label: 'Playlists updated' },
  { key: 'complete', label: 'Published' },
];

const STATE_INDEX: Record<string, number> = Object.fromEntries(
  PUBLISH_STEPS.map((step, index) => [step.key, index]),
);

/** Index of the current state on the ladder, or -1 when unknown. */
export function publishStepIndex(state: string): number {
  return STATE_INDEX[state] ?? -1;
}

export type StepStatus = 'done' | 'running' | 'pending' | 'failed';

/** Step statuses for a ladder render; null when the state is unknown. */
export function publishStepStatuses(
  operation: PublishOperation,
): { label: string; status: StepStatus }[] | null {
  const index = publishStepIndex(operation.state);
  if (index < 0) return null;
  const failed = operation.state === 'failed' || operation.state === 'needs_attention';
  if (operation.state === 'complete') {
    return PUBLISH_STEPS.map((step) => ({ label: step.label, status: 'done' as const }));
  }
  return PUBLISH_STEPS.map((step, stepIndex) => {
    if (failed) {
      if (stepIndex < index) return { label: step.label, status: 'done' as const };
      if (stepIndex === index) return { label: step.label, status: 'failed' as const };
      return { label: step.label, status: 'pending' as const };
    }
    if (stepIndex < index) return { label: step.label, status: 'done' as const };
    if (stepIndex === index) return { label: step.label, status: 'running' as const };
    return { label: step.label, status: 'pending' as const };
  });
}

/**
 * Plain words for the backend's pending_step keys
 * (backend/src/studio/publish/operation.py): the step the operation was
 * last working on, which survives halts so the state says which step is
 * unfinished. Unknown values print as-is.
 */
export function stepLabelFor(step: string): string {
  const labels: Record<string, string> = {
    upload: 'Uploading the video',
    processing: 'YouTube is processing',
    captions: 'Uploading captions',
    playlists: 'Updating playlists',
    complete: 'Publishing',
  };
  return labels[step] ?? step;
}

/**
 * The headline of the working row: which step it is working on, or which
 * step it stopped at. Never a contradictory pair like "Uploading ·
 * Captions uploaded".
 */
export function operationHeadline(operation: PublishOperation): string {
  if (operation.state === 'complete') return 'Published';
  // A mid-run failure waits for its next try: the headline is the try time
  // ("Trying again at 2:32 PM"), never "failed", while the runner retries.
  if (operation.will_retry && operation.retry_at !== null) {
    const when = formatClockTime(operation.retry_at);
    if (when !== '') return `Trying again at ${when}`;
  }
  const stopped =
    operation.unfinished_step !== null ? stepLabelFor(operation.unfinished_step) : null;
  if (operation.state === 'failed') {
    return stopped === null ? 'Failed' : `Failed · stopped at ${stopped}`;
  }
  if (operation.state === 'needs_attention') {
    return stopped === null ? 'Needs attention' : `Needs attention · stopped at ${stopped}`;
  }
  // Running: the ladder says which step is working.
  const steps = publishStepStatuses(operation);
  const running = steps?.find((step) => step.status === 'running');
  if (running !== undefined) return `Working on: ${running.label}`;
  if (stopped !== null) return `${operationStateWord(operation.state)} · ${stopped}`;
  return operationStateWord(operation.state);
}

/** Plain words for an operation state the ladder does not know. */
export function operationStateWord(state: string): string {
  const words: Record<string, string> = {
    draft: 'Draft',
    requested: 'Waiting to upload',
    uploading: 'Uploading',
    processing: 'Processing',
    processed: 'Processed',
    published: 'Published',
    scheduled: 'Scheduled',
    failed: 'Failed',
    unknown: 'Unknown',
    needs_attention: 'Needs attention',
    complete: 'Published',
  };
  return words[state] ?? state;
}
