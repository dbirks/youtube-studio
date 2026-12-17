/**
 * Controller regressions (task faults 5, 7, 8):
 * - a pending createCapture must not overwrite meta increments (duplicate seq);
 * - refused actions always explain why;
 * - a sent capture reports processing / audio_problem in plain words.
 */

import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import type { CaptureApi } from './api';
import { CaptureController, describeServerStatus, STORAGE_FULL_MESSAGE } from './controller';
import { memoryStore } from './store';
import type { ChunkRecord, PutChunkResponse, ServerCapture } from './types';

const SERVER = '33333333-3333-4333-8333-333333333333';

function serverCapture(overrides: Partial<ServerCapture> = {}): ServerCapture {
  return {
    id: SERVER,
    client_id: 'client-1',
    kind: 'note',
    state: 'recording',
    mime_type: 'audio/webm;codecs=opus',
    device_label: null,
    started_at: '2026-12-16T10:00:00.000Z',
    last_activity_at: '2026-12-16T10:00:00.000Z',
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
  created: Array<{ client_id: string; kind: string; mime_type: string }>;
  puts: Array<{ seq: number; durationMs: number }>;
}

function fakeApi(overrides: Partial<CaptureApi> = {}): FakeApi {
  const api: FakeApi = {
    created: [],
    puts: [],
    async createCapture(body) {
      api.created.push({
        client_id: body.client_id,
        kind: body.kind,
        mime_type: body.mime_type,
      });
      return serverCapture({ client_id: body.client_id });
    },
    async getCapture() {
      return serverCapture({
        next_seq: api.puts.length,
        saved_through_ms: api.puts.reduce((sum, put) => sum + put.durationMs, 0),
      });
    },
    async listCaptures() {
      return { captures: [] };
    },
    async putChunk(_id, seq, _body, headers) {
      api.puts.push({ seq, durationMs: headers.durationMs });
      const saved = api.puts.reduce((sum, put) => sum + put.durationMs, 0);
      const response: PutChunkResponse = {
        seq,
        duplicate: false,
        next_seq: seq + 1,
        saved_through_ms: saved,
        missing_seqs: [],
      };
      return response;
    },
    async addEvents() {
      return { accepted: 0, duplicates: 0 };
    },
    async finalize() {
      return serverCapture({ state: 'finalized', transcription: null });
    },
    async discard() {
      return serverCapture({ state: 'discarded' });
    },
    async purgeAudio() {
      undefined;
    },
    ...overrides,
  };
  return api;
}

// ---- Fake browser media APIs ------------------------------------------------

interface FakeRecorderInstance {
  ondataavailable: ((event: { data: Blob }) => void) | null;
  onstop: (() => void) | null;
  state: string;
  emit(blob: Blob): void;
}

class FakeMediaRecorder {
  static instances: FakeRecorderInstance[] = [];
  static isTypeSupported(): boolean {
    return true;
  }
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  state = 'inactive';
  constructor() {
    FakeMediaRecorder.instances.push(this as unknown as FakeRecorderInstance);
  }
  start(): void {
    this.state = 'recording';
  }
  stop(): void {
    this.state = 'inactive';
    this.onstop?.();
  }
  pause(): void {
    this.state = 'paused';
  }
  resume(): void {
    this.state = 'recording';
  }
  emit(blob: Blob): void {
    this.ondataavailable?.({ data: blob });
  }
}

function fakeStream(): MediaStream {
  const track = {
    readyState: 'live',
    getSettings: () => ({ deviceId: 'mic-1' }),
    addEventListener: () => undefined,
    stop: () => undefined,
  };
  return {
    getAudioTracks: () => [track],
    getTracks: () => [track],
  } as unknown as MediaStream;
}

async function waitFor(predicate: () => boolean | Promise<boolean>, timeoutMs = 2_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (await predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  throw new Error('condition not met in time');
}

beforeAll(() => {
  Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true });
  vi.stubGlobal('MediaRecorder', FakeMediaRecorder);
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: {
      getUserMedia: vi.fn(async () => fakeStream()),
      enumerateDevices: vi.fn(async () => []),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    },
  });
});

afterEach(() => {
  FakeMediaRecorder.instances = [];
});

