/**
 * Route fixtures for the publish/publishing/settings specs, shaped like
 * docs/contracts/app.md. One mockApiC(page, {state}) intercepts every
 * request; no backend runs. PUT fields, approve, resume and the settings/
 * guidance handlers mutate in-memory stores so the screens see the new
 * state on refetch, exactly like the server: a PUT that changes fields
 * clears the approval and recomputes the digest; approve with a stale
 * digest answers 409 intent_changed. Settings/guidance handlers live in
 * settingsGuidanceRoutes.ts; helpers in routeUtils.ts.
 */

import type { Page, Route } from '@playwright/test';
import type { PublishFields } from '../../src/screens/publish/types';
import {
  computeDigest,
  type PublishingFixtureState,
  projectResponse,
  publishingResponse,
  REVISION_ID,
  shellResponse,
} from './data';
import {
  ensurePostersC,
  ensureSampleToneC,
  ensureSampleVideoC,
  ensureSampleVoiceWavC,
  fulfillMediaC,
} from './media';
import { handlePublishRoutes } from './publishRoutes';
import { type PublishFixtureState, publishPage } from './publishStates';
import { error, json } from './routeUtils';
import { settingResponse, voicesResponse } from './settingsData';
import { handleSettingsAndGuidance, initialGuidanceBox } from './settingsGuidanceRoutes';

export interface MockOptionsC {
  publishState?: PublishFixtureState;
  /** The first approve answers 409 intent_changed. */
  approveConflict?: boolean;
  /** Delay the publish GET (ms): drives the loading state. */
  publishDelayMs?: number;
  /** Delay the PUT fields response (ms): drives the saving state. */
  saveDelayMs?: number;
  /** Delay the approve response (ms): drives double-click checks. */
  approveDelayMs?: number;
  settingsState?: 'ok' | 'down' | 'error';
  guidanceState?: 'ok' | 'down' | 'error';
  /** The voices endpoint: 'down' answers 503 inference_unreachable. */
  voicesState?: 'ok' | 'down' | 'error';
  /** Voice samples answer 500: drives the per-voice error state. */
  voicesSampleError?: boolean;
  publishingState?: PublishingFixtureState;
  /**
   * When true, POST /api/mock/fire-publish-event mutates the publish page
   * server-side (new title, new digest) and delivers a publish.updated
   * event on the next /api/events connection — a server change that is not
   * the owner's own edit.
   */
  serverPageChange?: boolean;
  /** The first N field-save PUTs answer 500: drives the failed-save state. */
  saveFailCount?: number;
  /** The project has no suggested revision: drives the empty state. */
  projectNoSuggestion?: boolean;
  /** The publish GET answers 400: drives the request-error state. */
  publishError?: boolean;
  /** The publish GET answers 500: drives the endpoint-down state. */
  publishDown?: boolean;
}

/** Request records the specs assert on (counts, exact payloads). */
export interface FixtureRequestsC {
  approve: string[];
  put: PublishFields[];
  resume: number;
  guidance: { id: string; action: string }[];
  settingsPut: { section: string; data: Record<string, unknown> }[];
  voiceDefault: { model: string; voice: string }[];
}

