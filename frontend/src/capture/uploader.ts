/**
 * Chunk uploader: in-order PUTs with SHA-256 headers, exponential backoff
 * (0.5 s doubling to 15 s) with jitter, one request in flight at a time,
 * waking immediately on the `online` event (which also resets the schedule),
 * resuming from the server's next_seq, and treating duplicates as acks.
 *
 * Retryable failures — including the resume GET — back off inside run()
 * instead of throwing to the caller: an offline page must not spin (the
 * capture fault fired 194 requests in ~10 s while audio stayed local).
 *
 * A 409 chunk_conflict surfaces as an error and NEVER drops local data.
 * A 410 (capture_discarded, audio_purged) is the opposite: the server no
 * longer wants the capture, so the chunk is treated as done and the run
 * ends quietly (walk item #1). Aborting the run signal ends it the same
 * way — that is what Discard uses to cancel in-flight uploads.
 *
 * crypto.subtle needs a secure context; we check up front and report a
 * clear message instead of failing obscurely later.
 */

import { type CaptureApi, CaptureApiError } from './api';
import type { CaptureStore } from './store';
import type { PutChunkResponse } from './types';

export const BACKOFF_BASE_MS = 500;
export const BACKOFF_MAX_MS = 15_000;

export interface UploaderOptions {
  api: CaptureApi;
  store: CaptureStore;
  clientId: string;
  /** Server capture id; fetched from meta when null. */
  serverId: string | null;
  /** Injectable for tests. */
  sleep?: (ms: number) => Promise<void>;
  random?: () => number;
  now?: () => number;
  onOnline?: (listener: () => void) => () => void;
  onProgress?: (progress: UploaderProgress) => void;
  /** Keep acked chunks locally (used while nothing has been heard yet, so Listen/Send anyway can reuse them). */
  retainAckedChunks?: () => boolean;
}

export interface UploaderProgress {
  /** Chunks stored locally but not yet acked (ms of recording time). */
  pendingMs: number;
  pendingChunks: number;
  /** Contiguous server-acked recording ms. */
  savedThroughMs: number;
  /** Lowest local seq not yet acked. */
  nextLocalSeq: number;
}

export interface Uploader {
  /** True when the page is not a secure context (crypto.subtle missing). */
  secureContextError(): string | null;
  /**
   * Upload every un-acked chunk in seq order until the queue drains or a
   * fatal error (conflict / non-retryable) stops it. Resolves with the final
   * progress; rejects with CaptureApiError for fatal failures.
   */
  run(signal?: AbortSignal): Promise<UploaderProgress>;
  /** Current local backlog (ms and chunk count). */
  backlog(): Promise<{ pendingMs: number; pendingChunks: number }>;
  stop(): void;
}

export function insecureContextMessage(): string | null {
  if (typeof window === 'undefined') return null;
  const subtleAvailable = typeof crypto !== 'undefined' && !!crypto.subtle;
  if (window.isSecureContext && subtleAvailable) return null;
  return 'This page is not a secure context. Uploads need HTTPS (or localhost) because chunk hashes are computed with crypto.subtle. Open the app over HTTPS to record safely.';
}

async function sha256Hex(blob: Blob): Promise<string> {
  const bytes = await blob.arrayBuffer();
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, '0')).join('');
}

export function backoffDelay(attempt: number, random: () => number): number {
  const exponential = Math.min(BACKOFF_MAX_MS, BACKOFF_BASE_MS * 2 ** attempt);
  // Equal jitter: half fixed, half random, so retries do not synchronise.
  return Math.round(exponential / 2 + random() * (exponential / 2));
}

