/**
 * Library screen helpers (docs/contracts/app.md, GET /api/library).
 *
 * The response types (LibraryProject, LibraryHit, LibraryResponse) live in
 * src/api/types.ts per the contract. This module keeps the screen-local
 * filter chips and the hit label/navigation helpers.
 */

import type { LibraryHit, LibraryHitKind } from '../../api/types';

export type { LibraryHit, LibraryHitKind, LibraryProject, LibraryResponse } from '../../api/types';

/** Filter chips on the Library screen (handoff 07). The playlist chip is
 * named per playlist ("Playlist: LLM inference"), one per playlist, and
 * there is no playlist chip at all when the studio has no playlists (usage
 * review 2026-12). */
export type LibraryFilter = 'all' | 'published' | 'drafts' | 'research' | `playlist:${string}`;

export const LIBRARY_BASE_FILTERS: { id: LibraryFilter; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'published', label: 'Published' },
  { id: 'drafts', label: 'Drafts' },
  { id: 'research', label: 'Research only' },
];

/** The full chip list: the base filters plus one named chip per playlist. */
export function libraryFilterChips(playlists: string[]): { id: LibraryFilter; label: string }[] {
  return [
    ...LIBRARY_BASE_FILTERS,
    ...playlists.map((name) => ({
      id: `playlist:${name}` as LibraryFilter,
      label: `Playlist: ${name}`,
    })),
  ];
}

/** The small kind label on a hit row (handoff 07 copy). */
export function libraryHitKindLabel(kind: LibraryHitKind): string {
  switch (kind) {
    case 'research':
      return 'Research note';
    case 'voice_note':
      return 'Your voice note';
    case 'script':
      return 'Script';
    case 'claim':
      return 'Research claim';
  }
}

/**
 * The hit's meta line: kind · where · title. Empty parts are dropped so a
 * hit without a "where" never renders a leading dot ("· Paged attention").
 * A path-styled research-note title is shown as its human title.
 */
export function libraryHitMeta(hit: LibraryHit): string {
  const title = readablePathTitle(hit.title) === null ? hit.title : '';
  return [libraryHitKindLabel(hit.kind), libraryArtifactTitle(hit), title]
    .filter((part) => part !== '')
    .join(' · ');
}

/** A path is a storage label, not a useful thing to print in the meta line. */
function readablePathTitle(value: string): string | null {
  const trimmed = value.trim();
  if (/\s/.test(trimmed)) return null;
  if (!trimmed.includes('/') && !trimmed.includes('\\')) return null;
  const basename = trimmed.split(/[\\/]/).pop()?.trim() ?? '';
  const slug = basename
    .replace(/\.[A-Za-z0-9]+$/, '')
    .replace(/^\d+[-_]/, '')
    .replace(/[-_]+/g, ' ')
    .trim();
  return slug === '' ? basename || null : slug;
}

/**
 * The artifact a hit came from, for the meta line. Research-note artifacts are
 * titled after their note, but one family is titled with its source file path
 * ("notes/03-slug — Human title"). Show the human title rather than the raw
 * path; a path without a human suffix gets a short slug instead.
 */
export function libraryArtifactTitle(hit: LibraryHit): string {
  const where = hit.where ?? '';
  const source = where === '' && readablePathTitle(hit.title) !== null ? hit.title : where;
  const dash = source.indexOf(' — ');
  if (dash > 0) {
    const prefix = source.slice(0, dash);
    if ((prefix.includes('/') || prefix.includes('\\')) && !prefix.includes(' ')) {
      const title = source.slice(dash + ' — '.length).trim();
      if (title !== '') return title;
    }
  }
  return readablePathTitle(source) ?? where;
}

interface ExcerptState {
  text: string;
  start: number;
  end: number;
}

interface Range {
  from: number;
  to: number;
}

/** Remove text outside the marked hit, carrying its absolute offsets along. */
function removeRange(state: ExcerptState, range: Range): ExcerptState | null {
  const { from, to } = range;
  if (from < state.end && to > state.start) return null;
  const shift = to <= state.start ? to - from : 0;
  return {
    text: state.text.slice(0, from) + state.text.slice(to),
    start: state.start - shift,
    end: state.end - shift,
  };
}

