/**
 * Unit tests for recovery (task: unit tests for recovery): unfinished local
 * captures, server interrupted captures, Web Locks skipping live tabs, and
 * finalize gap handling (missing chunks gone for good vs still local).
 */

import { describe, expect, it } from 'vitest';
import { type CaptureApi, CaptureApiError } from './api';
import {
  acquireRecordingLock,
  finalizeRecovery,
  findRecoverable,
  isRecordingLockHeld,
  RECORDING_LOCK_PREFIX,
} from './recovery';
import { memoryStore } from './store';
import type { CaptureMeta, ServerCapture } from './types';

const CLIENT = '33333333-3333-4333-8333-333333333333';
const SERVER = '44444444-4444-4444-8444-444444444444';

function serverCapture(overrides: Partial<ServerCapture> = {}): ServerCapture {
  return {
    id: SERVER,
    client_id: CLIENT,
    kind: 'note',
    state: 'recording',
    mime_type: 'audio/webm;codecs=opus',
    device_label: null,
    started_at: '2026-02-07T17:18:00.000Z',
    last_activity_at: '2026-02-07T17:19:10.000Z',
    finalized_at: null,
    next_seq: 38,
    saved_through_ms: 11_000,
    missing_seqs: [],
    interrupted: true,
    transcription: null,
    transcription_failure: null,
    audio_problem: null,
    ...overrides,
  };
}

function meta(overrides: Partial<CaptureMeta> = {}): CaptureMeta {
  return {
    clientId: CLIENT,
    serverId: SERVER,
    kind: 'note',
    mimeType: 'audio/webm;codecs=opus',
    deviceLabel: null,
    startedAt: '2026-02-07T17:18:00.000Z',
    state: 'recording',
    segment: 0,
    nextLocalSeq: 40,
    highestSeq: 39,
    savedThroughMs: 0,
    totalSpeechMs: 100_000,
    updatedAt: 0,
    ...overrides,
  };
}

