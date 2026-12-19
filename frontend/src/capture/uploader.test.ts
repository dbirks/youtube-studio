/**
 * Unit tests for the chunk uploader (task: unit tests for uploader):
 * in-order PUTs with SHA-256, ack-then-delete, duplicate = ack, resume from
 * server next_seq, backoff with jitter, online wake, chunk_conflict keeps
 * data, and the insecure-context guard.
 */

import { webcrypto } from 'node:crypto';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { type CaptureApi, CaptureApiError } from './api';
import { memoryStore } from './store';
import type { CaptureMeta, PutChunkResponse, ServerCapture } from './types';
import {
  BACKOFF_MAX_MS,
  backoffDelay,
  createUploader,
  type Uploader,
  type UploaderOptions,
} from './uploader';

if (!globalThis.crypto?.subtle) {
  vi.stubGlobal('crypto', webcrypto);
}

beforeAll(() => {
  // jsdom does not treat http://localhost as a secure context; the real
  // app always runs on HTTPS or localhost.
  Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true });
});

const CLIENT = '11111111-1111-4111-8111-111111111111';
const SERVER = '22222222-2222-4222-8222-222222222222';

function meta(serverId: string | null): CaptureMeta {
  return {
    clientId: CLIENT,
    serverId,
    kind: 'note',
    mimeType: 'audio/webm;codecs=opus',
    deviceLabel: null,
    startedAt: '2026-02-07T17:00:00.000Z',
    state: 'recording',
    segment: 0,
    nextLocalSeq: 0,
    highestSeq: -1,
    savedThroughMs: 0,
    totalSpeechMs: 0,
    updatedAt: 0,
  };
}

function blob(text: string): Blob {
  return new Blob([text], { type: 'audio/webm' });
}

async function sha256(text: string): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

function serverCapture(overrides: Partial<ServerCapture> = {}): ServerCapture {
  return {
    id: SERVER,
    client_id: CLIENT,
    kind: 'note',
    state: 'recording',
    mime_type: 'audio/webm;codecs=opus',
    device_label: null,
    started_at: '2026-02-07T17:00:00.000Z',
    last_activity_at: '2026-02-07T17:00:00.000Z',
    finalized_at: null,
    next_seq: 0,
    saved_through_ms: 0,
    missing_seqs: [],
    interrupted: false,
    transcription: null,
    transcription_failure: null,
    audio_problem: null,
    ...overrides,
  };
}

interface FakeApi extends CaptureApi {
  puts: Array<{ seq: number; sha256: string; body: string }>;
  failNext: CaptureApiError | null;
  failCount: number;
}

function fakeApi(initial: Partial<ServerCapture> = {}): FakeApi {
  const api: FakeApi = {
    puts: [],
    failNext: null,
    failCount: 0,
    async createCapture() {
      return serverCapture();
    },
    async getCapture() {
      return serverCapture({ next_seq: api.puts.length, saved_through_ms: api.puts.length * 3000 });
    },
    async listCaptures() {
      return { captures: [] };
    },
    async putChunk(_captureId, seq, body, headers) {
      const text = await body.text();
      if (api.failCount > 0) {
        api.failCount -= 1;
        throw api.failNext ?? new CaptureApiError('network_error', 'offline', 0);
      }
      api.puts.push({ seq, sha256: headers.sha256, body: text });
      const response: PutChunkResponse = {
        seq,
        duplicate: false,
        next_seq: seq + 1,
        saved_through_ms: (seq + 1) * 3000,
        missing_seqs: [],
      };
      return response;
    },
    async addEvents() {
      return { accepted: 0, duplicates: 0 };
    },
    async finalize() {
      return serverCapture({ state: 'processing' });
    },
    async discard() {
      return serverCapture({ state: 'discarded' });
    },
    async retryCapture() {
      return serverCapture({ state: 'finalized', transcription: 'queued' });
    },
    async purgeAudio() {
      undefined;
    },
  };
  void initial;
  return api;
}