/** Keep the copy containing the hit when two copies are equivalent. */
function chooseRemoval(state: ExcerptState, first: Range, second: Range): Range | null {
  const inFirst = state.start >= first.from && state.end <= first.to;
  const inSecond = state.start >= second.from && state.end <= second.to;
  if (inFirst) return second;
  if (inSecond) return first;
  if (state.end <= second.from) return second;
  if (state.start >= second.to) return first;
  return null;
}

/** Find an immediately repeated leading block, including its separating space. */
function repeatedPrefix(text: string, minBlock: number): [Range, Range] | null {
  for (let len = Math.floor(text.length / 2); len >= minBlock; len -= 1) {
    const first = text.slice(0, len);
    const second = text.slice(len, len * 2);
    if (first.toLowerCase() !== second.toLowerCase()) continue;
    if (!/[\s.!?;:,]$/.test(first)) continue;
    return [
      { from: 0, to: len },
      { from: len, to: len * 2 },
    ];
  }
  return null;
}

/** Find a repeated artifact title, including a title cut off by ts_headline. */
function titleCandidate(text: string, title: string): [Range, Range] | null {
  if (title.length < 12) return null;
  const first = text.indexOf(title);
  if (first === 0) {
    const second = text.indexOf(title, title.length);
    if (second > 0 && text.slice(title.length, second).trim() === '') {
      return [
        { from: 0, to: title.length },
        { from: second, to: second + title.length },
      ];
    }
    const restStart = title.length + (text.slice(title.length).match(/^\s+/)?.[0].length ?? 0);
    const rest = text.slice(restStart).trimEnd();
    if (restStart > title.length && rest.length >= 12 && title.startsWith(rest)) {
      return [
        { from: 0, to: title.length },
        { from: restStart, to: text.length },
      ];
    }
  }
  for (let second = text.indexOf(title); second > 0; second = text.indexOf(title, second + 1)) {
    const prefix = text.slice(0, second).trimEnd();
    if (prefix.length < 12 || !title.endsWith(prefix)) continue;
    const beforeSuffix = title.slice(0, title.length - prefix.length);
    if (beforeSuffix !== '' && !/[\s\-–—]$/.test(beforeSuffix)) continue;
    return [
      { from: 0, to: second },
      { from: second, to: second + title.length },
    ];
  }
  return null;
}

/** Return one duplicate to remove without ever searching for the match text. */
function collapseRepeated(state: ExcerptState, title: string, minBlock = 12): Range | null {
  const repeated = repeatedPrefix(state.text, minBlock);
  if (repeated !== null) {
    const range = chooseRemoval(state, repeated[0], repeated[1]);
    if (range !== null && removeRange(state, range) !== null) return range;
  }
  const titled = titleCandidate(state.text, title);
  if (titled === null) return null;
  const range = chooseRemoval(state, titled[0], titled[1]);
  return range !== null && removeRange(state, range) !== null ? range : null;
}

const BRACKET_PAIRS: Record<string, string> = { '(': ')', '[': ']', '{': '}' };
const CLOSING_BRACKETS = new Set(Object.values(BRACKET_PAIRS));

/** Trim an unmatched bracket at an outer edge, never through the marked hit. */
function bracketRepair(state: ExcerptState): Range | null {
  const stack: { char: string; index: number }[] = [];
  const unmatchedClosing: number[] = [];
  for (let index = 0; index < state.text.length; index += 1) {
    if (index >= state.start && index < state.end) continue;
    const char = state.text[index] ?? '';
    const closing = BRACKET_PAIRS[char];
    if (closing !== undefined) {
      stack.push({ char, index });
    } else if (CLOSING_BRACKETS.has(char)) {
      const top = stack.at(-1);
      if (top !== undefined && BRACKET_PAIRS[top.char] === char) stack.pop();
      else unmatchedClosing.push(index);
    }
  }
  const closeBefore = unmatchedClosing.find((index) => index < state.start);
  const closeAfter = unmatchedClosing.find((index) => index >= state.end);
  const openBefore = stack.find((item) => item.index < state.start);
  const openAfter = stack.find((item) => item.index >= state.end);
  if (closeBefore !== undefined) return { from: 0, to: closeBefore + 1 };
  if (openAfter !== undefined) return { from: openAfter.index, to: state.text.length };
  if (closeAfter !== undefined) return { from: closeAfter, to: state.text.length };
  if (openBefore !== undefined) return { from: 0, to: openBefore.index + 1 };
  return null;
}

