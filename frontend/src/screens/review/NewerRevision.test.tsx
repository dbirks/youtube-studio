/**
 * Review says what happened to a revision newer than the one on screen (seen live: a spoken
 * revision failed and Review still showed only "rev 3 · latest").
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Candidate, RevisionSummary } from '../../api/types';
import { NewerRevision } from './NewerRevision';

function summary(overrides: Partial<RevisionSummary>): RevisionSummary {
  return {
    id: 'r-3',
    candidate_id: 'c-1',
    number: 3,
    parent_ids: [],
    branch: false,
    state: 'ready',
    progress: 1,
    detail: '',
    error: null,
    duration_ms: 82000,
    ready_at: null,
    change_summary: '',
    cause_quote: null,
    approved_at: null,
    poster_url: null,
    ...overrides,
  };
}

function candidate(newer: Partial<RevisionSummary> | null): Candidate {
  const revisions = [summary({})];
  if (newer !== null) revisions.push(summary({ id: 'r-4', number: 4, ...newer }));
  return {
    id: 'c-1',
    project_id: 'p-1',
    title: 'Lookup',
    idea: '',
    position: 0,
    latest_ready_revision_id: 'r-3',
    revisions,
  };
}

function renderNotice(c: Candidate, watching: number | null = 3) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <NewerRevision candidate={c} watchingNumber={watching} />
    </QueryClientProvider>,
  );
}

describe('NewerRevision', () => {
  it('says nothing when the newest revision is the one on screen', () => {
    renderNotice(candidate(null));
    expect(screen.queryByTestId('review-newer-revision')).toBeNull();
  });

  it('says a newer revision is being made, with its progress', () => {
    renderNotice(candidate({ state: 'animating', progress: 0.45 }));
    expect(screen.getByTestId('review-newer-revision').textContent).toBe(
      'Revision 4 is being made (animating 45%). You are watching revision 3.',
    );
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('says a newer revision failed in plain words and offers Try again', () => {
    renderNotice(
      candidate({
        state: 'failed',
        progress: null,
        error: 'the revision scene writer did not return valid code',
      }),
    );
    const notice = screen.getByTestId('review-newer-revision');
    expect(notice.textContent).toContain(
      'Revision 4 could not be finished: The picture for this change could not be drawn this time; try again.',
    );
    expect(notice.textContent).not.toContain('scene writer');
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
  });

  it('offers Continue for a stopped revision', () => {
    renderNotice(candidate({ state: 'failed', error: 'Stopped by owner' }));
    expect(screen.getByTestId('review-newer-revision').textContent).toContain(
      'Revision 4 was stopped.',
    );
    expect(screen.getByRole('button', { name: 'Continue' })).toBeTruthy();
  });
});
