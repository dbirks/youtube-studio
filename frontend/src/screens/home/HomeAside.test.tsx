import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';
import { formatClock } from './format';
import { HomeAside } from './HomeAside';

describe('HomeAside', () => {
  it('shows the timestamp on both owner and director bubbles', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const ownerAt = '2026-12-16T17:18:00Z';
    const directorAt = '2026-12-16T17:19:00Z';
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <HomeAside
            messages={[
              {
                id: 'm1',
                role: 'owner',
                project_id: 'p1',
                text: 'Owner note',
                capture_id: null,
                spoken_ms: null,
                transcription: null,
                cards: [],
                created_at: ownerAt,
              },
              {
                id: 'm2',
                role: 'director',
                project_id: 'p1',
                text: 'Director reply',
                capture_id: null,
                spoken_ms: null,
                transcription: null,
                cards: [],
                created_at: directorAt,
              },
            ]}
            tasks={[]}
            banners={[]}
            columnCardIds={new Set()}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByTestId('conv-owner').textContent).toContain(`You · ${formatClock(ownerAt)}`);
    expect(screen.getByTestId('conv-director').textContent).toContain(
      `Director · ${formatClock(directorAt)}`,
    );
  });
});
