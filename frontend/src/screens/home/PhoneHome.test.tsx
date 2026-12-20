import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';
import type { Candidate, HomeResponse, RevisionSummary } from '../../api/types';
import { PhoneHome } from './PhoneHome';

describe('PhoneHome', () => {
  it('shows the idea summary instead of repeating "Idea from the director"', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const data: HomeResponse = {
      ready: {
        project: {
          id: 'p1',
          slug: 'kv',
          title: 'KV cache growth',
          goal: 'Explain KV cache.',
          state: 'ready',
          status_line: 'Ready',
          needs_you: false,
          updated_at: '2026-12-16T17:00:00Z',
          suggested_revision_id: 'r1',
          suggestion: null,
        },
        candidates: [
          {
            id: 'c1',
            project_id: 'p1',
            title: 'Growing shelf',
            idea: 'Shelf',
            position: 1,
            latest_ready_revision_id: 'r1',
            revisions: [],
          },
        ],
      },
      questions: [],
      ideas: [
        {
          id: 'idea-1',
          kind: 'idea',
          version: 1,
          project_id: 'p4',
          state: 'open',
          payload: {
            title: 'Idea from the director',
            summary: 'Why a long prompt delays the first token.',
            source: null,
            brief_ref: 'p4',
          },
          answer: null,
          created_at: '2026-12-16T17:00:00Z',
        },
      ],
      messages: [],
      tasks: [],
      banners: [],
    };
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <PhoneHome data={data} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getAllByText('Idea from the director')).toHaveLength(1);
    expect(screen.getByText('Why a long prompt delays the first token.')).toBeTruthy();
  });
});

/* Walk-fixes1: the phone hub counts videos (the rest of the app says
 * "videos", never "candidates") and its thumbnail falls back to the first
 * ready revision that serves a poster when the suggested one has none. */
describe('PhoneHome ready line and poster', () => {
  const summary = (
    id: string,
    candidateId: string,
    posterUrl: string | null,
    readyAt: string,
  ): RevisionSummary => ({
    id,
    candidate_id: candidateId,
    number: 1,
    parent_ids: [],
    branch: false,
    state: 'ready',
    progress: null,
    detail: '',
    error: null,
    duration_ms: 6000,
    ready_at: readyAt,
    change_summary: '',
    cause_quote: null,
    approved_at: null,
    poster_url: posterUrl,
  });

  const candidate = (
    id: string,
    title: string,
    position: number,
    latestReadyId: string | null,
    revisions: RevisionSummary[],
  ): Candidate => ({
    id,
    project_id: 'p1',
    title,
    idea: '',
    position,
    latest_ready_revision_id: latestReadyId,
    revisions,
  });

  const homeWith = (candidates: Candidate[], suggested: string | null): HomeResponse => ({
    ready: {
      project: {
        id: 'p1',
        slug: 'kv',
        title: 'KV cache growth',
        goal: 'Explain KV cache.',
        state: 'ready',
        status_line: 'Ready',
        needs_you: false,
        updated_at: '2026-12-16T17:00:00Z',
        suggested_revision_id: suggested,
        suggestion: null,
      },
      candidates,
    },
    questions: [],
    ideas: [],
    messages: [],
    tasks: [],
    banners: [],
  });

  const renderHome = (data: HomeResponse) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <PhoneHome data={data} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
  };

  it('counts videos, not candidates, on the ready line', () => {
    renderHome(
      homeWith(
        [
          candidate('c1', 'One', 1, 'r1', [
            summary('r1', 'c1', '/api/media/poster-1.png', '2026-12-16T16:00:00Z'),
          ]),
          candidate('c2', 'Two', 2, 'r2', [
            summary('r2', 'c2', '/api/media/poster-2.png', '2026-12-16T16:30:00Z'),
          ]),
        ],
        'r1',
      ),
    );
    const line = screen.getByTestId('phone-ready').querySelector('.phone-ready__line');
    expect(line?.textContent).toContain('2 videos');
    expect(line?.textContent).not.toContain('candidates');
  });

  it('shows the first ready poster when the suggested revision has none', () => {
    renderHome(
      homeWith(
        [
          candidate('c1', 'One', 1, 'r-sug', [
            summary('r-old', 'c1', '/api/media/poster-2.png', '2026-12-16T16:00:00Z'),
            summary('r-sug', 'c1', null, '2026-12-16T17:00:00Z'),
          ]),
        ],
        'r-sug',
      ),
    );
    const img = screen.getByTestId('phone-ready').querySelector('.phone-ready__thumb img');
    expect(img?.getAttribute('src')).toBe('/api/media/poster-2.png');
  });

  it('keeps the suggested poster when it serves one', () => {
    renderHome(
      homeWith(
        [
          candidate('c1', 'One', 1, 'r-sug', [
            summary('r-old', 'c1', '/api/media/poster-2.png', '2026-12-16T16:00:00Z'),
            summary('r-sug', 'c1', '/api/media/poster-1.png', '2026-12-16T17:00:00Z'),
          ]),
        ],
        'r-sug',
      ),
    );
    const img = screen.getByTestId('phone-ready').querySelector('.phone-ready__thumb img');
    expect(img?.getAttribute('src')).toBe('/api/media/poster-1.png');
  });
});
