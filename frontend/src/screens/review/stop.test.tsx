/**
 * Stopping a video that is being made (contract: POST /api/revisions/{id}/stop).
 *
 * The stage shows a quiet "Stop" while a revision is in progress, "Stopping…"
 * from the press until the server settles the cancel, and "Stopped" with
 * "Continue" (the retry endpoint) once the revision is failed with the plain
 * stop reason. A render failure keeps saying "Render failed" with "Retry".
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { RefObject } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Revision } from '../../api/types';
import { isStoppableRevision, isStoppedRevision, STOPPED_ERROR } from './stop';
import { VideoStage } from './VideoStage';

function makeRevision(overrides: Partial<Revision>): Revision {
  return {
    id: 'r-1',
    candidate_id: 'c-1',
    number: 1,
    parent_ids: [],
    branch: false,
    state: 'rendering',
    progress: 0.68,
    detail: 'rendering scene 3',
    error: null,
    duration_ms: null,
    ready_at: null,
    change_summary: '',
    cause_quote: null,
    approved_at: null,
    poster_url: null,
    title: 'Where memory goes',
    mental_object: {
      summary: '',
      mechanism: '',
      picture: '',
      maps_to: [],
      breaks_at: [],
      viewer_can_predict: [],
    },
    video_url: null,
    srt_url: null,
    vtt_url: null,
    script: [],
    scenes: [],
    cues: [],
    claims: [],
    remarks: [],
    voice: { model: '', voice: '' },
    checks: [],
    render_sha256: null,
    ...overrides,
  };
}

function renderStage(revision: Revision): void {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const videoRef: RefObject<HTMLVideoElement | null> = { current: null };
  render(
    <QueryClientProvider client={client}>
      <VideoStage
        revision={revision}
        durationMs={6000}
        timeMs={0}
        playing={false}
        videoRef={videoRef}
        onTimeChange={() => {}}
        onPlayStateChange={() => {}}
      />
    </QueryClientProvider>,
  );
}

type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

function stubFetch(impl: FetchLike) {
  const fetchMock = vi.fn(impl);
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function postedPaths(fetchMock: ReturnType<typeof stubFetch>): string[] {
  return fetchMock.mock.calls
    .filter(([, init]) => (init as RequestInit | undefined)?.method === 'POST')
    .map(([url]) => String(url).replace(/^https?:\/\/[^/]+/, ''));
}

describe('stop state helpers', () => {
  it('knows the states a revision can be stopped in', () => {
    for (const state of ['queued', 'scripting', 'voicing', 'animating', 'rendering', 'checking']) {
      expect(isStoppableRevision({ state })).toBe(true);
    }
    expect(isStoppableRevision({ state: 'ready' })).toBe(false);
    expect(isStoppableRevision({ state: 'failed' })).toBe(false);
  });

  it('tells a stop apart from a render failure', () => {
    expect(isStoppedRevision({ state: 'failed', error: STOPPED_ERROR })).toBe(true);
    expect(isStoppedRevision({ state: 'failed', error: 'sandbox ran out of memory' })).toBe(false);
    expect(isStoppedRevision({ state: 'rendering', error: STOPPED_ERROR })).toBe(false);
    expect(isStoppedRevision({ state: 'failed', error: null })).toBe(false);
  });
});

describe('VideoStage stop', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('offers Stop while rendering and posts the stop job', async () => {
    const fetchMock = stubFetch(
      async () =>
        new Response(JSON.stringify(makeRevision({})), {
          status: 202,
          headers: { 'Content-Type': 'application/json' },
        }),
    );
    renderStage(makeRevision({}));
    const stop = screen.getByTestId('revision-stop');
    expect(stop.textContent).toBe('Stop');

    fireEvent.click(stop);
    await waitFor(() => expect(postedPaths(fetchMock)).toContain('/api/revisions/r-1/stop'));
    // While waiting for the server to settle: disabled "Stopping…".
    expect(screen.getByTestId('revision-stop').textContent).toBe('Stopping…');
    expect((screen.getByTestId('revision-stop') as HTMLButtonElement).disabled).toBe(true);
  });

  it('shows Stopped with Continue after the owner stopped it', () => {
    stubFetch(async () => new Response('{}', { status: 200 }));
    renderStage(
      makeRevision({
        state: 'failed',
        progress: null,
        detail: 'Stopped. What was finished is kept; you can continue it.',
        error: STOPPED_ERROR,
      }),
    );
    const failed = screen.getByTestId('video-failed');
    expect(failed.textContent).toContain('Stopped');
    expect(failed.textContent).toContain('What was finished is kept');
    expect(failed.textContent).not.toContain('Render failed');
    expect(screen.getByRole('button', { name: 'Continue' })).toBeTruthy();
  });

  it('keeps Render failed with Retry for a real failure', () => {
    stubFetch(async () => new Response('{}', { status: 200 }));
    renderStage(
      makeRevision({
        state: 'failed',
        progress: null,
        detail: '',
        error: 'Render failed: the sandbox ran out of memory at scene 2.',
      }),
    );
    const failed = screen.getByTestId('video-failed');
    expect(failed.textContent).toContain('Render failed');
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull();
  });

  it('Continue posts the retry job', async () => {
    const fetchMock = stubFetch(
      async () =>
        new Response(JSON.stringify(makeRevision({ state: 'failed', error: STOPPED_ERROR })), {
          status: 202,
          headers: { 'Content-Type': 'application/json' },
        }),
    );
    renderStage(
      makeRevision({
        state: 'failed',
        progress: null,
        detail: 'Stopped. What was finished is kept; you can continue it.',
        error: STOPPED_ERROR,
      }),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await waitFor(() => expect(postedPaths(fetchMock)).toContain('/api/revisions/r-1/retry'));
  });
});
