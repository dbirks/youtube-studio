import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ProjectEntryScreen from './index';

describe('ProjectEntryScreen error states', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('offers Try again and Back to Home when loading fails', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ error: { code: 'internal', message: 'down' } }), {
        status: 500,
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/projects/p1']}>
          <Routes>
            <Route path="/projects/:projectId" element={<ProjectEntryScreen />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const err = await screen.findByTestId('project-entry-error');
    expect(err.textContent).toContain("Can't reach the studio server");
    const retry = screen.getByRole('button', { name: 'Try again' });
    const back = screen.getByRole('link', { name: 'Back to Home' });
    expect(back.getAttribute('href')).toBe('/');

    const before = fetchMock.mock.calls.length;
    fireEvent.click(retry);
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(before));
  });

  it('renders the project-not-found state with a Library link on 404', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ error: { code: 'not_found', message: 'missing' } }), {
        status: 404,
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/projects/missing']}>
          <Routes>
            <Route path="/projects/:projectId" element={<ProjectEntryScreen />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByRole('heading', { name: 'Project not found' });
    // A 404 is the server answering: it must not say the server is down,
    // and the raw id must not appear.
    expect(screen.queryByText(/Can't reach the studio server/)).toBeNull();
    expect(screen.queryByText(/missing/)).toBeNull();
    const library = screen.getByRole('link', { name: 'Go to Library' });
    expect(library.getAttribute('href')).toBe('/library');
  });
});
