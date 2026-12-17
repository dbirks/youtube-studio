/**
 * Context events (handoff requirement 7): while recording, the review screen
 * records what David was looking at — candidate, revision, playhead, scene,
 * play/pause/seek, panel, card — anchored to recording time (at_ms, pauses
 * excluded). Events persist in IndexedDB immediately and upload in batches;
 * the server dedupes by (capture_id, client_seq), so retries are safe.
 */

import { type CaptureApi, eventToWire } from './api';
import type { CaptureStore } from './store';
import type { ContextEventRecord, ContextEventType } from './types';

export interface ContextRecorderOptions {
  api: CaptureApi;
  store: CaptureStore;
  /** Returns the active capture's client id, or null when nothing is active. */
  activeClientId: () => string | null;
  /** Server capture id; events can only upload once it exists. */
  activeServerId: () => string | null;
  /** Recording ms right now (pauses excluded). */
  recordingMs: () => number;
  /** How many events to send per batch. */
  batchSize?: number;
  onFlushed?: (result: { accepted: number; duplicates: number }) => void;
  onFlushError?: (error: unknown) => void;
}

export interface ContextRecorder {
  /** Append one context event at the current recording time. */
  record(type: ContextEventType, payload: Record<string, unknown>): Promise<void>;
  /** Upload pending events; resolves when the queue is empty or errored. */
  flush(): Promise<void>;
  /** Number of events waiting to upload. */
  pendingCount(clientId: string): Promise<number>;
}

export function createContextRecorder(options: ContextRecorderOptions): ContextRecorder {
  const batchSize = options.batchSize ?? 20;
  let flushing = false;
  // Monotonic per-client counter. It must not be derived from the store:
  // flush() deletes uploaded events, so reading the store would hand out a
  // duplicate seq and the server would silently dedupe the event away.
  const lastIssuedSeq = new Map<string, number>();

  const nextClientSeq = (clientId: string): number => {
    const next = (lastIssuedSeq.get(clientId) ?? -1) + 1;
    lastIssuedSeq.set(clientId, next);
    return next;
  };

  const flush = async (): Promise<void> => {
    if (flushing) return;
    const clientId = options.activeClientId();
    const serverId = options.activeServerId();
    if (!clientId || !serverId) return;
    flushing = true;
    try {
      for (;;) {
        const pending = await options.store.listEvents(clientId);
        if (pending.length === 0) return;
        const batch = pending.slice(0, batchSize);
        try {
          const result = await options.api.addEvents(
            serverId,
            batch.map((event) => eventToWire(event)),
          );
          await options.store.deleteEvents(
            clientId,
            batch.map((event) => event.clientSeq),
          );
          options.onFlushed?.(result);
        } catch {
          // Offline or server busy: keep the events, retry on the next flush
          // (online wake / flush call). Never drop an event silently.
          options.onFlushError?.(new Error('context events flush failed'));
          return;
        }
      }
    } finally {
      flushing = false;
    }
  };

  return {
    async record(type, payload) {
      const clientId = options.activeClientId();
      if (!clientId) return;
      const clientSeq = nextClientSeq(clientId);
      const event: ContextEventRecord = {
        key: `${clientId}:${clientSeq}`,
        clientId,
        clientSeq,
        atMs: Math.round(options.recordingMs()),
        type,
        payload,
      };
      await options.store.putEvent(event);
      // Fire-and-forget batch upload; failures stay local and retry.
      void flush();
    },
    flush,
    async pendingCount(clientId) {
      const pending = await options.store.listEvents(clientId);
      return pending.length;
    },
  };
}
