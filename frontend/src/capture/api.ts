/**
 * Typed client for the capture endpoints (docs/contracts/capture-api.md).
 *
 * The fetch function is injectable so unit tests can drive the engine
 * without a network. Errors are thrown as CaptureApiError with the
 * contract's snake_case codes (chunk_conflict, incomplete, ...).
 */

import type { CaptureKind, ContextEventRecord, PutChunkResponse, ServerCapture } from './types';

export class CaptureApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details: Record<string, unknown>;

  constructor(
    code: string,
    message: string,
    status: number,
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = 'CaptureApiError';
    this.code = code;
    this.status = status;
    this.details = details;
  }
}

export type FetchLike = (url: string, init?: RequestInit) => Promise<Response>;

export interface ChunkHeaders {
  sha256: string;
  segment: number;
  startMs: number;
  durationMs: number;
  speechMs: number | null;
}

export interface CaptureApi {
  createCapture(body: {
    client_id: string;
    kind: CaptureKind;
    mime_type: string;
    device_label?: string | null;
    started_at: string;
  }): Promise<ServerCapture>;
  getCapture(captureId: string): Promise<ServerCapture>;
  listCaptures(params?: {
    state?: string;
    interrupted?: boolean;
  }): Promise<{ captures: ServerCapture[] }>;
  putChunk(
    captureId: string,
    seq: number,
    body: Blob,
    headers: ChunkHeaders,
    /** Aborts the request when the owner discards the recording (walk item #1). */
    signal?: AbortSignal,
  ): Promise<PutChunkResponse>;
  addEvents(
    captureId: string,
    events: Array<{ client_seq: number; at_ms: number; type: string; payload: unknown }>,
  ): Promise<{ accepted: number; duplicates: number }>;
  finalize(captureId: string, lastSeq: number, acceptGaps?: boolean): Promise<ServerCapture>;
  discard(captureId: string): Promise<ServerCapture>;
  /** Re-queue a failed transcription; 202 with the capture back to "queued". */
  retryCapture(captureId: string): Promise<ServerCapture>;
  purgeAudio(captureId: string): Promise<void>;
}

interface ErrorBody {
  error?: { code?: unknown; message?: unknown } & Record<string, unknown>;
}

async function toApiError(response: Response): Promise<CaptureApiError> {
  let body: ErrorBody | null = null;
  try {
    body = (await response.json()) as ErrorBody;
  } catch {
    body = null;
  }
  const error = body?.error;
  const { code: rawCode, message: rawMessage, ...rest } = error ?? {};
  const code = typeof rawCode === 'string' ? rawCode : `http_${response.status}`;
  const message =
    typeof rawMessage === 'string' && rawMessage.length > 0
      ? rawMessage
      : `Request failed with status ${response.status}`;
  return new CaptureApiError(code, message, response.status, rest);
}

async function json<T>(response: Response): Promise<T> {
  if (!response.ok) throw await toApiError(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

/**
 * Build the capture API against `/api` on the current origin (the Vite dev
 * server proxies it; production serves both from the same origin).
 */
export function createCaptureApi(
  fetchFn: FetchLike = (url, init) => fetch(url, init),
  basePath = '/api',
): CaptureApi {
  const url = (path: string) => `${basePath}${path}`;

  return {
    async createCapture(body) {
      const response = await fetchFn(url('/captures'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      return json<ServerCapture>(response);
    },
    async getCapture(captureId) {
      const response = await fetchFn(url(`/captures/${captureId}`));
      return json<ServerCapture>(response);
    },
    async listCaptures(params = {}) {
      const query = new URLSearchParams();
      if (params.state) query.set('state', params.state);
      if (params.interrupted !== undefined) query.set('interrupted', String(params.interrupted));
      const suffix = query.toString();
      const response = await fetchFn(url(`/captures${suffix ? `?${suffix}` : ''}`));
      return json<{ captures: ServerCapture[] }>(response);
    },
    async putChunk(captureId, seq, body, headers, signal) {
      const response = await fetchFn(url(`/captures/${captureId}/chunks/${seq}`), {
        method: 'PUT',
        signal,
        headers: {
          'X-Chunk-Sha256': headers.sha256,
          'X-Chunk-Segment': String(headers.segment),
          'X-Chunk-Start-Ms': String(headers.startMs),
          'X-Chunk-Duration-Ms': String(headers.durationMs),
          ...(headers.speechMs === null ? {} : { 'X-Chunk-Speech-Ms': String(headers.speechMs) }),
        },
        body,
      });
      return json<PutChunkResponse>(response);
    },
    async addEvents(captureId, events) {
      const response = await fetchFn(url(`/captures/${captureId}/events`), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ events }),
      });
      return json<{ accepted: number; duplicates: number }>(response);
    },
    async finalize(captureId, lastSeq, acceptGaps = false) {
      const response = await fetchFn(url(`/captures/${captureId}/finalize`), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ last_seq: lastSeq, accept_gaps: acceptGaps }),
      });
      return json<ServerCapture>(response);
    },
    async discard(captureId) {
      const response = await fetchFn(url(`/captures/${captureId}/discard`), { method: 'POST' });
      return json<ServerCapture>(response);
    },
    async retryCapture(captureId) {
      const response = await fetchFn(url(`/captures/${captureId}/retry`), { method: 'POST' });
      return json<ServerCapture>(response);
    },
    async purgeAudio(captureId) {
      const response = await fetchFn(url(`/captures/${captureId}/audio`), { method: 'DELETE' });
      if (!response.ok) throw await toApiError(response);
    },
  };
}

/** Convert a stored context event into the wire shape. */
export function eventToWire(event: ContextEventRecord) {
  return {
    client_seq: event.clientSeq,
    at_ms: event.atMs,
    type: event.type,
    payload: event.payload,
  };
}
