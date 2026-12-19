import { describe, expect, it } from 'vitest';
import { type LibraryHit, libraryArtifactTitle, libraryHitExcerpt, libraryHitMeta } from './types';

function makeHit(overrides: Partial<LibraryHit> = {}): LibraryHit {
  return {
    kind: 'research',
    project_id: 'project-1',
    title: 'Project title',
    before: '',
    match: 'lookup',
    after: '',
    where: '',
    ...overrides,
  };
}

describe('libraryHitExcerpt', () => {
  it('leaves an already clean, ellipsized excerpt alone', () => {
    const hit = makeHit({
      before: '…vLLM allocates the cache in ',
      match: 'paged',
      after: ' blocks of 16 tokens by default…',
    });
    expect(libraryHitExcerpt(hit)).toEqual({
      before: hit.before,
      match: hit.match,
      after: hit.after,
    });
  });

  it('removes the repeated artifact lead-in without moving the hit', () => {
    // Sanitized from the real `lookup` response: the artifact title is both
    // prepended by the backend and repeated at the start of search_text.
    const result = libraryHitExcerpt(
      makeHit({
        before: '',
        match: 'Lookup',
        after:
          ' flow: primary sources found Lookup flow: primary sources found Two primary sources',
        where: 'Lookup flow: primary sources found',
      }),
    );
    expect(result).toEqual({
      before: '',
      match: 'Lookup',
      after: ' flow: primary sources found Two primary sources…',
    });
  });

  it('keeps the later occurrence marked when an earlier copy is collapsed', () => {
    // The first "lookup" in `before` is context, not the server's match. A
    // deduped.indexOf(match) implementation highlights that earlier word.
    const result = libraryHitExcerpt(
      makeHit({
        before: 'Lookup flow: primary sources found Lookup flow: primary sources found Two lookup ',
        match: 'lookup',
        after: ' table',
      }),
    );
    expect(result).toEqual({
      before: '…Lookup flow: primary sources found Two lookup ',
      match: 'lookup',
      after: ' table…',
    });
  });

  it('keeps the hit when it is in the second repeated copy', () => {
    const result = libraryHitExcerpt(
      makeHit({
        before: 'Lookup flow: primary sources found ',
        match: 'Lookup',
        after: ' flow: primary sources found Two primary sources',
        where: 'Lookup flow: primary sources found',
      }),
    );
    expect(result).toEqual({
      before: '…',
      match: 'Lookup',
      after: ' flow: primary sources found Two primary sources…',
    });
  });

  it('collapses a title repeated with a different leading prefix', () => {
    const result = libraryHitExcerpt(
      makeHit({
        before: '',
        match: 'lookup',
        after:
          ' row reaches the right layer, and why it stays How a lookup row reaches the right layer, and why it stays Two primary',
        where: 'How a lookup row reaches the right layer, and why it stays',
      }),
    );
    expect(result.after).toBe(' row reaches the right layer, and why it stays Two primary…');
    expect(result.match).toBe('lookup');
  });

  it('trims a hyphenated-word fragment at the start and marks the omission', () => {
    // Sanitized from the real hit whose before text began with "gram table?".
    const result = libraryHitExcerpt(
      makeHit({
        before: 'gram table? ## Research note: DeepSeek-V4.1-Flash-1214 Engram ',
        match: 'lookup',
        after: ' mechanism (partial, budget-limited)\n- Engram layer',
        where: 'What row does DeepSeek-V4.1 actually read from its n-gram table?',
      }),
    );
    expect(result.before.startsWith('…table?')).toBe(true);
    expect(result.before).not.toContain('gram table?');
    expect(result.match).toBe('lookup');
    expect(result.after.endsWith('…')).toBe(true);
  });

  it('uses the artifact title to recognize a hyphenated-word fragment', () => {
    const result = libraryHitExcerpt(
      makeHit({
        before: 'gram PLE raises while the ',
        match: 'lookup',
        after: ' table continues',
        where: 'n-gram PLE raises while the lookup table is read',
      }),
    );
    expect(result.before).toBe('…PLE raises while the ');
    expect(result.match).toBe('lookup');
  });

  it('trims an unclosed trailing bracket instead of showing a partial clause', () => {
    // Sanitized from the real headline ending in "(layers".
    const result = libraryHitExcerpt(
      makeHit({ before: 'The ', match: 'lookup', after: ' table (layers' }),
    );
    expect(result).toEqual({ before: 'The ', match: 'lookup', after: ' table…' });
  });

  it('removes an unmatched closing bracket at the leading edge', () => {
    const result = libraryHitExcerpt(
      makeHit({ before: 'Face official orgs) ', match: 'lookup', after: ' table' }),
    );
    expect(result.before).toBe('…');
    expect(result.match).toBe('lookup');
    expect(result.after).toBe(' table…');
  });
});

describe('libraryArtifactTitle', () => {
  it('uses the human title after a source path', () => {
    const hit = makeHit({
      where: 'notes/03-lookup-flow-primary-source — token → row → layer flow',
    });
    expect(libraryArtifactTitle(hit)).toBe('token → row → layer flow');
    expect(libraryHitMeta(hit)).toBe('Research note · token → row → layer flow · Project title');
  });

  it('turns a path-only title into a short readable slug', () => {
    const hit = makeHit({
      title: 'notes/03-lookup-flow-primary-source',
      where: 'notes/03-lookup-flow-primary-source',
    });
    expect(libraryArtifactTitle(hit)).toBe('lookup flow primary source');
    expect(libraryHitMeta(hit)).toBe('Research note · lookup flow primary source');
  });
});
