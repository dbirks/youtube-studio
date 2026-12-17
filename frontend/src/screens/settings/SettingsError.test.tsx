import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { GuidanceSection } from './GuidanceSection';
import { ProposalCard } from './ProposalCard';
import { ModelsSection } from './SectionBodies';

describe('Settings error and Escape handling', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('renders Try again on ModelsSection error and refetches on click', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ error: { code: 'internal', message: 'down' } }), {
        status: 500,
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ModelsSection />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByTestId('settings-models-down');
    const retry = screen.getByRole('button', { name: 'Try again' });
    const before = fetchMock.mock.calls.length;
    fireEvent.click(retry);
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(before));
  });

  it('renders Try again on GuidanceSection error and refetches on click', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ error: { code: 'internal', message: 'down' } }), {
        status: 500,
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <GuidanceSection />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByTestId('guidance-down');
    const retry = screen.getByRole('button', { name: 'Try again' });
    const before = fetchMock.mock.calls.length;
    fireEvent.click(retry);
    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(before));
  });

  it('closes ProposalCard inline edit on Escape', () => {
    render(
      <ProposalCard
        proposal={{
          id: 'gp1',
          project_id: null,
          kind: 'teaching_guide',
          title: 'Slow down',
          reason: 'Said too fast',
          diff_text: '+ Slow down',
          proposed_content: {},
          evidence: [],
          state: 'pending',
          created_at: '2026-12-16T17:00:00Z',
          resolved_at: null,
        }}
        nextVersion={8}
        busy={false}
        onAccept={vi.fn()}
        onReject={vi.fn()}
        onProjectOnly={vi.fn()}
        onEdit={vi.fn()}
      />,
    );

    expect(screen.getByText('Said too fast')).toBeTruthy();
    fireEvent.click(screen.getByTestId('guidance-edit-gp1'));
    const textarea = screen.getByTestId('guidance-edit-diff');
    fireEvent.keyDown(textarea, { key: 'Escape' });
    expect(screen.queryByTestId('guidance-edit-diff')).toBeNull();
  });
});