export async function mockApiC(page: Page, options: MockOptionsC = {}): Promise<FixtureRequestsC> {
  const requests: FixtureRequestsC = {
    approve: [],
    put: [],
    resume: 0,
    guidance: [],
    settingsPut: [],
    voiceDefault: [],
  };
  const video = ensureSampleVideoC();
  const posters = ensurePostersC();
  const tone = ensureSampleToneC();
  const voiceWav = ensureSampleVoiceWavC();

  // Mutable publish store: PUT/approve/resume mutate it like the server.
  const publishBox = { current: publishPage(options.publishState ?? 'ready') };
  const conflict = { used: false };
  const settingsStore = new Map<string, unknown>();
  const guidanceBox = initialGuidanceBox();
  // Mutable voice list: POST /api/voices/default moves the marked default.
  const voicesBox = { current: voicesResponse() };
  // Set by the fire endpoint; delivered on the next /api/events connection.
  const pendingEvent = { ready: false };
  let saveFailuresLeft = options.saveFailCount ?? 0;

  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();

    if (path === '/api/shell') {
      await json(route, shellResponse());
      return;
    }
    if (path === '/api/events') {
      if (pendingEvent.ready) {
        pendingEvent.ready = false;
        await route.fulfill({
          status: 200,
          headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' },
          body: 'data: {"type":"CUSTOM","name":"publish.updated","value":{"seq":900,"project_id":"p1"}}\n\n',
        });
        return;
      }
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' },
        body: ': ok\n\n',
      });
      return;
    }

    if (path === '/api/mock/fire-publish-event' && method === 'POST') {
      if (options.serverPageChange === true) {
        const store = publishBox.current;
        const fields = { ...store.fields, title: `${store.fields.title} (server edit)` };
        publishBox.current = {
          ...store,
          fields,
          intent_digest: computeDigest(fields),
          final_description: `${fields.description}\n\n— Growing shelf, explained simply —`,
        };
        pendingEvent.ready = true;
      }
      await json(route, { ok: true });
      return;
    }

    if (path.startsWith('/api/media/')) {
      await handleMedia(route, path, video, posters, tone);
      return;
    }

    if (path === '/api/voices' && method === 'GET') {
      if (options.voicesState === 'down') {
        await error(
          route,
          'inference_unreachable',
          'The inference server could not be reached, so the voice list and samples are not available right now.',
          503,
        );
        return;
      }
      if (options.voicesState === 'error') {
        await error(route, 'bad_request', 'The voice list could not be read.', 400);
        return;
      }
      await json(route, voicesBox.current);
      return;
    }

    if (path === '/api/voices/sample' && method === 'GET') {
      if (options.voicesSampleError === true) {
        await error(route, 'sample_failed', 'The sample could not be made.', 500);
        return;
      }
      await fulfillMediaC(route, voiceWav, 'audio/wav');
      return;
    }

    if (path === '/api/voices/default' && method === 'POST') {
      const body = (request.postDataJSON() ?? {}) as { model?: string; voice?: string };
      const model = body.model ?? '';
      const voice = body.voice ?? '';
      requests.voiceDefault.push({ model, voice });
      voicesBox.current = voicesResponse(model, voice);
      const storedVoices = (settingsStore.get('voices') ?? settingResponse('voices')) as {
        data: Record<string, unknown>;
      };
      settingsStore.set('voices', {
        ...storedVoices,
        data: { ...storedVoices.data, default_model: model, default_voice: voice },
        updated_at: '2026-12-16T18:00:00Z',
      });
      await json(route, settingsStore.get('voices'));
      return;
    }

    if (/^\/api\/projects\/[^/]+$/.test(path) && method === 'GET') {
      await json(route, projectResponse(options.projectNoSuggestion === true ? null : REVISION_ID));
      return;
    }

    if (
      await handlePublishRoutes(
        route,
        request,
        path,
        method,
        options,
        requests,
        publishBox,
        conflict,
        () => {
          if (saveFailuresLeft > 0) {
            saveFailuresLeft -= 1;
            return true;
          }
          return false;
        },
      )
    ) {
      return;
    }

    if (path === '/api/publishing' && method === 'GET') {
      const state = options.publishingState ?? 'ok';
      if (state === 'down') {
        await error(route, 'internal', 'The studio server is down.', 500);
        return;
      }
      if (state === 'error') {
        await error(route, 'bad_request', 'The list could not be read.', 400);
        return;
      }
      await json(route, publishingResponse(state));
      return;
    }

    if (
      await handleSettingsAndGuidance(
        { options, requests, settingsStore, guidanceBox },
        route,
        request,
        path,
        method,
      )
    ) {
      return;
    }

    await error(route, 'not_found', `No fixture for ${method} ${path}.`, 404);
  });

  return requests;
}

async function handleMedia(
  route: Route,
  path: string,
  video: ReturnType<typeof ensureSampleVideoC>,
  posters: ReturnType<typeof ensurePostersC>,
  tone: ReturnType<typeof ensureSampleToneC>,
): Promise<void> {
  if (path === '/api/media/sample-c') {
    await fulfillMediaC(route, video, 'video/webm');
    return;
  }
  if (path === '/api/media/poster-c-1' || path === '/api/media/poster-c-2') {
    const poster = path === '/api/media/poster-c-1' ? posters[0] : posters[1];
    if (poster !== undefined) {
      await fulfillMediaC(route, poster, 'image/png');
    }
    return;
  }
  if (path.startsWith('/api/media/sample-c-voice')) {
    await fulfillMediaC(route, tone, 'audio/mp4');
    return;
  }
  await route.fulfill({ status: 404, body: 'not found' });
}
