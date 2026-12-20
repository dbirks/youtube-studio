/**
 * Shared types for the speech-capture engine (no React in here).
 * Mirrors docs/contracts/capture-api.md.
 */

export type CaptureKind = 'note' | 'review';

/** Client controller states (task spec). */
export type CaptureState =
  | 'idle'
  | 'requesting'
  | 'recording'
  | 'silent_warning'
  | 'auto_paused'
  | 'paused'
  | 'stopping'
  | 'sent'
  | 'nothing_heard'
  | 'error';

/** Local lifecycle of a capture record in IndexedDB. */
export type LocalCaptureState = 'recording' | 'stopping' | 'finished' | 'discarded';

export interface CaptureMeta {
  /** Stable per-recording uuid; the server's idempotency key. */
  clientId: string;
  /** Server capture id once POST /api/captures succeeded. */
  serverId: string | null;
  kind: CaptureKind;
  mimeType: string;
  deviceLabel: string | null;
  /** RFC3339 when the recording started. */
  startedAt: string;
  state: LocalCaptureState;
  /** MediaRecorder instances for this capture, counting from 0. */
  segment: number;
  /** Lowest local chunk seq not yet stored/acked. */
  nextLocalSeq: number;
  /** Highest seq handed to the server (finalize last_seq candidate). */
  highestSeq: number;
  /** Contiguous server-acked recording ms (contract saved_through_ms). */
  savedThroughMs: number;
  /** Client-detected speech ms across all chunks. */
  totalSpeechMs: number;
  /** Epoch ms of the last meta update. */
  updatedAt: number;
}

export interface ChunkRecord {
  /** `${clientId}:${seq}` */
  key: string;
  clientId: string;
  seq: number;
  segment: number;
  /** Recording ms of the chunk start (pauses excluded). */
  startMs: number;
  durationMs: number;
  /** Speech ms the client level meter detected inside this chunk. */
  /** Null: not known, the server must not conclude "no speech" from it. */
  speechMs: number | null;
  blob: Blob;
  createdAt: string;
}

export type ContextEventType =
  'candidate' | 'revision' | 'playhead' | 'scene' | 'play' | 'pause' | 'seek' | 'panel' | 'card';

export interface ContextEventRecord {
  /** `${clientId}:${clientSeq}` */
  key: string;
  clientId: string;
  clientSeq: number;
  /** Recording ms when the event happened (pauses excluded). */
  atMs: number;
  type: ContextEventType;
  payload: Record<string, unknown>;
}

export interface AudioProblem {
  code: string;
  message: string;
}

/** The director's reply to a review session (capture payload "reply"). */
export interface CaptureReply {
  message_id: string;
  text: string;
  project_id: string | null;
}

/** Server capture object (contract). */
export interface ServerCapture {
  id: string;
  client_id: string;
  kind: CaptureKind;
  state: 'recording' | 'processing' | 'finalized' | 'no_speech' | 'discarded';
  mime_type: string;
  device_label: string | null;
  started_at: string;
  last_activity_at: string;
  finalized_at: string | null;
  next_seq: number;
  saved_through_ms: number;
  missing_seqs: number[];
  highest_seq?: number;
  interrupted: boolean;
  /**
   * The transcription job's real state: null until finalize creates the job,
   * "queued" after a Retry press re-queued a failed job, "failed" with a
   * one-line reason in `transcription_failure`.
   */
  transcription: 'pending' | 'queued' | 'running' | 'done' | 'failed' | null;
  /** One-line reason when the transcription job failed; null otherwise. */
  transcription_failure: string | null;
  audio_problem: AudioProblem | null;
  /**
   * The director's reply to a review session once the workflow wrote it;
   * null until it arrives (and absent on servers before the field existed).
   */
  reply?: CaptureReply | null;
}

export interface PutChunkResponse {
  seq: number;
  duplicate: boolean;
  next_seq: number;
  saved_through_ms: number;
  missing_seqs: number[];
}

export interface AudioDeviceInfo {
  deviceId: string;
  label: string;
}

export interface RecoveryOfferItem {
  clientId: string;
  serverId: string | null;
  /** When the recording started (local wall clock or server started_at). */
  startedAt: string;
  /** Recording ms known saved (server contiguous run, else local). */
  savedThroughMs: number;
  /** True when local chunks still exist that the server never acked. */
  hasLocalChunks: boolean;
  source: 'local' | 'server';
}

export interface IncompleteGap {
  missingSeqs: number[];
  /** Rough ms estimate of what is missing (missing chunks x chunk size). */
  missingMs: number;
}
