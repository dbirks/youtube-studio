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
  it('grows exponentially with equal jitter and caps at 30 s', () => {
    expect(backoffDelay(0, () => 0)).toBe(500); // 1 s base, half fixed + half 0
    expect(backoffDelay(0, () => 1)).toBe(1000);
    expect(backoffDelay(4, () => 0.5)).toBe(12_000); // 16 s base, equal jitter at 0.5
    expect(backoffDelay(10, () => 1)).toBe(BACKOFF_MAX_MS);
    for (let attempt = 0; attempt < 12; attempt += 1) {
      const base = Math.min(BACKOFF_MAX_MS, 1000 * 2 ** attempt);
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
    expect(slept[0]).toBe(750); // 1 s base, equal jitter with random 0.5
    window.dispatchEvent(new Event('online'));
    await run;
    expect(api.puts.map((put) => put.seq)).toEqual([0]);
    expect(await store.listChunks(CLIENT)).toHaveLength(0);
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
