/**
 * Seam to the capture slice (src/capture/controller.ts and src/capture/context.ts).
 *
 * Those modules are owned by the capture worker and did not exist when this
 * screen was built, so the review screen codes against this small local
 * interface instead of importing them directly. When the capture slice lands,
 * its bootstrap registers the real implementations here (or this file is
 * replaced by direct imports); nothing else in review/ needs to change.
 *
 * Contract: docs/contracts/capture-api.md "Context events" — type is one of
 * candidate, revision, playhead, scene, play, pause, seek, panel, card;
 * payload is a JSON object; at_ms is recording time (attached by capture).
 */

export type ReviewContextType =
  'candidate' | 'revision' | 'playhead' | 'scene' | 'play' | 'pause' | 'seek' | 'panel' | 'card';

export interface CaptureContextApi {
  recordContext(type: ReviewContextType, payload: Record<string, unknown>): void;
}

export interface CaptureSessionSnapshot {
  recording: boolean;
  /** 0..1 live input level; -1 when unknown. */
  level: number;
  /** True when the level has crossed the speech threshold recently. */
  micOk: boolean;
}

export interface CaptureSession {
  subscribe(listener: () => void): () => void;
  getSnapshot(): CaptureSessionSnapshot;
  start(): void;
  stop(): void;
  pause(): void;
}

const NOOP_CONTEXT: CaptureContextApi = { recordContext: () => {} };

let contextApi: CaptureContextApi = NOOP_CONTEXT;
let session: CaptureSession | null = null;

/** Register the capture slice's context recorder (idempotent). */
export function setCaptureContextApi(api: CaptureContextApi): void {
  contextApi = api;
}

export function getCaptureContextApi(): CaptureContextApi {
  return contextApi;
}

/** Register the capture slice's session store, if any. */
export function setCaptureSession(next: CaptureSession | null): void {
  session = next;
}

export function getCaptureSession(): CaptureSession | null {
  return session;
}

/**
 * Record a review context event. No-ops until the capture slice registers
 * its implementation; the review screen calls this on candidate, revision,
 * play, pause, seek, scene and panel changes (handoff "Context while
 * reviewing").
 */
export function recordContext(type: ReviewContextType, payload: Record<string, unknown>): void {
  contextApi.recordContext(type, payload);
}
