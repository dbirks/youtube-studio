import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import PublishingScreen from './index';

describe('PublishingScreen error state', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('renders Try again button when publishing list fails to load', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ error: { code: 'internal', message: 'down' } }), {
        status: 500,
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <PublishingScreen />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByTestId('publishing-down');
    const retry = screen.getByRole('button', { name: 'Try again' });
    const beforeCalls = fetchMock.mock.calls.length;
    fireEvent.click(retry);
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(beforeCalls));
  });
});
