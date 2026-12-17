/**
 * Route fixtures for the compare/versions/library specs, shaped like
 * docs/contracts/app.md. One mockApiB(page, {state}) intercepts every
 * request; no backend runs. Restore and combine mutate an in-memory store
 * so the screens see the new revision on refetch, exactly like the server.
 */

import type { Page, Route } from '@playwright/test';
import type { RevisionSummary } from '../../src/api/types';
import type { FixtureState } from './data';
import * as data from './data';
import { ensurePostersB, ensureSampleVideoB, fulfillMediaB } from './media';

export interface MockOptionsB {
  state?: FixtureState;
  /** Delay /api/library responses (ms): drives debounce/cancel checks. */
  libraryDelayMs?: number;
  /** This query value gets a 20 s delay: it stays in flight long enough to
   *  observe the client cancelling it when the next query starts. */
  librarySlowQuery?: string;
  /** Delay /api/projects responses (ms): drives the loading screenshot. */
  projectDelayMs?: number;
  /** Answer /api/library with a 400: drives the request-error state. */
  libraryError?: boolean;
}

/** Request records the specs assert on (counts, exact URLs, payloads). */
export interface FixtureRequestsB {
  library: string[];
  /** Library responses that failed to fulfill: the client cancelled them. */
  libraryAborted: number;
  combine: { visuals: string; script: string }[];
  restore: { revisionId: string; as: string }[];
}

const sleep = (ms: number): Promise<void> =>
  new Promise((resolveSleep) => setTimeout(resolveSleep, ms));

