/**
 * Crash recovery (handoff requirement 5): on load, find unfinished local
 * captures (chunks in IndexedDB that were never acked) and server captures
 * flagged interrupted=true, and offer "A recording from 5:18 PM was
 * interrupted · 11:20 saved" with Send / Discard. Never silently drop one.
 *
 * Web Locks keep a second open tab from mistaking an active recording in
 * another tab for a crash: while recording, the controller holds the lock
 * `studio-capture:<clientId>`; recovery skips locked client ids.
 */

import { type CaptureApi, CaptureApiError } from './api';
import type { CaptureStore } from './store';
import type { IncompleteGap, RecoveryOfferItem, ServerCapture } from './types';

export const RECORDING_LOCK_PREFIX = 'studio-capture:';

/** Offers need at least this much audio; shorter ones are deleted quietly. */
export const MIN_RECOVERABLE_MS = 1_000;

export interface LockStatus {
  /** True when Web Locks says a live tab holds this capture's recording lock. */
  held: boolean;
  /** False when the browser has no Web Locks support (assume not held). */
  supported: boolean;
}

export async function isRecordingLockHeld(clientId: string): Promise<LockStatus> {
  if (typeof navigator === 'undefined' || !navigator.locks?.query) {
    return { held: false, supported: false };
  }
  try {
    const query = await navigator.locks.query();
    const held = (query.held ?? []).some(
      (lock) => lock.name === `${RECORDING_LOCK_PREFIX}${clientId}`,
    );
    return { held, supported: true };
  } catch {
    return { held: false, supported: false };
  }
}

/**
 * Hold a Web Lock for the duration of a recording. Resolves with a release
 * function; without Web Locks support it is a no-op.
 */
export async function acquireRecordingLock(clientId: string): Promise<() => void> {
  if (typeof navigator === 'undefined' || !navigator.locks?.request) return () => undefined;
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  void navigator.locks
    .request(`${RECORDING_LOCK_PREFIX}${clientId}`, () => gate)
    .catch(() => undefined);
  return release;
}

export interface RecoveryOptions {
  api: CaptureApi;
  store: CaptureStore;
}

/**
 * Merge local unfinished captures with server-side interrupted ones.
 * A local capture with pending chunks is offered once even if the server
 * also lists it as interrupted.
 */
