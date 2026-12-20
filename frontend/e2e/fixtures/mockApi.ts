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
  /**
   * How a recorded narration take's word check finishes once the mock's
   * short "checking" window passes (default 'ok'). 'differs' produces two
   * word differences; 'failed' says plainly that the check could not run.
   */
  narrationCheckOutcome?: 'ok' | 'differs' | 'failed';
  /**
   * Takes present when a revision's narration is first fetched, for tests of
   * the display states without recording (they are never overwritten).
   */
  seededTakes?: Array<{
    segment_id: string;
    state: 'ok' | 'differs' | 'failed';
    capture_id?: string;
  }>;
  /**
   * Extra ready candidates appended to the project (the live project grew
   * to 8; the viewport-fit test needs a long candidate list). Each gets one
   * ready revision older than the fixture's newest, so the default
   * selection never moves.
   */
  extraReadyCandidates?: number;
  /** The project answers 404: every project route must say it does not
   * exist instead of "can't reach the server" (ui-review-fit2 item 3). */
  projectNotFound?: boolean;
  /**
   * The suggested revision's poster is missing while the project's older
   * ready revisions have one (seen on the real app, walk-fixes1): the Home
   * card must fall back to the first ready revision that serves a poster
   * instead of showing an empty dark box.
   */
  homePosterGap?: boolean;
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
  /* Stopped revisions: the worker settled the cancel, so the record reports
     the plain stop reason and the finished work is kept. */
  const stoppedRevisionIds = new Set<string>();
  const videoBuffer = ensureSampleVideo();
  const posterBuffers = ensurePosters();

  /* --- Narration state (docs/contracts/app.md "Narration in the owner's
     voice"). Takes start 'checking' and settle into the configured outcome
     after a short window, so the screen's polling and plain words are
     exercised the way the real server's background check exercises them. */
  const narrationCheckOutcome = options.narrationCheckOutcome ?? 'ok';
  interface MockTake {
    id: string;
    capture_id: string;
    segment_id: string;
    state: string;
    heard: string | null;
    differences: Array<{ expected: string | null; heard: string | null }>;
    problem: string | null;
    duration_ms: number | null;
    created_at: string;
    bornMs: number;
  }
  const takesByRevision = new Map<string, MockTake[]>();
  const chosenBySegment = new Map<string, string | null>();
  const resultRevisionByRevision = new Map<string, string>();
  let takeSeq = 0;
  let buildSeq = 0;

  const takeOut = (take: MockTake): Record<string, unknown> => ({
    id: take.id,
    capture_id: take.capture_id,
    media_url: `/api/captures/${take.capture_id}/audio`,
    duration_ms: take.duration_ms,
    created_at: take.created_at,
    state: take.state,
    heard: take.heard,
    differences: take.differences,
    problem: take.problem,
  });

  const DIFFERENCES = [
    { expected: 'one row', heard: 'rows' },
    { expected: 'a value', heard: 'values' },
  ];
  const CHECK_FAILURE =
    'the word check could not finish: speech recognition is not configured on this server';

  /** Seed the configured takes once, the first time a revision is asked. */
  const takesForRevision = (revisionId: string): MockTake[] => {
    const existing = takesByRevision.get(revisionId);
    if (existing !== undefined) return existing;
    const seeded = (options.seededTakes ?? []).map((entry, index) => ({
      id: `take-seed-${index + 1}`,
      capture_id: entry.capture_id ?? `cap-seed-${index + 1}`,
      segment_id: entry.segment_id,
      state: entry.state,
      heard: entry.state === 'ok' ? 'Every token you add, one row.' : null,
      differences: entry.state === 'differs' ? DIFFERENCES : [],
      problem: entry.state === 'failed' ? CHECK_FAILURE : null,
      duration_ms: 4_000,
      created_at: '2026-12-16T17:00:00Z',
      bornMs: 0,
    }));
    takesByRevision.set(revisionId, seeded);
    return seeded;
  };

  const settleTake = (take: MockTake, revision: Revision): void => {
    if (take.state !== 'checking') return;
    if (Date.now() - take.bornMs < 1_200) return;
    const segment = revision.script.find((line) => line.id === take.segment_id);
    if (narrationCheckOutcome === 'differs') {
      take.state = 'differs';
      take.heard = 'Every token you add one rows, each layer keeps a key and a values.';
      take.differences = DIFFERENCES;
    } else if (narrationCheckOutcome === 'failed') {
      take.state = 'failed';
      take.problem = CHECK_FAILURE;
    } else {
      take.state = 'ok';
      take.heard = segment === undefined ? '' : segment.written || segment.spoken;
      take.differences = [];
    }
  };

  const narrationBody = (revisionId: string, revision: Revision): Record<string, unknown> => {
    const takes = takesForRevision(revisionId);
    for (const take of takes) settleTake(take, revision);
    const segments = revision.script.map((line) => {
      const segmentId = line.id;
      const chosen = chosenBySegment.get(`${revisionId}\u0000${segmentId}`) ?? null;
      return {
        segment_id: segmentId,
        text: line.written || line.spoken,
        start_ms: line.start_ms,
        end_ms: line.end_ms,
        takes: takes.filter((take) => take.segment_id === segmentId).map(takeOut),
        chosen_take_id: chosen,
      };
    });
    const missing = segments.filter(
      (segment) => (segment as { chosen_take_id: string | null }).chosen_take_id === null,
    ).length;
    return {
      revision_id: revisionId,
      segments,
      ready: missing === 0,
      missing,
      result_revision_id: resultRevisionByRevision.get(revisionId) ?? null,
    };
  };

  /* --- Capture upload state for the narration recording flow. The capture
     screen e2e runs against a real backend; these fixtures only serve the
     narration screen's record->stop->take path without one. --- */
  interface MockCapture {
    id: string;
    client_id: string;
    kind: string;
    state: string;
    mime_type: string;
    device_label: string | null;
    started_at: string;
    last_activity_at: string;
    finalized_at: string | null;
    next_seq: number;
    saved_through_ms: number;
    missing_seqs: number[];
    interrupted: boolean;
    transcription: null;
    audio_problem: null;
  }
  const captures = new Map<string, MockCapture>();
  let captureSeq = 0;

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

  /* A stopped revision reports the plain reason the contract writes; the
     finished work is kept and retry continues from it. */
  const stoppedRevision = (revisionId: string): Revision => {
    const base = data.revisionFor(revisionId) ?? data.revisionReady;
    return {
      ...base,
      id: revisionId,
      state: 'failed',
      progress: null,
      detail: 'Stopped. What was finished is kept; you can continue it.',
      error: 'Stopped by owner',
      duration_ms: null,
      ready_at: null,
      video_url: '',
      poster_url: '',
      vtt_url: '',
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
      const home = data.homeResponse(state);
      const ready = home.ready;
      if (options.homePosterGap === true && ready !== null) {
        /* The real app's suggested revision had no poster artifact while
           other ready revisions did (walk-fixes1). */
        const suggestedId = ready.project.suggested_revision_id;
        home.ready = {
          ...ready,
          candidates: ready.candidates.map((candidate) => ({
            ...candidate,
            revisions: candidate.revisions.map((revision) =>
              revision.id === suggestedId ? { ...revision, poster_url: null } : revision,
            ),
          })),
        };
      }
      await json(route, home);
      return;
    }
    if (path === '/api/messages') {
      if (state === 'empty') {
        await json(route, { messages: [], has_more: false });
        return;
      }
      // The backend returns each page oldest-to-newest, the first page
      // holding the newest messages (services/messages.py reverses the
      // newest-first query); the fixture list is oldest first.
      await json(route, { messages: data.messages, has_more: false });
      return;
    }
    if (path === '/api/captures') {
      // The capture screen lists interrupted captures on mount; none here.
      if (route.request().method() === 'POST') {
        // The narration flow creates its capture before recording (capture
        // contract: POST /api/captures, idempotent per client_id).
        const body = JSON.parse(route.request().postData() ?? '{}') as {
          client_id?: string;
          kind?: string;
          mime_type?: string;
          started_at?: string;
        };
        const clientId = body.client_id ?? `client-${captureSeq}`;
        const existing = [...captures.values()].find((capture) => capture.client_id === clientId);
        if (existing !== undefined) {
          await json(route, existing);
          return;
        }
        captureSeq += 1;
        const capture: MockCapture = {
          id: `cap-mock-${captureSeq}`,
          client_id: clientId,
          kind: body.kind ?? 'note',
          state: 'recording',
          mime_type: body.mime_type ?? 'audio/webm',
          device_label: null,
          started_at: body.started_at ?? new Date().toISOString(),
          last_activity_at: new Date().toISOString(),
          finalized_at: null,
          next_seq: 0,
          saved_through_ms: 0,
          missing_seqs: [],
          interrupted: false,
          transcription: null,
          audio_problem: null,
        };
        captures.set(capture.id, capture);
        await json(route, capture, 201);
        return;
      }
      await json(route, { captures: [] });
      return;
    }
    const captureMatch =
      /^\/api\/captures\/([^/]+)(?:\/(chunks\/\d+|finalize|discard|events|audio))?$/.exec(path);
    if (captureMatch !== null) {
      const capture = captures.get(captureMatch[1] ?? '');
      const sub = captureMatch[2];
      const method = route.request().method();
      const chunkSeq = sub?.startsWith('chunks/') === true ? sub.slice('chunks/'.length) : null;
      if (capture === undefined) {
        // Audio GETs for ids this fixture never created (e.g. conversation
        // voice notes) fall through to the audio fixture below; everything
        // else is genuinely unknown.
        if (!(sub === 'audio' && method === 'GET')) {
          await error(route, 'not_found', 'No such capture.', 404);
          return;
        }
      } else if (sub === undefined && method === 'GET') {
        await json(route, capture);
        return;
      } else if (chunkSeq !== null && method === 'PUT') {
        const seq = Number(chunkSeq);
        if (capture.state === 'discarded') {
          // Contract: a late chunk for a discarded capture gets 410
          // capture_discarded (walk item #1), never 409 not_recording.
          await error(
            route,
            'capture_discarded',
            'capture was discarded; the late chunk is dropped',
            410,
          );
          return;
        }
        const durationMs = Number(route.request().headers()['x-chunk-duration-ms'] ?? 3_000);
        capture.saved_through_ms += Math.max(0, durationMs);
        capture.next_seq = Math.max(capture.next_seq, seq + 1);
        capture.last_activity_at = new Date().toISOString();
        await json(route, {
          seq,
          duplicate: false,
          next_seq: capture.next_seq,
          saved_through_ms: capture.saved_through_ms,
          missing_seqs: [],
        });
        return;
      } else if (sub === 'finalize' && method === 'POST') {
        capture.state = 'finalized';
        capture.finalized_at = new Date().toISOString();
        capture.missing_seqs = [];
        await json(route, capture);
        return;
      } else if (sub === 'discard' && method === 'POST') {
        capture.state = 'discarded';
        await json(route, capture);
        return;
      } else if (sub === 'events' && method === 'POST') {
        const body = JSON.parse(route.request().postData() ?? '{}') as { events?: unknown[] };
        await json(route, { accepted: body.events?.length ?? 0, duplicates: 0 });
        return;
      } else if (sub === 'audio' && method === 'DELETE') {
        await route.fulfill({ status: 204, body: '' });
        return;
      }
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
      // playlists: one chip per playlist, named after it (handoff 07).
      await json(route, {
        projects: [
          {
            id: data.PROJECT_ID,
            title: data.project.title,
            meta: '3 candidates · 3 revisions',
            poster_url: '/api/media/poster-1.png',
            action_label: 'Review',
            action_href: `/projects/${data.PROJECT_ID}/review`,
            category: 'draft',
            action_external: false,
          },
        ],
        hits: [],
        playlists: ['LLM inference'],
      });
      return;
    }
    if (path === '/api/publishing' && route.request().method() === 'GET') {
      // GET /api/publishing (contract): the upload list, newest activity
      // first. SAMPLE rows in the shape the publishing screen reads
      // (docs/contracts/app.md); publishing.spec.ts owns the screen's own
      // richer fixture, this keeps the shared fixture whole so routes.spec
      // can visit /publishing without a backend.
      await json(route, {
        items: [
          {
            revision_id: 'r3',
            project_id: data.PROJECT_ID,
            title: `${data.project.title} · rev 3`,
            poster_url: '/api/media/poster-1.png',
            state: 'uploading',
            youtube_url: null,
            at: '2026-12-16T17:10:00Z',
          },
          {
            revision_id: 'r-c2-1',
            project_id: data.PROJECT_ID,
            title: 'Bytes per token',
            poster_url: '/api/media/poster-2.png',
            state: 'published',
            youtube_url: 'https://youtube.com/watch?v=sample01',
            at: '2026-12-14T09:00:00Z',
          },
        ],
      });
      return;
    }
    if (/^\/api\/projects\/[^/]+$/.test(path)) {
      if (options.projectNotFound === true) {
        await error(route, 'not_found', 'No such project.', 404);
        return;
      }
      // The list reports the same state as the revision itself.
      const project = data.projectResponse(state);
      const extra = options.extraReadyCandidates ?? 0;
      const extraCandidates = Array.from({ length: extra }, (_, index) => {
        const id = `c-extra-${index + 1}`;
        const revisionId = `r-extra-${index + 1}`;
        return {
          id,
          project_id: data.PROJECT_ID,
          title: `Extra candidate ${index + 1}`,
          idea: 'A list-length fixture.',
          position: 6 + index,
          latest_ready_revision_id: revisionId,
          revisions: [data.readySummary(revisionId, id, 1, 30_000 + index, '2026-12-16T15:00:00Z')],
        };
      });
      await json(route, {
        ...project,
        candidates: [...project.candidates, ...extraCandidates].map((candidate) => ({
          ...candidate,
          revisions: candidate.revisions.map((summary) => {
            const now = retriedRevisionIds.has(summary.id)
              ? retriedRevision(summary.id)
              : stoppedRevisionIds.has(summary.id)
                ? stoppedRevision(summary.id)
                : null;
            return now === null
              ? summary
              : {
                  ...summary,
                  state: now.state,
                  progress: null,
                  detail: now.detail,
                  error: now.error,
                };
          }),
        })),
      });
      return;
    }
    if (path.startsWith('/api/revisions/')) {
      const rest = path.slice('/api/revisions/'.length);
      const revisionId = rest.split('/')[0] ?? '';
      /* Narration endpoints (contract: GET .../narration, POST .../narration/
         takes|choose|build). Handled before the plain revision record. */
      const narrationMatch = /^([^/]+)\/narration(?:\/(takes|choose|build))?$/.exec(rest);
      if (narrationMatch !== null) {
        const action = narrationMatch[2];
        const revision =
          data.revisionFor(revisionId) ??
          (data.revisionReady.id === revisionId ? data.revisionReady : null);
        if (revision === null) {
          await error(route, 'not_found', 'No such revision.', 404);
          return;
        }
        if (action === undefined) {
          await json(route, narrationBody(revisionId, revision));
          return;
        }
        const body = JSON.parse(route.request().postData() ?? '{}') as {
          capture_id?: string;
          segment_id?: string;
          take_id?: string | null;
        };
        if (action === 'takes') {
          const takes = takesForRevision(revisionId);
          const existing = takes.find((take) => take.capture_id === body.capture_id);
          if (existing !== undefined) {
            // Contract: the same capture posted again returns the same take.
            await json(route, takeOut(existing));
            return;
          }
          if (!revision.script.some((line) => line.id === body.segment_id)) {
            await error(route, 'validation_error', 'unknown segment_id for this revision', 422);
            return;
          }
          takeSeq += 1;
          /* The real server measures the stored audio when it binds the
             take (the capture's saved_through_ms, else the stored chunk
             durations) and sends the length with it (backend core
             services/narration.py create_take). This fixture mirrors
             that: a take bound to audio this fixture stored carries its
             saved length; a take bound to audio it never stored stays
             null, and the screen then says "length unknown" — which is
             only for audio that cannot be measured. */
          const stored = body.capture_id !== undefined ? captures.get(body.capture_id) : undefined;
          const storedMs = stored === undefined ? 0 : Math.max(0, stored.saved_through_ms);
          const take: MockTake = {
            id: `take-mock-${takeSeq}`,
            capture_id: body.capture_id ?? `cap-mock-${takeSeq}`,
            segment_id: body.segment_id ?? '',
            state: 'checking',
            heard: null,
            differences: [],
            problem: null,
            duration_ms: storedMs > 0 ? storedMs : null,
            created_at: new Date().toISOString(),
            bornMs: Date.now(),
          };
          takes.push(take);
          await json(route, takeOut(take), 201);
          return;
        }
        if (action === 'choose') {
          const segmentId = body.segment_id ?? '';
          if (!revision.script.some((line) => line.id === segmentId)) {
            await error(route, 'validation_error', 'unknown segment_id for this revision', 422);
            return;
          }
          chosenBySegment.set(`${revisionId}\u0000${segmentId}`, body.take_id ?? null);
          await json(route, narrationBody(revisionId, revision));
          return;
        }
        // action === 'build'
        const chosenCount = revision.script.filter((line) =>
          chosenBySegment.has(`${revisionId}\u0000${line.id}`),
        ).length;
        if (chosenCount === 0) {
          await error(
            route,
            'nothing_chosen',
            'choose at least one take before building; nothing is chosen yet',
            409,
          );
          return;
        }
        buildSeq += 1;
        const newRevisionId = `rev-narration-${buildSeq}`;
        resultRevisionByRevision.set(revisionId, newRevisionId);
        await json(
          route,
          {
            ...data.revisionReady,
            id: newRevisionId,
            number: data.revisionReady.number + buildSeq,
            state: 'queued',
            progress: 0,
            detail: 'Queued narration rebuild',
            change_summary: `Narration rebuild: ${chosenCount} segment(s) in the owner's voice`,
            ready_at: null,
            video_url: '/api/media/sample.webm',
          },
          202,
        );
        return;
      }
      if (rest.endsWith('/stop')) {
        // POST /api/revisions/{id}/stop (contract): 202 Revision; allowed
        // while queued or in progress, 409 with a plain reason on ready or
        // failed. The refetched record then reports the settled stop.
        const current = data.revisionFor(revisionId);
        if (current === null) {
          await error(route, 'not_found', 'No such revision.', 404);
          return;
        }
        if (current.state === 'ready' || current.state === 'failed') {
          await error(
            route,
            'invalid_state',
            current.state === 'ready'
              ? "cannot stop revision in state 'ready': this video is already finished"
              : "cannot stop revision in state 'failed': this video is not being made, so there is nothing to stop",
            409,
          );
          return;
        }
        stoppedRevisionIds.add(revisionId);
        // The real worker takes seconds to settle the cancel; a short delay
        // keeps the "Stopping…" state observable in the tests.
        await new Promise((resolve) => setTimeout(resolve, 250));
        await json(route, current, 202);
        return;
      }
      if (rest.endsWith('/retry')) {
        // POST /api/revisions/{id}/retry (contract): 202 RevisionSummary;
        // the client refetches the full record, which now reports ready.
        retriedRevisionIds.add(revisionId);
        await json(route, retriedRevision(revisionId));
        return;
      }
      const revision = retriedRevisionIds.has(revisionId)
        ? retriedRevision(revisionId)
        : stoppedRevisionIds.has(revisionId)
          ? stoppedRevision(revisionId)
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

    /* Guard: the handlers above are the whole mocked /api surface. Anything
       else means a screen asks for a route the fixture does not know. Fail
       the test loudly here instead of answering a silent 404 the page could
       swallow — or letting vite preview proxy the request to a backend that
       is not running (GitHub CI run 50489367426: ECONNREFUSED 127.0.0.1:8000
       on routes the fixtures never covered). */
    throw new Error(
      `UNMOCKED API route: no fixture handler for ${route.request().method()} ${path}. ` +
        'Add a handler to e2e/fixtures/mockApi.ts so the mocked tests never reach a backend.',
    );
  });
}
