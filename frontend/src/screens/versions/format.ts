/**
 * Small formatting helpers for the Versions screen. Kept local so this
 * screen does not depend on files other slices are editing.
 */

import type { RevisionSummary } from '../../api/types';

/** "Dec 16, 4:51 PM" from an RFC3339 timestamp (canvas row date). */
export function formatRevisionDate(iso: string | null): string {
  if (iso === null) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const day = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  const time = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
  return `${day}, ${time}`;
}

export interface RevisionStatus {
  text: string;
  /** Token class name for the status colour, or null for default text. */
  colour: 'latest' | 'info' | 'running' | 'needs-you' | 'muted' | null;
}

/** True while the revision is still being produced (not ready or failed). */
export function isRevisionRunning(revision: RevisionSummary): boolean {
  return revision.state !== 'ready' && revision.state !== 'failed';
}

/**
 * The one-line state after the rev label (handoff 04): "latest · watching",
 * "branch", "approved Dec 14", "first draft", failed or "rendering 68%".
 */
export function revisionStatus(revision: RevisionSummary, isLatestReady: boolean): RevisionStatus {
  if (revision.state === 'failed') {
    return { text: 'failed', colour: 'needs-you' };
  }
  if (isRevisionRunning(revision)) {
    const percent =
      revision.progress === null ? '' : ` ${String(Math.round(revision.progress * 100))}%`;
    return { text: `${revision.state}${percent}`, colour: 'running' };
  }
  if (isLatestReady) return { text: 'latest · watching', colour: 'latest' };
  if (revision.approved_at !== null) {
    return { text: `approved ${formatRevisionDate(revision.approved_at)}`, colour: 'info' };
  }
  if (revision.branch) return { text: 'branch', colour: 'muted' };
  if (revision.number === 1 && revision.parent_ids.length === 0) {
    return { text: 'first draft', colour: 'muted' };
  }
  return { text: '', colour: null };
}
