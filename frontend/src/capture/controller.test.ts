/**
 * Controller regressions (task faults 5, 7, 8):
 * - a pending createCapture must not overwrite meta increments (duplicate seq);
 * - refused actions always explain why;
 * - a sent capture reports processing / audio_problem in plain words.
 */

import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { type CaptureApi, CaptureApiError } from './api';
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
    transcription_failure: null,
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
    async retryCapture() {
      return serverCapture({ state: 'finalized', transcription: 'queued' });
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

describe('discard cancels uploads and returns to idle (walk item #1)', () => {
  it('aborts the in-flight chunk PUT, discards server-side, and shows idle with no error', async () => {
    const store = memoryStore();
    let markPutStarted: (() => void) | null = null;
    const putStarted = new Promise<void>((resolve) => {
      markPutStarted = resolve;
    });
    let aborted = false;
    const discardedIds: string[] = [];
    const purgedIds: string[] = [];
    const api = fakeApi({
      async putChunk(_id, _seq, _body, _headers, signal) {
        markPutStarted?.();
        await new Promise<void>((_resolve, reject) => {
          signal?.addEventListener(
            'abort',
            () => {
              aborted = true;
              reject(new DOMException('The user aborted a request.', 'AbortError'));
            },
            { once: true },
          );
        });
        throw new DOMException('The user aborted a request.', 'AbortError');
      },
      async discard(captureId) {
        discardedIds.push(captureId);
        return serverCapture({ state: 'discarded', id: captureId });
      },
      async purgeAudio(captureId) {
        purgedIds.push(captureId);
      },
    });
    const controller = new CaptureController({ api, store, tickMs: 10_000 });
    await controller.start();
    FakeMediaRecorder.instances.at(-1)?.emit(new Blob(['chunk-0'], { type: 'audio/webm' }));
    await putStarted;
    const clientId = controller.currentClientId();
    expect(clientId).toBeTruthy();
    await controller.discard();
    expect(aborted, 'the in-flight PUT was aborted').toBe(true);
    expect(discardedIds).toHaveLength(1);
    // "Discard for good" also drops the raw files from the server.
    expect(purgedIds).toEqual(discardedIds);
    const snapshot = controller.getSnapshot();
    expect(snapshot.state).toBe('idle');
    expect(snapshot.error).toBeNull();
    expect(snapshot.notice).toBeNull();
    expect(await store.listChunks(clientId ?? '')).toHaveLength(0);
    controller.destroy();
  });

  it('stays idle and silent when a late 409 races the discard teardown', async () => {
    // The walk's race: the PUT was already on its way when the discard ran,
    // so the server's 409 not_recording lands while (or just after) the
    // discard tears the session down. It must never become an error banner
    // ("capture is not recording" + "Try again") on a recording the owner
    // threw away. The fake ignores the abort signal: the answer is already
    // on the wire.
    const store = memoryStore();
    // A holder object: TS does not narrow assignments made inside callbacks.
    const putControl: { settle: ((error: unknown) => void) | null } = { settle: null };
    let markStarted: (() => void) | null = null;
    const putStarted = new Promise<void>((resolve) => {
      markStarted = resolve;
    });
    const api = fakeApi({
      async putChunk(_id, _seq, _body, _headers, _signal) {
        markStarted?.();
        await new Promise<void>((_resolve, reject) => {
          putControl.settle = (error) => reject(error);
        });
        throw new Error('unreachable');
      },
    });
    const controller = new CaptureController({ api, store, tickMs: 10_000 });
    await controller.start();
    FakeMediaRecorder.instances.at(-1)?.emit(new Blob(['chunk-0'], { type: 'audio/webm' }));
    await putStarted;
    const discardPromise = controller.discard();
    putControl.settle?.(
      new CaptureApiError('not_recording', 'capture is not recording', 409, {
        state: 'discarded',
      }),
    );
    await discardPromise;
    await new Promise((resolve) => setTimeout(resolve, 50));
    const snapshot = controller.getSnapshot();
    expect(snapshot.state).toBe('idle');
    expect(snapshot.error).toBeNull();
    controller.destroy();
  });

  it('drops a recovery offer whose server capture is already discarded', async () => {
    // The "Send it" banner must never survive an explicit discard: a local
    // leftover whose server capture is discarded is deleted, not offered.
    const store = memoryStore();
    const clientId = '55555555-5555-4555-8555-555555555555';
    await store.putMeta({
      clientId,
      serverId: SERVER,
      kind: 'note',
      mimeType: 'audio/webm;codecs=opus',
      deviceLabel: null,
      startedAt: '2026-12-16T10:00:00.000Z',
      state: 'recording',
      segment: 0,
      nextLocalSeq: 2,
      highestSeq: 1,
      savedThroughMs: 0,
      totalSpeechMs: 6000,
      updatedAt: 0,
    });
    await store.putChunk({
      key: `${clientId}:0`,
      clientId,
      seq: 0,
      segment: 0,
      startMs: 0,
      durationMs: 6000,
      speechMs: 6000,
      blob: new Blob(['a'], { type: 'audio/webm' }),
      createdAt: '2026-12-16T10:00:00.000Z',
    });
    const api = fakeApi({
      async getCapture() {
        return serverCapture({ client_id: clientId, state: 'discarded' });
      },
    });
    const controller = new CaptureController({ api, store });
    await controller.checkRecovery();
    expect(controller.getSnapshot().recovery).toHaveLength(0);
    expect(await store.listChunks(clientId)).toHaveLength(0);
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

  it('shows the failure line when the transcription failed', () => {
    const controller = new CaptureController({ api: fakeApi(), store: memoryStore() });
    const watch = controller as unknown as {
      watchServerStatus: (serverId: string, capture: ServerCapture) => void;
    };
    watch.watchServerStatus(
      SERVER,
      serverCapture({
        state: 'finalized',
        transcription: 'failed',
        transcription_failure: '404 page not found',
      }),
    );
    const text = describeServerStatus(controller.getSnapshot().serverStatus);
    expect(text).toContain('This voice note could not be processed: 404 page not found');
    // The pending text is gone: the note is failed, not still finishing.
    expect(text).not.toContain('still finishing the transcript');
    controller.destroy();
  });

  it('names the failure even when the server gave no reason', () => {
    const text = describeServerStatus({
      state: 'finalized',
      audioProblem: null,
      transcription: 'failed',
      transcriptionFailure: null,
      reply: null,
    });
    expect(text).toContain('could not be processed');
    expect(text).toContain('try again');
  });

  it('keeps watching a finalized note until its transcript finishes or fails', async () => {
    // The dock used to stop polling at finalize and keep saying "still
    // finishing the transcript" forever; the job's real state drives it now,
    // so the pending text clears when the transcript is done.
    const queued = serverCapture({ state: 'finalized', transcription: 'queued' });
    const running = serverCapture({ state: 'finalized', transcription: 'running' });
    const done = serverCapture({ state: 'finalized', transcription: 'done' });
    const sequence = [queued, running, done];
    let poll = 0;
    const api = fakeApi({
      async getCapture() {
        const next = sequence[Math.min(poll, sequence.length - 1)] ?? done;
        poll += 1;
        return next;
      },
    });
    const controller = new CaptureController({ api, store: memoryStore(), serverPollMs: 10 });
    const watch = controller as unknown as {
      watchServerStatus: (serverId: string, capture: ServerCapture) => void;
    };
    watch.watchServerStatus(SERVER, queued);
    expect(describeServerStatus(controller.getSnapshot().serverStatus)).toContain(
      'still finishing the transcript',
    );
    await waitFor(() => controller.getSnapshot().serverStatus?.transcription === 'done');
    expect(describeServerStatus(controller.getSnapshot().serverStatus)).toBeNull();
    controller.destroy();
  });

  it('keeps watching a review session until the director reply arrives', async () => {
    // Seen live 2026-12-19: the dock said "Sent to the director." and then
    // nothing, while the director's reply went only to the conversation. A
    // review session that finalized without a reply keeps the watch alive;
    // the reply lands in the snapshot when the workflow wrote it.
    const reply = {
      message_id: 'm-reply-1',
      text: 'Recorded your review notes.',
      project_id: null,
    };
    const waiting = serverCapture({ kind: 'review', state: 'finalized', transcription: 'done' });
    let poll = 0;
    const api = fakeApi({
      async getCapture() {
        poll += 1;
        return poll >= 2 ? { ...waiting, reply } : waiting;
      },
    });
    const controller = new CaptureController({ api, store: memoryStore(), serverPollMs: 10 });
    const watch = controller as unknown as {
      watchServerStatus: (serverId: string, capture: ServerCapture) => void;
    };
    watch.watchServerStatus(SERVER, waiting);
    expect(controller.getSnapshot().serverStatus?.reply).toBeNull();
    await waitFor(() => controller.getSnapshot().serverStatus?.reply?.text === reply.text);
    expect(poll, 'the reply arrived through polling').toBeGreaterThanOrEqual(2);
    const pollsAtReply = poll;
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(poll, 'polling stops once the reply is shown').toBe(pollsAtReply);
    controller.destroy();
  });

  it('does not wait for a reply on a note or a failed review session', async () => {
    // A voice note has no director reply; a failed review session ends the
    // wait with the "Try again" press instead of polling forever.
    let polls = 0;
    const api = fakeApi({
      async getCapture() {
        polls += 1;
        return serverCapture({ state: 'finalized', transcription: 'done' });
      },
    });
    const controller = new CaptureController({ api, store: memoryStore(), serverPollMs: 10 });
    const watch = controller as unknown as {
      watchServerStatus: (serverId: string, capture: ServerCapture) => void;
    };
    watch.watchServerStatus(SERVER, serverCapture({ state: 'finalized', transcription: 'done' }));
    watch.watchServerStatus(
      SERVER,
      serverCapture({
        kind: 'review',
        state: 'finalized',
        transcription: 'failed',
        transcription_failure: 'boom',
      }),
    );
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(polls, 'neither case polls for a reply').toBe(0);
    expect(controller.getSnapshot().serverStatus?.reply).toBeNull();
    controller.destroy();
  });

  it('retries a failed transcription and returns to the pending text', async () => {
    const retried: string[] = [];
    const queued = serverCapture({
      state: 'finalized',
      transcription: 'queued',
      transcription_failure: null,
    });
    const api = fakeApi({
      async retryCapture(captureId) {
        retried.push(captureId);
        return { ...queued, id: captureId };
      },
      async getCapture(captureId) {
        return { ...queued, id: captureId };
      },
    });
    const controller = new CaptureController({ api, store: memoryStore(), serverPollMs: 10 });
    const watch = controller as unknown as {
      watchServerStatus: (serverId: string, capture: ServerCapture) => void;
    };
    watch.watchServerStatus(
      SERVER,
      serverCapture({
        state: 'finalized',
        transcription: 'failed',
        transcription_failure: '404 page not found',
      }),
    );
    expect(describeServerStatus(controller.getSnapshot().serverStatus)).toContain(
      'could not be processed',
    );
    await controller.retryTranscription();
    expect(retried).toEqual([SERVER]);
    expect(describeServerStatus(controller.getSnapshot().serverStatus)).toContain(
      'still finishing the transcript',
    );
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
