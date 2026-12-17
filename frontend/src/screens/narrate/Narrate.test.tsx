import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import NarrateScreen from './index';

describe('NarrateScreen error state', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('offers Try again and Back to Review when loading fails', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ error: { code: 'internal', message: 'down' } }), {
        status: 500,
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/projects/p1/narrate']}>
          <Routes>
            <Route path="/projects/:projectId/narrate" element={<NarrateScreen />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const err = await screen.findByTestId('narrate-error');
    expect(err).toBeTruthy();
    const retry = screen.getByRole('button', { name: 'Try again' });
    const back = screen.getByRole('link', { name: 'Back to Review' });
    expect(back.getAttribute('href')).toBe('/projects/p1/review');

    const beforeCalls = fetchMock.mock.calls.length;
    fireEvent.click(retry);
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(beforeCalls));
  });
});
