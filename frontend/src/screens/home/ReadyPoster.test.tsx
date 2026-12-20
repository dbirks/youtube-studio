/**
 * The READY FOR YOU thumbnail never renders an empty box (home-truth item
 * 2): the poster when the API serves one, a still from the video (#t= a few
 * seconds in) when the ready revision has no poster yet, and the quiet
 * placeholder only when the render has no media at all.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { apiGet } from '../../api/client';
import type { Candidate, Revision, RevisionSummary } from '../../api/types';
import { posterRevisionFor, ReadyPoster, revisionHasPoster } from './ReadyPoster';

vi.mock('../../api/client', () => ({
  ApiError: class ApiError extends Error {},
  apiGet: vi.fn(),
  apiPost: vi.fn(),
}));

const summary = (overrides: Partial<RevisionSummary> = {}): RevisionSummary => ({
  id: 'rev-1',
  candidate_id: 'cand-1',
  number: 1,
  parent_ids: [],
  branch: false,
  state: 'ready',
  progress: null,
  detail: '',
  error: null,
  duration_ms: 60_000,
  ready_at: '2026-12-19T05:00:00Z',
  change_summary: '',
  cause_quote: null,
  approved_at: null,
  poster_url: '/api/media/poster-1.png',
  ...overrides,
});

function renderPoster(revision: RevisionSummary | null) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ReadyPoster revision={revision} />
    </QueryClientProvider>,
  );
}

describe('ReadyPoster', () => {
  it('shows the served poster and does not fetch the revision', async () => {
    renderPoster(summary());
    const poster = await screen.findByTestId('poster');
    expect(poster.querySelector('img')?.getAttribute('src')).toBe('/api/media/poster-1.png');
    expect(screen.queryByTestId('ready-poster-video')).toBeNull();
    expect(apiGet).not.toHaveBeenCalled();
  });

  it('falls back to a still from the video when the ready revision has no poster', async () => {
    vi.mocked(apiGet).mockResolvedValue({
      video_url: '/api/media/video-1.mp4',
    } as unknown as Revision);
    renderPoster(summary({ poster_url: null }));
    const video = await screen.findByTestId('ready-poster-video');
    expect(video.getAttribute('src')).toBe('/api/media/video-1.mp4#t=3');
    expect(video.getAttribute('preload')).toBe('metadata');
    expect(screen.queryByTestId('poster')).toBeNull();
    expect(apiGet).toHaveBeenCalledWith('/revisions/rev-1');
  });

  it('keeps the quiet placeholder when the render has no media at all', async () => {
    vi.mocked(apiGet).mockResolvedValue({ video_url: '' } as unknown as Revision);
    renderPoster(summary({ poster_url: null }));
    const poster = await screen.findByTestId('poster');
    expect(poster.querySelector('.poster__placeholder')).not.toBeNull();
    expect(screen.queryByTestId('ready-poster-video')).toBeNull();
  });

  it('shows the placeholder when there is no ready revision', () => {
    renderPoster(null);
    expect(screen.queryByTestId('ready-poster-video')).toBeNull();
    expect(apiGet).not.toHaveBeenCalled();
  });
});

/* Walk-fixes1: the suggested/latest ready revision can be missing its
 * poster while the project's other videos have one; the card shows the
 * first ready revision that serves a poster instead of an empty box. */
describe('posterRevisionFor', () => {
  const withPoster = summary();
  const withoutPoster = summary({ id: 'rev-2', poster_url: null });
  const renderingWithPoster = summary({
    id: 'rev-3',
    state: 'rendering',
    poster_url: '/api/media/poster-3.png',
    ready_at: null,
  });
  const candidate = (revisions: RevisionSummary[]): Candidate[] => [
    {
      id: 'c1',
      project_id: 'p1',
      title: 'One',
      idea: '',
      position: 1,
      latest_ready_revision_id: null,
      revisions,
    },
  ];

  it('keeps the primary revision when it serves a poster', () => {
    expect(posterRevisionFor(withPoster, candidate([withoutPoster, withPoster]))).toBe(withPoster);
    expect(revisionHasPoster(withPoster)).toBe(true);
    expect(revisionHasPoster(withoutPoster)).toBe(false);
    expect(revisionHasPoster(null)).toBe(false);
  });

  it('falls back to the first ready revision that has a poster', () => {
    const picked = posterRevisionFor(
      withoutPoster,
      candidate([
        renderingWithPoster,
        withoutPoster,
        summary({ id: 'rev-4', poster_url: '/api/media/poster-4.png' }),
      ]),
    );
    expect(picked?.id).toBe('rev-4');
  });

  it('never picks a revision that is not ready, even with a poster', () => {
    expect(posterRevisionFor(withoutPoster, candidate([renderingWithPoster]))).toBe(withoutPoster);
  });

  it('keeps the primary when no ready revision has a poster (the video still takes over)', () => {
    expect(posterRevisionFor(withoutPoster, candidate([withoutPoster, renderingWithPoster]))).toBe(
      withoutPoster,
    );
    expect(posterRevisionFor(null, candidate([withoutPoster]))).toBeNull();
  });
});
