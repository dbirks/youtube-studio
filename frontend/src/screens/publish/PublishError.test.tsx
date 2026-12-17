import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import PublishScreen from './index';

describe('PublishScreen error state', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('shows PublishError with Try again and Back instead of PublishEmpty when project load fails', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ error: { code: 'internal', message: 'down' } }), {
        status: 500,
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/projects/p1/publish']}>
          <Routes>
            <Route path="/projects/:projectId/publish" element={<PublishScreen />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByTestId('publish-down');
    expect(screen.queryByTestId('publish-empty')).toBeNull();
    const retry = screen.getByRole('button', { name: 'Try again' });
    const back = screen.getByRole('link', { name: 'Back to the project' });
    expect(back.getAttribute('href')).toBe('/projects/p1/review');

    const beforeCalls = fetchMock.mock.calls.length;
    fireEvent.click(retry);
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(beforeCalls));
  });
});
