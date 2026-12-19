/**
 * The candidate list tells the truth about every revision state: a queued
 * revision that never moved gets a Retry instead of no button at all, and a
 * failed one shows one plain sentence first.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { Candidate, RevisionSummary } from '../../api/types';
import { CandidateList } from './CandidateList';

function summary(overrides: Partial<RevisionSummary>): RevisionSummary {
  return {
    id: 'r-1',
    candidate_id: 'c-1',
    number: 1,
    parent_ids: [],
    branch: false,
    state: 'queued',
    progress: 0,
    detail: 'Queued for production',
    error: null,
    duration_ms: null,
    ready_at: null,
    change_summary: '',
    cause_quote: null,
    approved_at: null,
    poster_url: null,
    ...overrides,
  };
}

function candidate(revisions: RevisionSummary[]): Candidate {
  return {
    id: 'c-1',
    project_id: 'p-1',
    title: 'First',
    idea: 'An idea',
    position: 0,
    latest_ready_revision_id: null,
    revisions,
  };
}

function renderList(candidates: Candidate[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <CandidateList candidates={candidates} selectedId={null} onSelect={vi.fn()} />
    </QueryClientProvider>,
  );
}

describe('CandidateList', () => {
  it('offers Retry for a queued revision that never moved', () => {
    renderList([candidate([summary({ state: 'queued', stuck_queued: true })])]);
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull();
  });

  it('keeps Stop for a queued revision that is still moving', () => {
    renderList([candidate([summary({ state: 'queued', stuck_queued: false })])]);
    expect(screen.getByRole('button', { name: 'Stop' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
  });

  it('shows one plain sentence for a failed revision', () => {
    renderList([
      candidate([
        summary({
          state: 'failed',
          error: 'Words failed: the voice was unclear in 2 sentences. Raw ring text.',
        }),
      ]),
    ]);
    expect(screen.getByText('The voice was unclear in 2 sentences.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
  });

  it('keeps a raw internal error behind Details, plain summary first', () => {
    /* ui-review-fit2 item 4: the live alignment error used to surface as the
       row's only line; the plain summary replaces it and the raw text moves
       behind "Details". */
    const raw =
      "Written span references spoken tokens missing from the alignment (span 'up?' -> 225:226)";
    renderList([candidate([summary({ state: 'failed', error: raw })])]);
    expect(screen.getByText("The words didn't line up with the audio; try again.")).toBeTruthy();
    const details = document.querySelector(
      'details.candidate__details',
    ) as HTMLDetailsElement | null;
    expect(details).toBeTruthy();
    expect(details?.open).toBe(false);
    expect(details?.textContent).toContain(raw);
  });

  it('leaves a ready revision with no Retry or Stop', () => {
    const ready = summary({ state: 'ready', detail: 'Ready' });
    renderList([
      {
        ...candidate([ready]),
        latest_ready_revision_id: ready.id,
      },
    ]);
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull();
  });
});