function isHyphenSuffix(token: string, context: string): boolean {
  const word = token.toLowerCase().replace(/^[^a-z0-9]+|[^a-z0-9]+$/g, '');
  if (word === '') return false;
  const escaped = word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`(^|[^a-z0-9])[a-z0-9]+-${escaped}([^a-z0-9]|$)`, 'i').test(context);
}

/** Normalize whitespace and remove a visible hyphenated-word fragment. */
function cleanEdges(
  state: ExcerptState,
  context: string,
): { state: ExcerptState; leading: boolean; trailing: boolean } {
  const match = state.text.slice(state.start, state.end);
  let before = state.text.slice(0, state.start).replace(/\s+/g, ' ').trimStart();
  let after = state.text.slice(state.end).replace(/\s+/g, ' ').trimEnd();
  let leading = false;
  let trailing = false;
  const first = /^(\S+)(\s+)?/.exec(before);
  if (first !== null && state.start > 0) {
    const token = first[1] ?? '';
    if (isHyphenSuffix(token, context)) {
      before = before.slice(first[0].length).trimStart();
      leading = true;
    }
  }
  if (/[\w]-$/.test(after)) {
    after = after.replace(/[\w]+-$/, '').trimEnd();
    trailing = true;
  }
  return {
    state: {
      text: before + match + after,
      start: before.length,
      end: before.length + match.length,
    },
    leading,
    trailing,
  };
}

/** Add ellipses only where the fragment continues, not after a full sentence. */
function finishExcerpt(
  state: ExcerptState,
  leading: boolean,
  trailing: boolean,
): { before: string; match: string; after: string } {
  const match = state.text.slice(state.start, state.end);
  let before = state.text.slice(0, state.start).trimStart();
  let after = state.text.slice(state.end).trimEnd();
  const needsLeading = leading || (before !== '' && /^[a-z]/.test(before));
  const needsTrailing = trailing || (after !== '' && !/[.!?…)\]}]$/.test(after));
  if (needsLeading && !before.startsWith('…')) before = `…${before}`;
  if (needsTrailing && !after.endsWith('…')) after = `${after}…`;
  if (before === '' && needsLeading) before = '…';
  if (after === '' && needsTrailing) after = '…';
  return { before, match, after };
}

/**
 * Clean a Postgres headline while preserving the server's marked hit. The
 * initial offset is `before.length`; every edit carries that offset instead of
 * finding `match` again (which may occur earlier in the excerpt).
 */
export function libraryHitExcerpt(hit: LibraryHit): {
  before: string;
  match: string;
  after: string;
} {
  const { before, match, after } = hit;
  let state: ExcerptState = {
    text: before + match + after,
    start: before.length,
    end: before.length + match.length,
  };
  let leading = false;
  let trailing = false;
  if (match !== '') {
    for (let count = 0; count < 4; count += 1) {
      const range = collapseRepeated(state, hit.where ?? '');
      if (range === null) break;
      const next = removeRange(state, range);
      if (next === null) break;
      leading ||= range.from === 0 && range.to <= state.start;
      trailing ||= range.from >= state.end && range.to === state.text.length;
      state = next;
    }
  }
  for (let count = 0; count < 8; count += 1) {
    const range = bracketRepair(state);
    if (range === null) break;
    const next = removeRange(state, range);
    if (next === null) break;
    leading ||= range.from === 0 && range.to <= state.start;
    trailing ||= range.from >= state.end && range.to === state.text.length;
    state = next;
  }
  const cleaned = cleanEdges(state, `${hit.where ?? ''} ${state.text}`);
  leading ||= cleaned.leading;
  trailing ||= cleaned.trailing;
  return finishExcerpt(cleaned.state, leading, trailing);
}

/**
 * Where a hit opens. A script hit opens Review at the match time with
 * ?t=ms; everything else opens the project's Review page.
 */
export function libraryHitHref(hit: LibraryHit): string {
  const base = `/projects/${hit.project_id}/review`;
  if (hit.kind !== 'script') return base;
  const params = new URLSearchParams();
  if (hit.candidate_id) params.set('candidate', hit.candidate_id);
  if (hit.at_ms !== null && hit.at_ms !== undefined) params.set('t', String(hit.at_ms));
  const query = params.toString();
  return query === '' ? base : `${base}?${query}`;
}
