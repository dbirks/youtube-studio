/**
 * Safe match highlighting (handoff 07: "the match highlighted in assumed
 * colour"). The server sends before/match/after parts; we render them as
 * React nodes with a <mark> around the match. No HTML from the server ever
 * reaches the DOM (no dangerouslySetInnerHTML, no RegExp built from text).
 */

import type { LibraryHit } from './types';

export interface HighlightProps {
  hit: Pick<LibraryHit, 'before' | 'match' | 'after'>;
}

export function Highlight({ hit }: HighlightProps) {
  const { before, match, after } = hit;
  if (match === '') {
    return (
      <>
        {before}
        {after}
      </>
    );
  }
  return (
    <>
      {before}
      <mark className="library__mark">{match}</mark>
      {after}
    </>
  );
}