describe('one owner of capture meta (fault 5)', () => {
  it('keeps seq increments made while createCapture is awaiting the network', async () => {
    const store = memoryStore();
    let resolveCreate: (capture: ServerCapture) => void = () => undefined;
    const pending = new Promise<ServerCapture>((resolve) => {
      resolveCreate = resolve;
    });
    const api = fakeApi({ createCapture: () => pending });
    const controller = new CaptureController({ api, store, tickMs: 10_000 });
    await controller.start();
    const instance = FakeMediaRecorder.instances.at(-1);
    expect(instance, 'recorder created').toBeDefined();

    // Two chunks arrive before the create response resolves. A stale copy of
    // meta from ensureServerCapture must not reset nextLocalSeq to 0.
    instance?.emit(new Blob(['chunk-0'], { type: 'audio/webm' }));
    instance?.emit(new Blob(['chunk-1'], { type: 'audio/webm' }));
    const clientId = controller.currentClientId();
    expect(clientId).toBeTruthy();
    const chunks: ChunkRecord[] = await store.listChunks(clientId ?? '');
    expect(chunks.map((chunk) => chunk.seq)).toEqual([0, 1]);
    resolveCreate(serverCapture({ client_id: clientId ?? '' }));
    await waitFor(() => api.puts.length >= 2);
    const seqs = api.puts.map((put) => put.seq);
    expect(seqs).toEqual([0, 1]);
    controller.destroy();
  });
});

describe('refused actions always say why (fault 7)', () => {
  it('sets a plain-words message for every action that cannot be done', async () => {
    const controller = new CaptureController({ api: fakeApi(), store: memoryStore() });
    const actions: Array<[string, () => unknown]> = [
      ['pause', () => controller.pause()],
      ['resume', () => controller.resume()],
      ['keepListening', () => controller.keepListening()],
      ['switchDevice', () => controller.switchDevice('mic-x')],
      ['stop', () => controller.stop()],
      ['retry', () => controller.retry()],
      ['sendWhatWasSaved', () => controller.sendWhatWasSaved()],
      ['keepTrying', () => controller.keepTrying()],
      ['sendNothingHeardAnyway', () => controller.sendNothingHeardAnyway()],
      ['listenNothingHeard', () => controller.listenNothingHeard()],
      ['dismissNothingHeard', () => controller.dismissNothingHeard()],
      ['discard', () => controller.discard()],
    ];
    for (const [name, action] of actions) {
      (controller as unknown as { set(patch: Record<string, unknown>): void }).set({
        notice: null,
        error: null,
      });
      await action();
      const snapshot = controller.getSnapshot();
      const message = snapshot.notice ?? snapshot.error;
      expect(message, `${name} explains itself`).toBeTruthy();
    }
    controller.destroy();
  });
});

describe('a sent capture reports what the server says (fault 8)', () => {
  it('shows processing, then an audio_problem in plain words', async () => {
    let current = serverCapture({ state: 'processing', transcription: 'pending' });
    const api = fakeApi({
      async getCapture() {
        return current;
      },
    });
    const controller = new CaptureController({
      api,
      store: memoryStore(),
      serverPollMs: 10,
    });
    const watch = controller as unknown as {
      watchServerStatus: (serverId: string, capture: ServerCapture) => void;
    };
    watch.watchServerStatus(SERVER, current);
    expect(describeServerStatus(controller.getSnapshot().serverStatus)).toContain(
      'still processing',
    );

    current = serverCapture({
      state: 'finalized',
      transcription: null,
      audio_problem: { code: 'partial_decode', message: 'some chunks could not be decoded' },
    });
    await waitFor(
      () => controller.getSnapshot().serverStatus?.audioProblem?.code === 'partial_decode',
    );
    const text = describeServerStatus(controller.getSnapshot().serverStatus);
    expect(text).toContain('could not be decoded');
    expect(text).toContain('kept everything it could read');
    controller.destroy();
  });

  it('shows an undecodable problem immediately when finalize returns it', () => {
    const controller = new CaptureController({ api: fakeApi(), store: memoryStore() });
    const watch = controller as unknown as {
      watchServerStatus: (serverId: string, capture: ServerCapture) => void;
    };
    watch.watchServerStatus(
      SERVER,
      serverCapture({
        state: 'finalized',
        audio_problem: { code: 'undecodable', message: 'recorded audio could not be decoded' },
      }),
    );
    const text = describeServerStatus(controller.getSnapshot().serverStatus);
    expect(text).toContain('None of the recording could be decoded');
    expect(STORAGE_FULL_MESSAGE).toContain('Keep this page open');
    controller.destroy();
  });
});

describe('storage full helper', () => {
  it('exposes the exact warning wording from fault 3', () => {
    expect(STORAGE_FULL_MESSAGE).toBe(
      "This browser's storage is full. Keep this page open until the note is saved.",
    );
  });
});