async function seedChunks(store: ReturnType<typeof memoryStore>, texts: string[]): Promise<void> {
  await store.putMeta(meta(SERVER));
  for (const [index, text] of texts.entries()) {
    await store.putChunk({
      key: `${CLIENT}:${index}`,
      clientId: CLIENT,
      seq: index,
      segment: 0,
      startMs: index * 3000,
      durationMs: 3000,
      speechMs: 3000,
      blob: blob(text),
      createdAt: '2026-02-07T17:00:00.000Z',
    });
  }
}

function makeUploader(
  api: CaptureApi,
  store: ReturnType<typeof memoryStore>,
  extra: Partial<UploaderOptions> = {},
) {
  return createUploader({
    api,
    store,
    clientId: CLIENT,
    serverId: SERVER,
    sleep: extra.sleep ?? (async () => undefined),
    random: extra.random ?? (() => 0.5),
    ...extra,
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('backoffDelay', () => {
  it('grows exponentially with equal jitter and caps at 15 s', () => {
    expect(backoffDelay(0, () => 0)).toBe(250); // 500 ms base, half fixed + half 0
    expect(backoffDelay(0, () => 1)).toBe(500);
    expect(backoffDelay(4, () => 0.5)).toBe(6_000); // 8 s base, equal jitter at 0.5
    expect(backoffDelay(10, () => 1)).toBe(BACKOFF_MAX_MS);
    for (let attempt = 0; attempt < 12; attempt += 1) {
      const base = Math.min(BACKOFF_MAX_MS, 500 * 2 ** attempt);
      const delay = backoffDelay(attempt, () => 0.5);
      expect(delay).toBeGreaterThanOrEqual(base / 2);
      expect(delay).toBeLessThanOrEqual(base);
    }
  });
});

describe('uploader.run', () => {
  it('uploads in seq order with SHA-256 and deletes each chunk after ack', async () => {
    const store = memoryStore();
    const api = fakeApi();
    await seedChunks(store, ['a', 'b', 'c']);
    const progress = await makeUploader(api, store).run();
    expect(api.puts.map((put) => put.seq)).toEqual([0, 1, 2]);
    expect(api.puts[0]?.sha256).toBe(await sha256('a'));
    expect(api.puts[1]?.sha256).toBe(await sha256('b'));
    expect(await store.listChunks(CLIENT)).toHaveLength(0);
    expect(progress.savedThroughMs).toBe(9000);
    expect(progress.pendingChunks).toBe(0);
  });

  it('treats a duplicate ack as success and still deletes the chunk', async () => {
    const store = memoryStore();
    const api = fakeApi();
    api.putChunk = async (_id, seq, body) => {
      await body.text();
      return { seq, duplicate: true, next_seq: seq + 1, saved_through_ms: 3000, missing_seqs: [] };
    };
    await seedChunks(store, ['a']);
    const progress = await makeUploader(api, store).run();
    expect(progress.savedThroughMs).toBe(3000);
    expect(await store.listChunks(CLIENT)).toHaveLength(0);
  });

  it('resumes from the server next_seq without re-uploading acked chunks', async () => {
    const store = memoryStore();
    const api = fakeApi();
    await seedChunks(store, ['a', 'b', 'c']);
    // Server already has seq 0 and 1.
    api.getCapture = async () => serverCapture({ next_seq: 2, saved_through_ms: 6000 });
    await makeUploader(api, store).run();
    expect(api.puts.map((put) => put.seq)).toEqual([2]);
    expect(await store.listChunks(CLIENT)).toHaveLength(0);
  });

  it('retries with backoff and wakes on the online event', async () => {
    const store = memoryStore();
    const api = fakeApi();
    api.failCount = 1; // first PUT fails with a network error
    await seedChunks(store, ['a']);
    const slept: number[] = [];
    let onlineListener: (() => void) | null = null;
    const uploader = createUploader({
      api,
      store,
      clientId: CLIENT,
      serverId: SERVER,
      sleep: (ms) =>
        new Promise((resolve) => {
          slept.push(ms);
          // Resolve immediately when the browser says we are back online.
          onlineListener = () => resolve(undefined);
          window.addEventListener('online', onlineListener, { once: true });
        }),
      random: () => 0.5,
    });
    const run = uploader.run();
    await vi.waitFor(() => expect(slept).toHaveLength(1));
    expect(slept[0]).toBe(375); // 500 ms base, equal jitter with random 0.5
    window.dispatchEvent(new Event('online'));
    await run;
    expect(api.puts.map((put) => put.seq)).toEqual([0]);
    expect(await store.listChunks(CLIENT)).toHaveLength(0);
  });

  it('backs off while offline: few requests in 10 s, one in flight, audio kept', async () => {
    // The capture fault: an offline page fired 194+ requests in ~10 s.
    // Virtual time: the injected sleep advances the clock instead of
    // waiting; worst-case jitter (random 0) gives the tightest schedule.
    const store = memoryStore();
    await seedChunks(store, ['a']);
    let virtualNow = 0;
    const requestTimes: number[] = [];
    let inFlight = 0;
    let maxInFlight = 0;
    const abort = new AbortController();
    const api = fakeApi();
    api.getCapture = async () => {
      requestTimes.push(virtualNow);
      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      await Promise.resolve(); // a real failing fetch yields like this
      inFlight -= 1;
      throw new TypeError('Failed to fetch'); // network error, not a CaptureApiError
    };
    const uploader = createUploader({
      api,
      store,
      clientId: CLIENT,
      serverId: SERVER,
      sleep: async (ms) => {
        virtualNow += ms;
        if (virtualNow >= 10_000) abort.abort();
      },
      random: () => 0,
      onOnline: () => () => undefined,
    });
    await uploader.run(abort.signal);
    // 0.5 s base doubling with half jitter: requests at 0, 0.25, 0.75,
    // 1.75, 3.75, 7.75 s, then the 8 s sleep runs past 10 s.
    expect(requestTimes.length).toBeGreaterThanOrEqual(2); // it did retry
    expect(requestTimes.length).toBeLessThanOrEqual(8); // ...but backed off
    expect(maxInFlight).toBe(1); // one request in flight at a time
    // The no-loss requirement: nothing was uploaded, nothing was dropped.
    const kept = await store.listChunks(CLIENT);
    expect(kept).toHaveLength(1);
    expect(kept[0]?.seq).toBe(0);
  });

  it('resets the backoff schedule when the browser comes back online', async () => {
    const store = memoryStore();
    await seedChunks(store, ['a']);
    const api = fakeApi();
    api.getCapture = async () => {
      throw new TypeError('Failed to fetch');
    };
    const abort = new AbortController();
    const slept: number[] = [];
    const uploader = createUploader({
      api,
      store,
      clientId: CLIENT,
      serverId: SERVER,
      sleep: (ms) =>
        new Promise((resolve) => {
          slept.push(ms);
          if (slept.length >= 2) {
            abort.abort(); // end the run once the reset delay is recorded
            resolve(undefined);
          }
          // Otherwise stay asleep until the test dispatches `online`.
        }),
      random: () => 0,
    });
    const run = uploader.run(abort.signal);
    await vi.waitFor(() => expect(slept).toHaveLength(1));
    window.dispatchEvent(new Event('online'));
    await vi.waitFor(() => expect(slept).toHaveLength(2));
    await run;
    // First delay is the base (250 ms at random 0); the online event reset
    // the schedule, so the next delay is the base again, not 500 ms.
    expect(slept).toEqual([250, 250]);
  });

  it('surfaces chunk_conflict and keeps the chunk', async () => {
    const store = memoryStore();
    const api = fakeApi();
    api.putChunk = async () => {
      throw new CaptureApiError('chunk_conflict', 'conflict', 409);
    };
    await seedChunks(store, ['a']);
    const uploader: Uploader = makeUploader(api, store);
    await expect(uploader.run()).rejects.toMatchObject({ code: 'chunk_conflict' });
    const remaining = await store.listChunks(CLIENT);
    expect(remaining).toHaveLength(1);
    expect(remaining[0]?.seq).toBe(0);
  });

  it('treats a 410 for a discarded capture as done and stops quietly', async () => {
    // Walk item #1: a chunk PUT that lands after "Discard for good" gets
    // 410 capture_discarded. The client treats it as done — no error, no
    // retry — and drops the chunk the server no longer wants.
    const store = memoryStore();
    const api = fakeApi();
    let puts = 0;
    api.putChunk = async (_id, _seq, body) => {
      await body.text();
      puts += 1;
      throw new CaptureApiError('capture_discarded', 'capture was discarded', 410);
    };
    await seedChunks(store, ['a', 'b']);
    const progress = await makeUploader(api, store).run();
    expect(puts).toBe(1); // the run stopped at the first 410
    expect(progress.pendingChunks).toBe(1); // only the rejected chunk was dropped
    expect((await store.listChunks(CLIENT)).map((chunk) => chunk.seq)).toEqual([1]);
  });

  it('ends the run immediately when aborted while a PUT is in flight', async () => {
    const store = memoryStore();
    const api = fakeApi();
    let markStarted: (() => void) | null = null;
    const putStarted = new Promise<void>((resolve) => {
      markStarted = resolve;
    });
    let attempts = 0;
    api.putChunk = async (_id, seq, body, _headers, signal) => {
      await body.text();
      attempts += 1;
      markStarted?.();
      await new Promise<void>((_resolve, reject) => {
        signal?.addEventListener(
          'abort',
          () => reject(new DOMException('The user aborted a request.', 'AbortError')),
          { once: true },
        );
      });
      return { seq, duplicate: false, next_seq: seq + 1, saved_through_ms: 0, missing_seqs: [] };
    };
    await seedChunks(store, ['a']);
    const abort = new AbortController();
    const run = makeUploader(api, store).run(abort.signal);
    await putStarted;
    abort.abort();
    await expect(run).resolves.toBeTruthy(); // resolves, never rejects
    expect(attempts).toBe(1);
    // The chunk stays local: an abort is not an ack. (Discard deletes the
    // local capture separately.)
    expect(await store.listChunks(CLIENT)).toHaveLength(1);
  });

  it('wakes a backoff sleep immediately when the signal aborts', async () => {
    const store = memoryStore();
    const api = fakeApi();
    api.failCount = 5; // the PUT fails with a network error -> backoff sleep
    await seedChunks(store, ['a']);
    const abort = new AbortController();
    const uploader = createUploader({
      api,
      store,
      clientId: CLIENT,
      serverId: SERVER,
      sleep: () => new Promise<void>(() => undefined), // never resolves on its own
      random: () => 0.5,
      onOnline: () => () => undefined,
    });
    const run = uploader.run(abort.signal);
    await vi.waitFor(() => expect(api.failCount).toBe(4));
    abort.abort();
    await expect(run).resolves.toBeTruthy();
  });

  it('refuses to run outside a secure context with a clear message', async () => {
    Object.defineProperty(window, 'isSecureContext', { value: false, configurable: true });
    const store = memoryStore();
    const api = fakeApi();
    await seedChunks(store, ['a']);
    const uploader = makeUploader(api, store);
    expect(uploader.secureContextError()).toMatch(/secure context/i);
    await expect(uploader.run()).rejects.toMatchObject({ code: 'insecure_context' });
    expect(await store.listChunks(CLIENT)).toHaveLength(1);
    Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true });
  });
});
