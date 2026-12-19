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

/** The stored text split into non-empty lines. */
function summaryLines(changeSummary: string): string[] {
  return changeSummary
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line !== '');
}

/**
 * The one-line change summary for a revision card (handoff 04). A revised
 * revision stores the raw before/after comparison lines ("Not done: …
 * (before before-00.png, after after-00.png)") with the model's plain
 * summary written last; the card shows that last line, and the full text
 * stays behind "Show details" (ui-screens-fit item 3).
 */
export function oneLineChangeSummary(changeSummary: string): string {
  const lines = summaryLines(changeSummary);
  if (lines.length === 0) return '';
  return lines[lines.length - 1] ?? '';
}

/** True when a card hides raw detail lines behind "Show details". */
export function hasRawChangeDetail(changeSummary: string): boolean {
  return summaryLines(changeSummary).length > 1;
}

/**
 * A run note quotes each remark in single quotes, separated by "; " and
 * ended by "." (director/review/store.py): "Change requests: 'I want to …';
 * 'Short videos …'. The owner is talking about the whole video, not one
 * spot." The Versions card shows the owner's words only, quoted once
 * (ui-compare-publish2 item 2): the quoted remarks joined, without the
 * "Change requests:" prefix, the closing punctuation or the director's
 * trailing comment. An apostrophe inside a remark ("I can't …") never ends
 * a quote: a closing quote is followed by ";", ".", whitespace or the end.
 * A note without quoted remarks is shown as it is.
 */
const QUOTED_REMARK = /'((?:[^']|'(?![';.]))*)'(?=;|\.|\s|$)/g;

export function ownerNoteWords(causeQuote: string): string {
  const words: string[] = [];
  for (const match of causeQuote.matchAll(QUOTED_REMARK)) {
    const inner = (match[1] ?? '').trim();
    if (inner !== '') words.push(inner);
  }
  if (words.length === 0) return causeQuote.trim();
  // Remarks read as separate sentences: a full stop between them when one
  // remark does not end with punctuation.
  return words.reduce((text, word) =>
    /[.!?…]$/.test(text) ? `${text} ${word}` : `${text}; ${word}`,
  );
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
