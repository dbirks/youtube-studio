/**
 * One glance at a task finding (usage review: "WHAT EACH TASK FOUND" was a
 * wall of raw Markdown). `firstFindingSentence` picks the first real sentence
 * of a Markdown finding as plain text — no headings (a heading is not a
 * sentence), no Markdown signs, no fenced code, no list of bare names when a
 * prose sentence exists — cut at a sentence end and at most about 200
 * characters. `Markdown` (Markdown.tsx) renders the whole finding when the
 * owner opens "Show all".
 */

/** Inline Markdown to plain text: links keep their label, signs go away. */
export function inlineToPlain(text: string): string {
  return text
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1') // images keep their alt text
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1') // [label](url) -> label
    .replace(/\*\*([^*]+)\*\*/g, '$1') // **bold**
    .replace(/\*([^*]+)\*/g, '$1') // *emphasis*
    .replace(/`([^`]+)`/g, '$1') // `code`
    .trim();
}

/** True for lines that are not prose: headings, fences, rules, blanks. */
function isSkippedLine(line: string): boolean {
  const trimmed = line.trim();
  return (
    trimmed === '' ||
    /^```/.test(trimmed) ||
    /^\s*#{1,6}\s/.test(line) ||
    /^(-{3,}|\*{3,}|_{3,})\s*$/.test(trimmed)
  );
}

/** True for Markdown list items ("- x", "* x", "+ x", "1. x"). */
function isListItem(line: string): boolean {
  return /^\s*(?:[-*+]|\d+\.)\s+\S/.test(line);
}

const MAX_PREVIEW = 200;

/** Index of the first sentence end (. ! ? — a period before a digit is a
 * decimal point), or -1 when the text holds none. */
function firstSentenceEnd(text: string): number {
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (ch === undefined) continue;
    if (ch === '!' || ch === '?') return i;
    if (ch !== '.') continue;
    const next = text[i + 1];
    if (next === undefined || !/\d/.test(next)) return i;
  }
  return -1;
}

/** Cut *text* at the first sentence end; at most MAX_PREVIEW characters. */
function cutAtSentenceEnd(text: string): string {
  const end = firstSentenceEnd(text);
  if (end !== -1 && end + 1 <= MAX_PREVIEW) return text.slice(0, end + 1);
  // The first sentence runs past the limit (or there is no sentence at
  // all): cut at the last space within the limit and mark the cut.
  const cut = text.lastIndexOf(' ', MAX_PREVIEW);
  return `${text.slice(0, cut > 0 ? cut : MAX_PREVIEW).trimEnd()}…`;
}

/**
 * The first real sentence of a Markdown finding, in plain text, or null when
 * the finding holds nothing but headings and code (nothing to say in one
 * sentence). Prose wins over list items: a list of names is not a sentence,
 * but when the finding is only a list, its first item stands in.
 */
export function firstFindingSentence(markdown: string): string | null {
  const lines = markdown.split(/\r?\n/);
  let inFence = false;
  const prose: string[] = [];
  const items: string[] = [];
  for (const line of lines) {
    if (/^\s*(```|~~~)/.test(line)) {
      inFence = !inFence;
      continue;
    }
    if (inFence || isSkippedLine(line)) continue;
    if (isListItem(line)) {
      items.push(line.replace(/^\s*(?:[-*+]|\d+\.)\s+/, ''));
      continue;
    }
    prose.push(line);
  }
  const source = prose.length > 0 ? prose.join(' ') : (items[0] ?? '');
  const plain = inlineToPlain(source).replace(/\s+/g, ' ').trim();
  if (plain === '') return null;
  return cutAtSentenceEnd(plain);
}
