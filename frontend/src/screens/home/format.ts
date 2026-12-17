/** Time and date formatting for home and review (mono timecodes, tabular). */

/** 0:52 / 1:08 — integer seconds, minutes without padding. */
export function formatTimecode(ms: number): string {
  const totalSeconds = Math.max(0, Math.round(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = String(totalSeconds % 60).padStart(2, '0');
  return `${minutes}:${seconds}`;
}

/** "0:14 / 0:52" */
export function formatTimecodeRange(currentMs: number, totalMs: number): string {
  return `${formatTimecode(currentMs)} / ${formatTimecode(totalMs)}`;
}

/** "5:18 PM" from an RFC3339 timestamp. */
export function formatClock(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
}

/** "12:41 spoken" — mm:ss of speech. */
export function formatSpoken(ms: number): string {
  return formatTimecode(ms);
}

/** "12 min ago" style relative time for ready markers. */
export function formatAgo(iso: string | null): string | null {
  if (iso === null) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  const deltaMs = Date.now() - date.getTime();
  if (deltaMs < 0) return 'just now';
  const minutes = Math.round(deltaMs / 60_000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

/**
 * The failure reason for a "Render failed" heading, without repeating the
 * heading's own first words (visual review 9): "Render failed: the sandbox
 * …" becomes "the sandbox …" under the heading.
 */
export function stripRenderFailedPrefix(text: string | null | undefined): string {
  if (text === null || text === undefined || text.trim() === '') {
    return 'The render failed. Partial results are kept.';
  }
  const stripped = text.replace(/^render failed:?\s*/i, '');
  return stripped === '' ? text : stripped;
}
