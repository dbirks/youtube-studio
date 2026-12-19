/**
 * Publish screen formatting helpers. Sentence case copy; ids, hashes longer
 * than 12 characters and raw JSON are never rendered (task rule).
 */

/** The check codes that speak about captions (the contract's codes). */
export const CAPTION_CHECK_CODES = ['captions', 'caption_text', 'caption_timing'];

const LANGUAGE_NAMES: Record<string, string> = {
  en: 'English',
  es: 'Spanish',
  fr: 'French',
  de: 'German',
  it: 'Italian',
  pt: 'Portuguese',
  nl: 'Dutch',
  ja: 'Japanese',
  ko: 'Korean',
  zh: 'Chinese',
};

/** "English" from an ISO 639-1 code; the code itself when unknown. */
export function languageLabel(code: string): string {
  return LANGUAGE_NAMES[code.toLowerCase()] ?? code;
}

/** "7f3a…c21": at most 12 hash characters, never the full digest. */
export function shortHash(hash: string): string {
  if (hash.length <= 12) return hash;
  return `${hash.slice(0, 4)}…${hash.slice(-3)}`;
}

/**
 * "Growing shelf · rev 3", printed once. The contract keeps the revision
 * number in its own field, but titles in the wild sometimes already carry
 * it ("Growing shelf · rev 3"); appending again would read "… · rev 3 ·
 * rev 3".
 */
export function revisionHeading(title: string, number: number): string {
  const marker = `rev ${String(number)}`;
  return title.includes(marker) ? title : `${title} · ${marker}`;
}

const DATE_TIME = new Intl.DateTimeFormat(undefined, {
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
});

const DATE_ONLY = new Intl.DateTimeFormat(undefined, {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
});

const DATE_TIME_YEAR = new Intl.DateTimeFormat(undefined, {
  month: 'short',
  day: 'numeric',
  year: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
});

/** "Dec 16, 4:30 pm" from an RFC3339 string, with the year when it is not this one; "" when absent. */
export function formatDateTime(value: string | null): string {
  if (value === null || value === '') return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const otherYear = date.getFullYear() !== new Date().getFullYear();
  return (otherYear ? DATE_TIME_YEAR : DATE_TIME).format(date);
}

/** "Dec 16, 2026" from an RFC3339 string; "" when absent. */
export function formatDate(value: string | null): string {
  if (value === null || value === '') return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return DATE_ONLY.format(date);
}

/** Time zone abbreviation on that date (EST or EDT), for the approval sentence ("PST", "UTC", …). */
export function timeZoneLabel(at: string): string {
  try {
    const parts = new Intl.DateTimeFormat(undefined, { timeZoneName: 'short' }).formatToParts(
      new Date(at),
    );
    return parts.find((part) => part.type === 'timeZoneName')?.value ?? 'your time zone';
  } catch {
    return 'your time zone';
  }
}

const CLOCK = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });

/** "2:32 PM" from an RFC3339 string; "" when absent. The retry line uses it. */
export function formatClockTime(value: string | null): string {
  if (value === null || value === '') return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return CLOCK.format(date);
}

/** "m:ss" for milliseconds, used by evidence and check details. */
export function formatTimecode(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, '0')}`;
}

/** "12 min ago" style relative time; "" for invalid input. */
export function formatAgo(value: string | null): string {
  if (value === null || value === '') return '';
  const then = new Date(value).getTime();
  if (Number.isNaN(then)) return '';
  const seconds = Math.round((Date.now() - then) / 1000);
  if (seconds < 60) return 'just now';
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} hr ago`;
  const days = Math.round(hours / 24);
  return `${days} day${days === 1 ? '' : 's'} ago`;
}

/** datetime-local input value (YYYY-MM-DDTHH:mm) for an RFC3339 string. */
export function toDateTimeLocal(value: string | null): string {
  if (value === null || value === '') return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`;
}

/** RFC3339 from a datetime-local input value; null when empty/invalid. */
export function fromDateTimeLocal(value: string): string | null {
  if (value === '') return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toISOString();
}