function json(route: Route, body: unknown, status = 200): Promise<void> {
  return route.fulfill({
    status,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

function error(route: Route, code: string, message: string, status: number): Promise<void> {
  return json(route, { error: { code, message } }, status);
}

function maxNumber(revisions: RevisionSummary[]): number {
  return revisions.length === 0 ? 0 : Math.max(...revisions.map((revision) => revision.number));
}

export async function mockApiB(page: Page, options: MockOptionsB = {}): Promise<FixtureRequestsB> {
  const state = options.state ?? 'ready';
  const requests: FixtureRequestsB = {
    library: [],
    libraryAborted: 0,
    combine: [],
    restore: [],
  };
  const videoBuffer = ensureSampleVideoB();
  const posterBuffers = ensurePostersB();

  // Mutable store: restore/combine add revisions so refetches show them.
  const storeState: FixtureState =
    state === 'few' ? 'few' : state === 'no-revisions' ? 'no-revisions' : 'ready';
  const store = structuredClone(data.projectResponse(storeState));

  const newRevision = (
    candidateId: string,
    detail: string,
    changeSummary: string,
    parentIds: string[],
    branch: boolean,
  ): RevisionSummary => ({
    id: `r-new-${String(candidateId)}-${String(
      maxNumber(store.candidates.find((item) => item.id === candidateId)?.revisions ?? []) + 1,
    )}`,
    candidate_id: candidateId,
    number:
      maxNumber(store.candidates.find((item) => item.id === candidateId)?.revisions ?? []) + 1,
    parent_ids: parentIds,
    branch,
    state: 'queued',
    progress: 0,
    detail,
    error: null,
    duration_ms: null,
    ready_at: null,
    change_summary: changeSummary,
    cause_quote: null,
    approved_at: null,
    poster_url: null,
  });

  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();

    if (state === 'down') {
      await error(route, 'internal', 'The studio server is down.', 500);
      return;
    }

    if (path === '/api/shell') {
      await json(route, data.shellResponse(state));
      return;
    }
    if (path === '/api/events') {
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' },
        body: ': ok\n\n',
      });
      return;
    }

    const projectMatch = /^\/api\/projects\/([^/]+)$/.exec(path);
    if (projectMatch !== null && method === 'GET') {
      if (options.projectDelayMs !== undefined && options.projectDelayMs > 0) {
        await sleep(options.projectDelayMs);
      }
      await json(route, store);
      return;
    }

    const combineMatch = /^\/api\/projects\/([^/]+)\/combine$/.exec(path);
    if (combineMatch !== null && method === 'POST') {
      const body = (request.postDataJSON() ?? {}) as {
        visuals_revision_id?: string;
        script_revision_id?: string;
      };
      const visuals = body.visuals_revision_id ?? '';
      const script = body.script_revision_id ?? '';
      requests.combine.push({ visuals, script });
      if (state === 'combine-fail') {
        await error(
          route,
          'combine_failed',
          'The director could not start the combined revision.',
          409,
        );
        return;
      }
      const candidate =
        store.candidates.find((item) =>
          item.revisions.some((revision) => revision.id === visuals),
        ) ?? store.candidates[0];
      const candidateId = candidate?.id ?? 'c1';
      const summary = newRevision(
        candidateId,
        'Queued: combining visuals and script.',
        `Visuals from ${visuals}, explanation and script from ${script}.`,
        [visuals, script],
        false,
      );
      candidate?.revisions.push(summary);
      await json(route, summary, 202);
      return;
    }

    const restoreMatch = /^\/api\/revisions\/([^/]+)\/restore$/.exec(path);
    if (restoreMatch !== null && method === 'POST') {
      const revisionId = restoreMatch[1] ?? '';
      const body = (request.postDataJSON() ?? {}) as { as?: string };
      const as = body.as === 'branch' ? 'branch' : 'revision';
      requests.restore.push({ revisionId, as });
      const source = store.candidates
        .flatMap((item) => item.revisions)
        .find((revision) => revision.id === revisionId);
      const candidate = store.candidates.find((item) => item.id === source?.candidate_id);
      if (source === undefined || candidate === undefined) {
        await error(route, 'not_found', 'No such revision.', 404);
        return;
      }
      const summary = newRevision(
        candidate.id,
        'Queued behind current work.',
        as === 'branch'
          ? `Branched from rev ${String(source.number)}.`
          : `Restored from rev ${String(source.number)}.`,
        [revisionId],
        as === 'branch',
      );
      candidate.revisions.push(summary);
      await json(route, summary, 201);
      return;
    }

    const revisionMatch = /^\/api\/revisions\/([^/]+)$/.exec(path);
    if (revisionMatch !== null && method === 'GET') {
      const revisionId = revisionMatch[1] ?? '';
      const revision = data.revisionFor(revisionId);
      if (revision === null) {
        await error(route, 'not_found', 'No such revision.', 404);
        return;
      }
      await json(route, revision);
      return;
    }

    if (path === '/api/library') {
      if (options.libraryError === true) {
        await error(route, 'bad_request', 'The search request was rejected.', 400);
        return;
      }
      const q = url.searchParams.get('q') ?? '';
      const filter = url.searchParams.get('filter') ?? 'all';
      requests.library.push(request.url());
      const delay = options.librarySlowQuery === q ? 20_000 : (options.libraryDelayMs ?? 0);
      if (delay > 0) {
        await sleep(delay);
      }
      // The client may have cancelled this request (debounce + abort) while
      // the delay ran; fulfilling a dead route is a no-op we must not throw.
      try {
        if (state === 'library-empty') {
          await json(route, { projects: [], hits: [], playlists: [] });
          return;
        }
        await json(route, data.libraryFor(q, filter));
      } catch {
        // Aborted by the client (debounce + react-query signal); the newer
        // request answers instead.
        requests.libraryAborted += 1;
      }
      return;
    }

    if (path === '/api/media/sample-b-6s.webm') {
      await fulfillMediaB(route, videoBuffer, 'video/webm');
      return;
    }
    const posterMatch = /^\/api\/media\/poster-b-(\d)\.png$/.exec(path);
    if (posterMatch !== null) {
      const index = Math.min(posterBuffers.length - 1, Math.max(0, Number(posterMatch[1]) - 1));
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'image/png' },
        body: posterBuffers[index],
      });
      return;
    }

    await error(route, 'not_found', `No fixture for ${path}.`, 404);
  });

  return requests;
}