export async function findRecoverable(options: RecoveryOptions): Promise<RecoveryOfferItem[]> {
  const { api, store } = options;
  const offers: RecoveryOfferItem[] = [];
  const seen = new Set<string>();

  // Server-side view: captures stuck in recording with no recent activity.
  let serverCaptures: ServerCapture[] = [];
  try {
    const listing = await api.listCaptures({ state: 'recording', interrupted: true });
    serverCaptures = listing.captures;
  } catch {
    // Offline at load: only local offers are possible.
  }

  for (const capture of serverCaptures) {
    seen.add(capture.client_id);
    const lock = await isRecordingLockHeld(capture.client_id);
    if (lock.held) continue; // another live tab is recording it
    const localChunks = await store.listChunks(capture.client_id);
    const localMs = localChunks.reduce((sum, chunk) => sum + chunk.durationMs, 0);
    const knownMs = Math.max(capture.saved_through_ms, localMs);
    if (knownMs < MIN_RECOVERABLE_MS) {
      // Less than a second of audio: delete quietly, never offer it.
      await api.discard(capture.id).catch(() => undefined);
      await api.purgeAudio(capture.id).catch(() => undefined);
      await store.deleteCapture(capture.client_id).catch(() => undefined);
      continue;
    }
    offers.push({
      clientId: capture.client_id,
      serverId: capture.id,
      startedAt: capture.started_at,
      savedThroughMs: knownMs,
      hasLocalChunks: localChunks.length > 0,
      source: localChunks.length > 0 ? 'local' : 'server',
    });
  }

  // Local view: unfinished captures whose chunks never made it to the server
  // (the server may not even know about them if creation failed offline).
  const metas = await store.listMeta();
  for (const meta of metas) {
    if (meta.state !== 'recording' && meta.state !== 'stopping') continue;
    if (seen.has(meta.clientId)) continue;
    const lock = await isRecordingLockHeld(meta.clientId);
    if (lock.held) continue;
    // A capture the server already discarded is gone for good: drop the
    // local leftovers instead of offering "Send it" forever (walk item #1).
    if (meta.serverId) {
      const server = await api.getCapture(meta.serverId).catch(() => null);
      if (server?.state === 'discarded') {
        await store.deleteCapture(meta.clientId).catch(() => undefined);
        continue;
      }
    }
    const localChunks = await store.listChunks(meta.clientId);
    if (localChunks.length === 0 && meta.serverId === null) continue; // nothing to save
    const localMs = localChunks.reduce((sum, chunk) => sum + chunk.durationMs, 0);
    let knownMs = Math.max(meta.savedThroughMs, localMs);
    if (knownMs < MIN_RECOVERABLE_MS && meta.serverId && localChunks.length === 0) {
      const server = await api.getCapture(meta.serverId).catch(() => null);
      if (server) knownMs = Math.max(knownMs, server.saved_through_ms);
    }
    if (knownMs < MIN_RECOVERABLE_MS) {
      if (meta.serverId) {
        await api.discard(meta.serverId).catch(() => undefined);
        await api.purgeAudio(meta.serverId).catch(() => undefined);
      }
      await store.deleteCapture(meta.clientId).catch(() => undefined);
      continue;
    }
    offers.push({
      clientId: meta.clientId,
      serverId: meta.serverId,
      startedAt: meta.startedAt,
      savedThroughMs: knownMs,
      hasLocalChunks: localChunks.length > 0,
      source: 'local',
    });
  }

  return offers.sort((a, b) => (a.startedAt < b.startedAt ? 1 : -1));
}

export type FinalizeOutcome =
  | { status: 'finalized'; capture: ServerCapture }
  | { status: 'gaps'; gap: IncompleteGap }
  | { status: 'error'; error: CaptureApiError };

/**
 * Finalize a recovery send. If the server answers 409 incomplete and the
 * missing chunks are no longer in IndexedDB, report the gap so the UI can
 * offer "Send what was saved" (accept_gaps) — which the caller may only
 * trigger from an explicit owner tap, never automatically.
 */
export async function finalizeRecovery(
  options: RecoveryOptions & { clientId: string; serverId: string | null; lastSeq: number },
  acceptGaps = false,
): Promise<FinalizeOutcome> {
  const { api, store, clientId, serverId, lastSeq } = options;
  if (!serverId) {
    return {
      status: 'error',
      error: new CaptureApiError('no_server_capture', 'capture was never created', 0),
    };
  }
  try {
    const capture = await api.finalize(serverId, lastSeq, acceptGaps);
    return { status: 'finalized', capture };
  } catch (error) {
    if (error instanceof CaptureApiError && error.code === 'incomplete') {
      const details = error.details as { missing_seqs?: unknown };
      const missingSeqs = Array.isArray(details.missing_seqs)
        ? (details.missing_seqs as number[])
        : [];
      const local = await store.listChunks(clientId);
      const localSeqs = new Set(local.map((chunk) => chunk.seq));
      const unrecoverable = missingSeqs.filter((seq) => !localSeqs.has(seq));
      if (unrecoverable.length > 0) {
        const avgMs =
          local.length > 0
            ? Math.round(local.reduce((sum, chunk) => sum + chunk.durationMs, 0) / local.length)
            : 3_000;
        return {
          status: 'gaps',
          gap: { missingSeqs: unrecoverable, missingMs: unrecoverable.length * avgMs },
        };
      }
      // Missing chunks are still local: the caller should retry the upload.
      return {
        status: 'error',
        error: new CaptureApiError(
          'incomplete_local',
          'chunks are still on this device; retry the upload',
          409,
          error.details,
        ),
      };
    }
    return {
      status: 'error',
      error: error instanceof CaptureApiError ? error : new CaptureApiError('unknown', 'failed', 0),
    };
  }
}