function fakeApi(overrides: Partial<CaptureApi> = {}): CaptureApi {
  return {
    async createCapture() {
      return serverCapture();
    },
    async getCapture() {
      return serverCapture();
    },
    async listCaptures() {
      return { captures: [serverCapture()] };
    },
    async putChunk(_id, seq) {
      return { seq, duplicate: false, next_seq: seq + 1, saved_through_ms: 0, missing_seqs: [] };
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
    ...overrides,
  };
}

/** Stub navigator.locks.query with the given held lock names. */
function stubLocks(heldNames: string[]): void {
  Object.defineProperty(navigator, 'locks', {
    configurable: true,
    value: {
      query: async () => ({ held: heldNames.map((name) => ({ name })) }),
    },
  });
}

describe('findRecoverable', () => {
  it('offers server interrupted captures with their saved length', async () => {
    stubLocks([]);
    const store = memoryStore();
    const offers = await findRecoverable({ api: fakeApi(), store });
    expect(offers).toHaveLength(1);
    expect(offers[0]).toMatchObject({
      clientId: CLIENT,
      serverId: SERVER,
      savedThroughMs: 11_000,
      source: 'server',
      hasLocalChunks: false,
    });
  });

  it('skips captures whose recording lock is held by a live tab', async () => {
    stubLocks([`${RECORDING_LOCK_PREFIX}${CLIENT}`]);
    const store = memoryStore();
    const offers = await findRecoverable({ api: fakeApi(), store });
    expect(offers).toHaveLength(0);
  });

  it('marks an offer as local when un-acked chunks remain', async () => {
    stubLocks([]);
    const store = memoryStore();
    await store.putMeta(meta());
    await store.putChunk({
      key: `${CLIENT}:38`,
      clientId: CLIENT,
      seq: 38,
      segment: 0,
      startMs: 114_000,
      durationMs: 3000,
      speechMs: 3000,
      blob: new Blob(['x']),
      createdAt: '2026-02-07T17:19:54.000Z',
    });
    const offers = await findRecoverable({ api: fakeApi(), store });
    // Server + local views merge into one offer for the same client id.
    expect(offers).toHaveLength(1);
    expect(offers[0]).toMatchObject({ source: 'local', hasLocalChunks: true });
  });

  it('offers local-only captures the server never learned about', async () => {
    stubLocks([]);
    const store = memoryStore();
    await store.putMeta(meta({ serverId: null }));
    await store.putChunk({
      key: `${CLIENT}:0`,
      clientId: CLIENT,
      seq: 0,
      segment: 0,
      startMs: 0,
      durationMs: 3000,
      speechMs: 3000,
      blob: new Blob(['x']),
      createdAt: '2026-02-07T17:18:03.000Z',
    });
    const api = fakeApi({
      async listCaptures() {
        return { captures: [] };
      },
    });
    const offers = await findRecoverable({ api, store });
    expect(offers).toHaveLength(1);
    expect(offers[0]).toMatchObject({ source: 'local', serverId: null });
  });

  it('drops interrupted recordings with less than 1 s of audio quietly', async () => {
    stubLocks([]);
    const store = memoryStore();
    let discarded = 0;
    let purged = 0;
    const api = fakeApi({
      async listCaptures() {
        return { captures: [serverCapture({ saved_through_ms: 400 })] };
      },
      async discard() {
        discarded += 1;
        return serverCapture({ state: 'discarded' });
      },
      async purgeAudio() {
        purged += 1;
      },
    });
    const offers = await findRecoverable({ api, store });
    expect(offers).toHaveLength(0);
    expect(discarded).toBe(1);
    expect(purged).toBe(1);

    // Local-only capture with a sub-second chunk is deleted too.
    await store.putMeta(meta({ serverId: null, savedThroughMs: 0 }));
    await store.putChunk({
      key: `${CLIENT}:0`,
      clientId: CLIENT,
      seq: 0,
      segment: 0,
      startMs: 0,
      durationMs: 400,
      speechMs: 0,
      blob: new Blob(['x']),
      createdAt: '2026-02-07T17:18:03.000Z',
    });
    const localOnly = fakeApi({
      async listCaptures() {
        return { captures: [] };
      },
    });
    const localOffers = await findRecoverable({ api: localOnly, store });
    expect(localOffers).toHaveLength(0);
    expect(await store.getMeta(CLIENT)).toBeNull();
    expect(await store.listChunks(CLIENT)).toEqual([]);
  });

  it('ignores finished local captures', async () => {
    stubLocks([]);
    const store = memoryStore();
    await store.putMeta(meta({ state: 'finished', serverId: null }));
    const api = fakeApi({
      async listCaptures() {
        return { captures: [] };
      },
    });
    const offers = await findRecoverable({ api, store });
    expect(offers).toHaveLength(0);
  });
});

describe('recording locks', () => {
  it('reports support and held state', async () => {
    stubLocks([`${RECORDING_LOCK_PREFIX}${CLIENT}`]);
    expect(await isRecordingLockHeld(CLIENT)).toEqual({ held: true, supported: true });
    expect(await isRecordingLockHeld('other-client')).toEqual({ held: false, supported: true });
  });

  it('acquireRecordingLock is a safe no-op without Web Locks', async () => {
    // @ts-expect-error simulate a browser without Web Locks
    delete navigator.locks;
    const release = await acquireRecordingLock(CLIENT);
    release(); // must not throw
  });
});

describe('finalizeRecovery', () => {
  it('reports gaps when missing chunks are gone from IndexedDB', async () => {
    const store = memoryStore();
    await store.putChunk({
      key: `${CLIENT}:0`,
      clientId: CLIENT,
      seq: 0,
      segment: 0,
      startMs: 0,
      durationMs: 3000,
      speechMs: 3000,
      blob: new Blob(['x']),
      createdAt: '2026-02-07T17:18:03.000Z',
    });
    const api = fakeApi({
      async finalize() {
        throw new CaptureApiError('incomplete', 'capture is not complete', 409, {
          missing_seqs: [1, 2],
        });
      },
    });
    const outcome = await finalizeRecovery({
      api,
      store,
      clientId: CLIENT,
      serverId: SERVER,
      lastSeq: 2,
    });
    expect(outcome.status).toBe('gaps');
    if (outcome.status === 'gaps') {
      expect(outcome.gap.missingSeqs).toEqual([1, 2]);
      expect(outcome.gap.missingMs).toBe(6000); // 2 × the one local chunk's 3 s
    }
  });

  it('asks for a retry when the missing chunks are still local', async () => {
    const store = memoryStore();
    for (const seq of [1, 2]) {
      await store.putChunk({
        key: `${CLIENT}:${seq}`,
        clientId: CLIENT,
        seq,
        segment: 0,
        startMs: seq * 3000,
        durationMs: 3000,
        speechMs: 3000,
        blob: new Blob(['x']),
        createdAt: '2026-02-07T17:18:03.000Z',
      });
    }
    const api = fakeApi({
      async finalize() {
        throw new CaptureApiError('incomplete', 'capture is not complete', 409, {
          missing_seqs: [1, 2],
        });
      },
    });
    const outcome = await finalizeRecovery({
      api,
      store,
      clientId: CLIENT,
      serverId: SERVER,
      lastSeq: 2,
    });
    expect(outcome.status).toBe('error');
    if (outcome.status === 'error') {
      expect(outcome.error.code).toBe('incomplete_local');
    }
  });

  it('returns the finalized capture on success', async () => {
    const store = memoryStore();
    const outcome = await finalizeRecovery({
      api: fakeApi(),
      store,
      clientId: CLIENT,
      serverId: SERVER,
      lastSeq: 37,
    });
    expect(outcome.status).toBe('finalized');
    if (outcome.status === 'finalized') {
      expect(outcome.capture.state).toBe('processing');
    }
  });
});
