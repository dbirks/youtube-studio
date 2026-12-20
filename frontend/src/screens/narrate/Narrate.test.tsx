import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Narration, ProjectResponse, Revision } from '../../api/types';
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

/* The teleprompter re-centres the current line on a scroller resize
   (small-ui-left item 1): without the resize pass the line drifts off
   centre once the window changes size. jsdom has no layout and no
   ResizeObserver, so the scroller's metrics are stubbed and the observer
   callback is fired by hand. */
describe('NarrateScreen teleprompter resize', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  function jsonResponse(body: unknown): Response {
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  it('re-centres the current line when the scroller changes size', async () => {
    const project = {
      project: {
        id: 'p1',
        slug: 'shelf',
        title: 'Growing shelf',
        goal: '',
        state: 'active',
        status_line: '',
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
          idea: '',
          position: 0,
          latest_ready_revision_id: 'r1',
          revisions: [{ id: 'r1', number: 1 }],
        },
      ],
      tasks: [],
      cards: [],
      messages: [],
      research: [],
    } as unknown as ProjectResponse;
    const revision = {
      id: 'r1',
      candidate_id: 'c1',
      number: 1,
      parent_ids: [],
      branch: false,
      state: 'ready',
      progress: null,
      detail: '',
      error: null,
      duration_ms: 30_000,
      ready_at: '2026-12-16T17:00:00Z',
      change_summary: '',
      cause_quote: null,
      approved_at: null,
      poster_url: null,
      title: 'Growing shelf',
      mental_object: {
        summary: '',
        mechanism: '',
        picture: '',
        maps_to: [],
        breaks_at: [],
        viewer_can_predict: [],
      },
      video_url: '/api/media/sample.webm',
      srt_url: null,
      vtt_url: null,
      script: [],
      scenes: [],
      cues: [],
      claims: [],
      remarks: [],
      voice: { model: 'kokoro', voice: 'af_heart' },
      checks: [],
      render_sha256: null,
    } as unknown as Revision;
    const narration: Narration = {
      revision_id: 'r1',
      segments: [1, 2, 3].map((index) => ({
        segment_id: `s${index}`,
        text: `Line number ${index} of the script.`,
        start_ms: (index - 1) * 10_000,
        end_ms: index * 10_000,
        takes: [],
        chosen_take_id: null,
      })),
      ready: false,
      missing: 3,
      result_revision_id: null,
    };

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/narration')) return jsonResponse(narration);
      if (url.includes('/projects/')) return jsonResponse(project);
      if (url.includes('/revisions/')) return jsonResponse(revision);
      return jsonResponse({});
    });

    const observers: Array<{ callback: () => void }> = [];
    class MockResizeObserver {
      constructor(callback: () => void) {
        observers.push({ callback });
      }
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    }
    vi.stubGlobal('ResizeObserver', MockResizeObserver);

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

    const lines = await screen.findAllByTestId('narrate-line');
    expect(lines).toHaveLength(3);
    // The scroller is observed, so a size change re-centres the line.
    expect(observers.length).toBeGreaterThan(0);

    const prompter = screen.getByTestId('narrate-prompter');
    const rect = (top: number, height: number): DOMRect =>
      ({
        top,
        bottom: top + height,
        left: 0,
        right: 800,
        width: 800,
        height,
        x: 0,
        y: top,
        toJSON: () => ({}),
      }) as DOMRect;
    Object.defineProperty(prompter, 'clientHeight', { value: 400, configurable: true });
    Object.defineProperty(prompter, 'scrollHeight', { value: 1200, configurable: true });
    prompter.scrollTop = 0;
    vi.spyOn(prompter, 'getBoundingClientRect').mockReturnValue(rect(100, 400));
    // The current line is the first one without a take (index 0).
    const currentLine = lines[0] as HTMLElement;
    vi.spyOn(currentLine, 'getBoundingClientRect').mockReturnValue(rect(900, 60));

    // A resize: the observer fires and the current line (index 0 here,
    // the first line without a take) lands back in the middle.
    for (const observer of observers) observer.callback();

    // desired = 0 + (900 - 100) - (400/2 - 60/2) = 630, within maxScroll 800.
    expect(prompter.scrollTop).toBe(630);
    // And the scroll is instant, never smooth.
    expect(prompter.style.scrollBehavior).toBe('');
  });
});
