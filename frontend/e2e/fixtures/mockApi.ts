/**
 * Route fixtures for the whole /api surface, shaped like docs/contracts/app.md.
 * One mockApi(page, {state}) intercepts every request; no backend runs.
 */

import type { Page, Route } from '@playwright/test';
import type { Revision } from '../../src/api/types';
import { voicesResponse } from '../fixtures-c/settingsData';
import * as data from './data';
import { ensurePosters, ensureSampleVideo, fulfillMedia } from './video';

export type FixtureState = 'ready' | 'partial' | 'failed' | 'empty' | 'down';

export interface MockOptions {
  state?: FixtureState;
  /** Card ids whose actions answer 409 stale_card. */
  staleCardIds?: string[];
}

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

/** A short silent WAV (0.2 s, 8 kHz mono) standing in for stored audio. */
function tinyWav(): Uint8Array {
  const sampleRate = 8000;
  const samples = (sampleRate * 0.2) | 0;
  const dataBytes = samples * 2;
  const bytes = new Uint8Array(44 + dataBytes);
  const view = new DataView(bytes.buffer);
  const ascii = (offset: number, text: string): void => {
    for (let i = 0; i < text.length; i += 1) bytes[offset + i] = text.charCodeAt(i);
  };
  ascii(0, 'RIFF');
  view.setUint32(4, 36 + dataBytes, true);
  ascii(8, 'WAVE');
  ascii(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  ascii(36, 'data');
  view.setUint32(40, dataBytes, true);
  return bytes; // silence: the data section stays zero
}

export async function mockApi(page: Page, options: MockOptions = {}): Promise<void> {
  const state = options.state ?? 'ready';
  const staleCardIds = new Set(options.staleCardIds ?? []);
  const retriedRevisionIds = new Set<string>();
  const videoBuffer = ensureSampleVideo();
  const posterBuffers = ensurePosters();

  /* A retried revision reports itself ready again (the fixture time scale). */
  const retriedRevision = (revisionId: string): Revision => {
    const base = data.revisionFor(revisionId) ?? data.revisionReady;
    return {
      ...base,
      id: revisionId,
      state: 'ready',
      progress: null,
      detail: '',
      error: null,
      duration_ms: base.duration_ms ?? 6000,
      video_url: '/api/media/sample.webm',
      poster_url: '/api/media/poster-1.png',
      vtt_url: '/api/media/captions.vtt',
    };
  };

  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;

    if (state === 'down') {
      await error(route, 'internal', 'The studio server is down.', 500);
      return;
    }

    if (path === '/api/shell') {
      if (state === 'empty') {
        // Truly empty: no active project, nothing running (visual review 11).
        await json(route, data.shellResponse(0, 0, []));
        return;
      }
      const running = state === 'ready' ? 2 : 3;
      await json(route, data.shellResponse(running, 2));
      return;
    }
    if (path === '/api/home') {
      await json(route, data.homeResponse(state));
      return;
    }
    if (path === '/api/messages') {
      if (state === 'empty') {
        await json(route, { messages: [], has_more: false });
        return;
      }
      // The backend returns messages newest first (contract); the fixture
      // list is oldest first.
      await json(route, { messages: [...data.messages].reverse(), has_more: false });
      return;
    }
    if (path === '/api/captures') {
      // The capture screen lists interrupted captures on mount; none here.
      await json(route, { captures: [] });
      return;
    }
    const captureAudioMatch = /^\/api\/captures\/([^/]+)\/audio$/.exec(path);
    if (captureAudioMatch !== null) {
      // A short silent WAV stands in for a stored voice-note recording.
      const wav = tinyWav();
      const body = Buffer.alloc(wav.length);
      body.set(wav);
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'audio/wav' },
        body,
      });
      return;
    }
    if (path === '/api/library') {
      // GET /api/library?q=&filter= (contract): one project card, no hits.
      await json(route, {
        projects: [
          {
            id: data.PROJECT_ID,
            title: data.project.title,
            meta: '3 candidates · 3 revisions',
            poster_url: '/api/media/poster-1.png',
            action_label: 'Review',
            action_href: `/projects/${data.PROJECT_ID}/review`,
          },
        ],
        hits: [],
      });
      return;
    }
    if (/^\/api\/projects\/[^/]+$/.test(path)) {
      await json(route, data.projectResponse(state));
      return;
    }
    if (path.startsWith('/api/revisions/')) {
      const rest = path.slice('/api/revisions/'.length);
      const revisionId = rest.split('/')[0] ?? '';
      if (rest.endsWith('/retry')) {
        // POST /api/revisions/{id}/retry (contract): 202 RevisionSummary;
        // the client refetches the full record, which now reports ready.
        retriedRevisionIds.add(revisionId);
        await json(route, retriedRevision(revisionId));
        return;
      }
      const revision = retriedRevisionIds.has(revisionId)
        ? retriedRevision(revisionId)
        : data.revisionFor(revisionId);
      if (revision === null) {
        await error(route, 'not_found', 'No such revision.', 404);
        return;
      }
      await json(route, revision);
      return;
    }
    if (path === '/api/media/sample.webm') {
      await fulfillMedia(route, videoBuffer, 'video/webm');
      return;
    }
    if (path === '/api/media/captions.vtt') {
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/vtt' },
        body: data.CAPTION_VTT,
      });
      return;
    }
    const posterMatch = /^\/api\/media\/poster-(\d)\.png$/.exec(path);
    if (posterMatch !== null) {
      const index = Math.min(posterBuffers.length - 1, Math.max(0, Number(posterMatch[1]) - 1));
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'image/png' },
        body: posterBuffers[index],
      });
      return;
    }
    if (path === '/api/events') {
      // A valid but empty stream; the client reconnects with ?after=seq.
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' },
        body: ': ok\n\n',
      });
      return;
    }
    const actionMatch = /^\/api\/cards\/([^/]+)\/actions$/.exec(path);
    if (actionMatch !== null) {
      const cardId = actionMatch[1] ?? '';
      if (staleCardIds.has(cardId)) {
        await error(route, 'stale_card', 'This card has moved on.', 409);
        return;
      }
      const card =
        [data.questionCard, data.ideaCard, data.invalidCard].find((c) => c.id === cardId) ??
        data.questionCard;
      await json(route, { ...card, state: 'answered' });
      return;
    }
    const taskMatch = /^\/api\/tasks\/([^/]+)\/(stop|retry)$/.exec(path);
    if (taskMatch !== null) {
      const task = data.tasks.find((t) => t.id === taskMatch[1]);
      await json(route, task ?? data.tasks[0]);
      return;
    }

    // Settings sections (contract: GET /api/settings/{section}; secrets only
    // ever appear as { configured: boolean }). The shapes mirror the backend
    // defaults so the built settings screen renders without a 404.
    const settingsMatch = /^\/api\/settings\/([^/]+)$/.exec(path);
    if (settingsMatch !== null) {
      const section = settingsMatch[1] ?? '';
      const sectionData: Record<string, Record<string, unknown>> = {
        voices: {
          default_model: 'kokoro-82m',
          default_voice: 'af_heart',
          sample_rate: 24000,
          pause_s: 0.35,
          glossary: {},
        },
        models: {
          inference_base_url: '',
          asr_model: 'whisper-large-v3',
          asr_word_model: 'fast-cli',
        },
        proactive: { enabled: false, cadence_minutes: 60, max_ideas_per_day: 3 },
        limits: {
          max_concurrent_tasks: 3,
          max_depth: 2,
          silence_warning_s: 8,
          silence_autopause_s: 30,
          max_chunk_bytes: 26214400,
        },
        channel: {
          channel_id: '',
          channel_title: '',
          default_visibility: 'private',
          description_footer: '',
          default_playlists: [],
        },
      };
      const sectionSecrets: Record<string, Record<string, { configured: boolean }>> = {
        models: { inference_api_key: { configured: false } },
        channel: { youtube_oauth_token: { configured: false } },
      };
      await json(route, {
        section,
        data: sectionData[section] ?? {},
        secrets: sectionSecrets[section] ?? {},
        updated_at: '2026-12-16T17:00:00Z',
      });
      return;
    }
    if (path === '/api/voices' && route.request().method() === 'GET') {
      await json(route, voicesResponse());
      return;
    }
    if (path === '/api/guidance') {
      await json(route, { current: null, versions: [], proposals: [] });
      return;
    }

    await error(route, 'not_found', `No fixture for ${path}.`, 404);
  });
}
