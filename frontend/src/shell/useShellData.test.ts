/**
 * The sidebar's one-line project state (review-truth item 1): the count the
 * owner reads must count watchable videos, not every revision that ever
 * failed — a candidate whose newest revision the owner stopped while an
 * older revision of it is ready is a ready video.
 */

import { renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Candidate, ProjectResponse, ShellResponse } from '../api/types';
import { countVideos, useShellData, videoCountLine } from './useShellData';

const PROJECT_ID = 'p1';

function revision(
  number: number,
  state: Candidate['revisions'][number]['state'],
): Candidate['revisions'][number] {
  return {
    id: `r${number}`,
    candidate_id: 'c1',
    number,
    parent_ids: [],
    branch: false,
    state,
    progress: null,
    detail: '',
    error: null,
    duration_ms: null,
    poster_url: null,
    ready_at: null,
    change_summary: '',
    cause_quote: null,
    approved_at: null,
    stuck_queued: false,
  };
}

function candidate(overrides: Partial<Candidate>): Candidate {
  return {
    id: 'c1',
    project_id: PROJECT_ID,
    title: 'A video',
    idea: '',
    position: 1,
    latest_ready_revision_id: null,
    revisions: [],
    ...overrides,
  };
}

describe('countVideos', () => {
  it('counts a video as ready while any of its revisions is ready', () => {
    // The live case (review-truth item 1): the owner stopped the two newest
    // revisions of a candidate whose first revision is ready and watchable.
    const candidates = [
      candidate({
        latest_ready_revision_id: 'r1',
        revisions: [revision(3, 'failed'), revision(2, 'failed'), revision(1, 'ready')],
      }),
    ];
    expect(countVideos(candidates)).toEqual({ ready: 1, failed: 0, inProgress: 0 });
  });

  it('counts a candidate with nothing ready by its newest revision', () => {
    // No latest-ready pointer: the newest revision decides the state.
    const candidates = [
      candidate({ revisions: [revision(2, 'failed'), revision(1, 'queued')] }),
      candidate({ id: 'c2', revisions: [revision(1, 'rendering')] }),
      candidate({ id: 'c3', revisions: [revision(1, 'queued')] }),
    ];
    expect(countVideos(candidates)).toEqual({ ready: 0, failed: 1, inProgress: 2 });
  });

  it('ignores candidates without any revision', () => {
    expect(countVideos([candidate({})])).toEqual({ ready: 0, failed: 0, inProgress: 0 });
    expect(countVideos(undefined)).toEqual({ ready: 0, failed: 0, inProgress: 0 });
  });
});

describe('videoCountLine', () => {
  it("says the count in the backend's plain voice", () => {
    expect(videoCountLine({ ready: 8, failed: 0, inProgress: 0 })).toBe('8 videos ready');
    expect(videoCountLine({ ready: 1, failed: 0, inProgress: 0 })).toBe('1 video ready');
    expect(videoCountLine({ ready: 7, failed: 1, inProgress: 0 })).toBe('7 videos ready, 1 failed');
    expect(videoCountLine({ ready: 0, failed: 2, inProgress: 0 })).toBe(
      'No videos ready, 2 failed',
    );
    expect(videoCountLine({ ready: 5, failed: 1, inProgress: 2 })).toBe(
      '5 videos ready, 1 failed, 2 in progress',
    );
    expect(videoCountLine({ ready: 0, failed: 0, inProgress: 3 })).toBe(
      'No videos ready, 3 in progress',
    );
    expect(videoCountLine({ ready: 0, failed: 0, inProgress: 0 })).toBeNull();
  });
});

type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

function stubFetch(impl: FetchLike) {
  const fetchMock = vi.fn(impl);
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function shellResponse(projects: ShellResponse['active_projects']): ShellResponse {
  return { badge: 0, active_projects: projects, running_tasks: 0, activity: [] };
}

function projectResponse(candidates: Candidate[]): ProjectResponse {
  return {
    project: {
      id: PROJECT_ID,
      slug: 'a-project',
      title: 'A project',
      goal: '',
      state: 'ready',
      status_line: '7 videos ready, 1 failed',
      needs_you: false,
      updated_at: '2026-12-19T19:03:32.878Z',
      suggested_revision_id: null,
      suggestion: null,
    },
    candidates,
    tasks: [],
    cards: [],
    messages: [],
    research: [],
  };
}

describe('useShellData sidebar count', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("replaces the stored count with the owner's count from the project rows", async () => {
    const shellProject = {
      id: PROJECT_ID,
      slug: 'a-project',
      title: 'A project',
      goal: '',
      state: 'ready' as const,
      status_line: '7 videos ready, 1 failed',
      needs_you: false,
      updated_at: '2026-12-19T19:03:32.878Z',
      suggested_revision_id: null,
      suggestion: null,
    };
    stubFetch(async (input) => {
      const url = String(input);
      if (url.endsWith('/api/shell')) {
        return jsonResponse(shellResponse([shellProject]));
      }
      if (url.endsWith(`/api/projects/${PROJECT_ID}`)) {
        return jsonResponse(
          projectResponse([
            candidate({
              latest_ready_revision_id: 'r1',
              revisions: [revision(3, 'failed'), revision(2, 'failed'), revision(1, 'ready')],
            }),
            candidate({
              id: 'c2',
              latest_ready_revision_id: 'r9',
              revisions: [revision(1, 'ready')],
            }),
          ]),
        );
      }
      throw new Error(`unexpected fetch ${url}`);
    });
    const { result } = renderHook(() => useShellData());
    // Until the count arrives the stored line stands.
    await waitFor(() => {
      expect(result.current.activeProjects).toHaveLength(1);
    });
    await waitFor(() => {
      expect(result.current.activeProjects[0]?.state).toBe('2 videos ready');
    });
  });

  it('keeps the stored line when the project detail cannot be read', async () => {
    const shellProject = {
      id: PROJECT_ID,
      slug: 'a-project',
      title: 'A project',
      goal: '',
      state: 'ready' as const,
      status_line: '3 candidates finished 12 min ago.',
      needs_you: false,
      updated_at: '2026-12-19T19:03:32.878Z',
      suggested_revision_id: null,
      suggestion: null,
    };
    stubFetch(async (input) => {
      const url = String(input);
      if (url.endsWith('/api/shell')) return jsonResponse(shellResponse([shellProject]));
      return jsonResponse({ error: { code: 'not_found', message: 'No such project.' } }, 404);
    });
    const { result } = renderHook(() => useShellData());
    await waitFor(() => {
      expect(result.current.activeProjects[0]?.state).toBe('3 candidates finished 12 min ago.');
    });
    // Give the failing detail fetch a chance to land: the line must not move.
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(result.current.activeProjects[0]?.state).toBe('3 candidates finished 12 min ago.');
  });
});
