import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';
import type { HomeResponse } from '../../api/types';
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
