/**
 * Library screen helpers (docs/contracts/app.md, GET /api/library).
 *
 * The response types (LibraryProject, LibraryHit, LibraryResponse) live in
 * src/api/types.ts per the contract. This module keeps the screen-local
 * filter chips and the hit label/navigation helpers.
 */

import type { LibraryHit, LibraryHitKind } from '../../api/types';

export type { LibraryHit, LibraryHitKind, LibraryProject, LibraryResponse } from '../../api/types';

/** Filter chips on the Library screen (handoff 07). */
export type LibraryFilter = 'all' | 'published' | 'drafts' | 'research' | 'playlist';

export const LIBRARY_FILTERS: { id: LibraryFilter; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'published', label: 'Published' },
  { id: 'drafts', label: 'Drafts' },
  { id: 'research', label: 'Research only' },
  { id: 'playlist', label: 'Playlist' },
];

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
 */
export function libraryHitMeta(hit: LibraryHit): string {
  return [libraryHitKindLabel(hit.kind), hit.where, hit.title]
    .filter((part) => part !== '')
    .join(' · ');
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