export function createUploader(options: UploaderOptions): Uploader {
  const { api, store, clientId } = options;
  const sleep = options.sleep ?? ((ms: number) => new Promise((r) => setTimeout(r, ms)));
  const random = options.random ?? Math.random;
  const listenOnline =
    options.onOnline ??
    ((listener: () => void) => {
      window.addEventListener('online', listener);
      return () => window.removeEventListener('online', listener);
    });

  let stopped = false;
  /** Wakes a sleeping backoff (set while a sleep is in flight). */
  let wakeSleep: (() => void) | null = null;
  let serverId = options.serverId;
  let savedThroughMs = 0;
  let startSeq = 0;

  const retainAcked = () => options.retainAckedChunks?.() ?? false;
  const pendingOf = <T extends { seq: number; durationMs: number }>(chunks: T[]): T[] =>
    chunks.filter((chunk) => chunk.seq >= startSeq);

  const emitProgress = async () => {
    if (!options.onProgress) return;
    const pending = pendingOf(await store.listChunks(clientId));
    options.onProgress({
      pendingMs: pending.reduce((sum, chunk) => sum + chunk.durationMs, 0),
      pendingChunks: pending.length,
      savedThroughMs,
      nextLocalSeq: pending.length > 0 ? (pending[0]?.seq ?? 0) : 0,
    });
  };

  const resolveServerId = async (): Promise<string> => {
    if (serverId) return serverId;
    const meta = await store.getMeta(clientId);
    if (meta?.serverId) {
      serverId = meta.serverId;
      return serverId;
    }
    throw new CaptureApiError('no_server_capture', 'capture was not created on the server', 0);
  };

  /** Resume: drop local chunks the server already has (seq < next_seq). */
  const resumeFromServer = async (): Promise<void> => {
    const id = await resolveServerId();
    const capture = await api.getCapture(id);
    serverId = id;
    savedThroughMs = capture.saved_through_ms;
    startSeq = capture.next_seq;
    const local = await store.listChunks(clientId);
    const acked = local.filter((chunk) => chunk.seq < capture.next_seq).map((chunk) => chunk.seq);
    if (acked.length > 0 && !retainAcked()) await store.deleteChunks(clientId, acked);
    await emitProgress();
  };

  const isRetryable = (error: unknown): boolean =>
    error instanceof CaptureApiError
      ? error.status === 0 || error.status >= 500 || error.code === 'network_error'
      : true;

  const run = async (signal?: AbortSignal): Promise<UploaderProgress> => {
    stopped = false;
    const insecure = insecureContextMessage();
    if (insecure) throw new CaptureApiError('insecure_context', insecure, 0);

    let attempt = 0;
    let needResume = true;
    // The browser's `online` event is the one thing that may shortcut the
    // schedule: it resets the attempt counter (the next delay is the base
    // again) and marks the resume stale. sleepUntil wakes any sleeping
    // retry at the same moment.
    const unlistenOnline = listenOnline(() => {
      attempt = 0;
      needResume = true;
    });

    try {
      for (;;) {
        if (stopped || signal?.aborted) break;
        if (needResume) {
          try {
            await resumeFromServer();
            needResume = false;
          } catch (error) {
            if (!isRetryable(error)) {
              await emitProgress();
              throw error;
            }
            // Offline or server unreachable: back off before the next
            // attempt. The audio stays in the store the whole time.
            await emitProgress();
            const resumeDelay = backoffDelay(attempt, random);
            attempt += 1;
            await sleepUntil(resumeDelay, signal);
            continue;
          }
        }
        const chunks = pendingOf(await store.listChunks(clientId));
        if (chunks.length === 0) break;
        const [chunk] = chunks;
        if (!chunk) break; // listChunks is seq-ordered: upload in order.
        let id: string;
        try {
          id = await resolveServerId();
        } catch (error) {
          if (!isRetryable(error)) {
            await emitProgress();
            throw error;
          }
          // The server capture does not exist (yet): wait for the controller
          // to create it, resuming through the normal path.
          needResume = true;
          await emitProgress();
          const missingDelay = backoffDelay(attempt, random);
          attempt += 1;
          await sleepUntil(missingDelay, signal);
          continue;
        }
        try {
          const sha256 = await sha256Hex(chunk.blob);
          const response: PutChunkResponse = await api.putChunk(
            id,
            chunk.seq,
            chunk.blob,
            {
              sha256,
              segment: chunk.segment,
              startMs: chunk.startMs,
              durationMs: chunk.durationMs,
              speechMs: chunk.speechMs,
            },
            signal,
          );
          // Ack (fresh or duplicate): the chunk is durable server-side.
          // While nothing has been heard yet, keep the local copy so Listen /
          // Send it anyway can still replay it; once speech arrives it drops.
          if (!retainAcked()) await store.deleteChunk(clientId, chunk.seq);
          startSeq = Math.max(startSeq, chunk.seq + 1, response.next_seq);
          savedThroughMs = response.saved_through_ms;
          attempt = 0;
          await emitProgress();
        } catch (error) {
          if (signal?.aborted || stopped) {
            // The owner discarded this recording (or stopped the uploader)
            // while the PUT was in flight: the upload is done for good.
            // Never surface the failure, never retry (walk item #1).
            await emitProgress();
            break;
          }
          if (error instanceof CaptureApiError && error.code === 'chunk_conflict') {
            // Never drop data: keep the chunk, surface the conflict.
            await emitProgress();
            throw error;
          }
          if (error instanceof CaptureApiError && error.status === 410) {
            // The server no longer wants this capture (capture_discarded,
            // audio_purged): a late chunk is treated as done. Drop it and
            // stop quietly instead of erroring on a discarded recording.
            await store.deleteChunk(clientId, chunk.seq).catch(() => undefined);
            await emitProgress();
            break;
          }
          if (!isRetryable(error)) {
            await emitProgress();
            throw error;
          }
          // One request in flight at a time: sleep, then retry the same
          // chunk. Only the online event re-runs the resume (needResume).
          const delay = backoffDelay(attempt, random);
          attempt += 1;
          await emitProgress();
          await sleepUntil(delay, signal);
        }
      }
    } finally {
      unlistenOnline();
    }

    const pending = pendingOf(await store.listChunks(clientId));
    return {
      pendingMs: pending.reduce((sum, item) => sum + item.durationMs, 0),
      pendingChunks: pending.length,
      savedThroughMs,
      nextLocalSeq: pending.length > 0 ? (pending[0]?.seq ?? 0) : 0,
    };
  };

  /** Sleep that wakes early when we are back online, stopped, or aborted. */
  const sleepUntil = (ms: number, signal?: AbortSignal): Promise<void> => {
    return new Promise((resolve) => {
      if (signal?.aborted) {
        resolve();
        return;
      }
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        if (wakeSleep === finish) wakeSleep = null;
        unlisten();
        signal?.removeEventListener('abort', onAbort);
        resolve();
      };
      wakeSleep = finish;
      const unlisten = listenOnline(finish);
      const onAbort = () => finish();
      signal?.addEventListener('abort', onAbort);
      void sleep(ms).then(finish);
    });
  };

  return {
    secureContextError: insecureContextMessage,
    run,
    async backlog() {
      const pending = pendingOf(await store.listChunks(clientId));
      return {
        pendingMs: pending.reduce((sum, chunk) => sum + chunk.durationMs, 0),
        pendingChunks: pending.length,
      };
    },
    stop() {
      stopped = true;
      // Wake a sleeping backoff so a stop never waits out the delay.
      wakeSleep?.();
    },
  };
}
