export type { PublishFixtureState } from './publishStates';

/**
 * Fixture data for the publish/publishing/settings specs, shaped exactly
 * like docs/contracts/app.md. Mock data, labelled in the e2e report only.
 *
 * One project (p1) with one ready revision (r3). Publish page fixtures per
 * state; settings sections with backend-shaped defaults; guidance with a
 * current version, pending proposals and older versions; a publishing list.
 */

import type { Project, ShellResponse } from '../../src/api/types';

export const PROJECT_ID = 'p1';
export const REVISION_ID = 'r3';
export const NOW = '2026-12-16T17:20:00Z';

export type SettingsFixtureState = 'ok' | 'down' | 'error';
export type PublishingFixtureState = 'ok' | 'empty' | 'down' | 'error';

export const project: Project = {
  id: PROJECT_ID,
  slug: 'kv-cache-growth',
  title: 'KV cache growth',
  goal: 'Explain why the KV cache only grows during a request.',
  state: 'producing',
  status_line: '3 candidates finished 12 min ago.',
  needs_you: true,
  updated_at: NOW,
  suggested_revision_id: REVISION_ID,
  suggestion: 'Start with “Growing shelf”, the one I’d watch first.',
};

export function shellResponse(): ShellResponse {
  return { badge: 2, active_projects: [project], running_tasks: 1 };
}

export function projectResponse(suggestedRevisionId: string | null = REVISION_ID): unknown {
  return {
    project: { ...project, suggested_revision_id: suggestedRevisionId },
    candidates: [],
    tasks: [],
    cards: [],
    messages: [],
    research: [],
  };
}

/** Deterministic digest so tests can predict what Approve must send. */
export function computeDigest(fields: unknown): string {
  const text = JSON.stringify(fields);
  let hash = 5381;
  for (let i = 0; i < text.length; i += 1) {
    hash = (hash * 33) ^ text.charCodeAt(i);
  }
  return `d${(hash >>> 0).toString(16)}`;
}

/* ---------- Publishing list ---------- */

export function publishingResponse(state: PublishingFixtureState): unknown {
  if (state === 'empty') return { items: [] };
  return {
    items: [
      {
        revision_id: 'r3',
        project_id: 'p1',
        title: 'Growing shelf · rev 3',
        poster_url: '/api/media/poster-c-1',
        state: 'uploading',
        youtube_url: null,
        at: '2026-12-16T17:10:00Z',
      },
      {
        revision_id: 'r2',
        project_id: 'p1',
        title: 'Growing shelf · rev 2',
        poster_url: '/api/media/poster-c-2',
        state: 'published',
        youtube_url: 'https://youtube.com/watch?v=done01',
        at: '2026-12-14T09:00:00Z',
      },
      {
        revision_id: 'r1',
        project_id: 'p2',
        title: 'First look · draft',
        poster_url: null,
        state: 'draft',
        youtube_url: null,
        at: '2026-12-12T08:00:00Z',
      },
    ],
  };
}
