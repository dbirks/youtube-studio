/**
 * The capture controller: one store with subscribe/getSnapshot for
 * useSyncExternalStore. Owns the recorder, level meter, silence machine,
 * uploader, context recorder and recovery offers. No React in here.
 */

import { type CaptureApi, CaptureApiError, createCaptureApi } from './api';
import { type ContextRecorder, createContextRecorder } from './context';
import { createLevelMeter, type LevelMeter } from './level';
import {
  createRecorder,
  listAudioInputs,
  pickMimeType,
  type Recorder,
  type RecorderChunk,
} from './recorder';
import {
  acquireRecordingLock,
  finalizeRecovery,
  findRecoverable,
  isRecordingLockHeld,
} from './recovery';
import { createSilenceMachine, type SilenceMachine, type SilencePhase } from './silence';
import { type CaptureStore, idbStore } from './store';
import type {
  AudioDeviceInfo,
  AudioProblem,
  CaptureKind,
  CaptureMeta,
  CaptureReply,
  CaptureState,
  ChunkRecord,
  IncompleteGap,
  RecoveryOfferItem,
  ServerCapture,
} from './types';
import { createUploader, type Uploader } from './uploader';

export interface CaptureServerStatus {
  state: ServerCapture['state'];
  audioProblem: AudioProblem | null;
  transcription: ServerCapture['transcription'];
  /** One-line reason when the transcription job failed. */
  transcriptionFailure: string | null;
  /** The director's reply to a review session, once it has arrived. */
  reply: CaptureReply | null;
}

export interface CaptureSnapshot {
  state: CaptureState;
  /** What the live (or last) recording is for: a voice note or a review session. */
  kind: CaptureKind;
  elapsedMs: number;
  savedThroughMs: number;
  pendingMs: number;
  pendingChunks: number;
  level: number;
  micOk: boolean;
  silentForMs: number;
  silencePhase: SilencePhase;
  totalSpeechMs: number;
  deviceLabel: string | null;
  currentDeviceId: string | null;
  devices: AudioDeviceInfo[];
  mimeType: string;
  offline: boolean;
  /** Human-readable failure, with what to do next. */
  error: string | null;
  /** Plain-words explanation when an action cannot be done. */
  notice: string | null;
  /** Warning shown when a local write failed because browser storage is full. */
  storageWarning: string | null;
  /** Interrupted recordings waiting for a Send / Discard decision. */
  recovery: RecoveryOfferItem[];
  /** Set when finalize found chunks that are gone for good. */
  gap: (IncompleteGap & { clientId: string }) | null;
  /** The platform suspended recording while the tab was hidden. */
  suspendedNotice: boolean;
  /** Result summary once sent. */
  sent: { durationMs: number; savedThroughMs: number } | null;
  /** What the server says about the sent recording while this screen is open. */
  serverStatus: CaptureServerStatus | null;
  busy: boolean;
}

export interface CaptureControllerOptions {
  api?: CaptureApi;
  store?: CaptureStore;
  now?: () => number;
  tickMs?: number;
  silenceWarnAfterMs?: number;
  silenceAutoPauseAfterMs?: number;
  serverPollMs?: number;
}

const INITIAL_SNAPSHOT: CaptureSnapshot = {
  state: 'idle',
  kind: 'note',
  elapsedMs: 0,
  savedThroughMs: 0,
  pendingMs: 0,
  pendingChunks: 0,
  level: 0,
  micOk: false,
  silentForMs: 0,
  silencePhase: 'listening',
  totalSpeechMs: 0,
  deviceLabel: null,
  currentDeviceId: null,
  devices: [],
  mimeType: '',
  offline: typeof navigator !== 'undefined' ? !navigator.onLine : false,
  error: null,
  notice: null,
  storageWarning: null,
  recovery: [],
  gap: null,
  suspendedNotice: false,
  sent: null,
  serverStatus: null,
  busy: false,
};

function describeStartError(error: unknown): string {
  if (error instanceof CaptureApiError) return error.message;
  const name = error instanceof Error ? error.name : '';
  if (name === 'NotAllowedError' || name === 'SecurityError') {
    return 'Microphone access was blocked. Allow the microphone for this site in your browser settings (the lock or camera icon in the address bar), then try again.';
  }
  if (name === 'NotFoundError' || name === 'OverconstrainedError') {
    return 'No microphone was found. Connect one or check that another app is not holding it, then try again.';
  }
  if (name === 'NotReadableError') {
    return 'The microphone is busy in another app. Close it and try again.';
  }
  return `Could not start recording: ${error instanceof Error ? error.message : String(error)}`;
}

export const STORAGE_FULL_MESSAGE =
  "This browser's storage is full. Keep this page open until the note is saved.";

function isStorageFullError(error: unknown): boolean {
  const name =
    typeof error === 'object' && error !== null && 'name' in error
      ? (error as { name?: unknown }).name
      : '';
  return name === 'QuotaExceededError' || name === 'NS_ERROR_DOM_QUOTA_REACHED';
}

function plainAudioProblem(problem: AudioProblem): { title: string; body: string } {
  if (problem.code === 'undecodable') {
    return {
      title: 'None of the recording could be decoded',
      body: 'The raw audio is still kept, but no transcript can be made from it.',
    };
  }
  if (problem.code === 'partial_decode') {
    return {
      title: 'Part of the recording could not be decoded',
      body: 'The server kept everything it could read; some words may be missing from the transcript.',
    };
  }
  if (problem.code === 'duration_mismatch') {
    return {
      title: 'The saved audio is shorter than the recording',
      body: 'Some sound at the edges or in a gap could not be decoded; the rest is kept.',
    };
  }
  return {
    title: 'The server reported a problem with the recording',
    body: problem.message || 'The raw audio is still kept on the server.',
  };
}

/** Transcription states where the server is still working on the note. */
const TRANSCRIPTION_WAITING = new Set(['pending', 'queued', 'running']);

/**
 * True while the server still owes the client an update: the capture is
 * processing, or its transcription job is pending/queued/running. The sent
 * watch keeps polling through these so the pending text clears (or turns
 * into the failure line) without a page reload.
 */
function isServerWatchPending(capture: ServerCapture): boolean {
  return (
    capture.state === 'processing' ||
    (capture.transcription !== null && TRANSCRIPTION_WAITING.has(capture.transcription))
  );
}

/**
 * True while a review session still owes the dock the director's reply: it
 * finalized but no reply message is linked yet. The workflow writes the
 * reply after transcription, so the sent watch keeps polling through this
 * window; a failed transcription job ends the wait (the dock shows the
 * "Try again" press instead).
 */
function isReplyPending(capture: ServerCapture): boolean {
  return (
    capture.kind === 'review' &&
    capture.state === 'finalized' &&
    capture.transcription !== 'failed' &&
    capture.reply == null
  );
}

export function describeServerStatus(status: CaptureServerStatus | null): string | null {
  if (!status) return null;
  if (status.audioProblem) {
    const plain = plainAudioProblem(status.audioProblem);
    return `${plain.title}. ${plain.body}`;
  }
  if (status.state === 'processing') {
    return 'The server is still processing the recording. Keep this page open; the transcript will appear when it finishes.';
  }
  if (status.state === 'no_speech') {
    return 'The server heard no speech in the recording, so no transcript was made. The raw audio is still kept.';
  }
  if (status.state === 'discarded') {
    return 'The server discarded this recording, so no transcript will be made.';
  }
  if (status.state === 'finalized' && status.transcription === 'failed') {
    const detail = status.transcriptionFailure?.trim();
    return detail === undefined || detail === ''
      ? 'This voice note could not be processed. The recording is kept; you can try again.'
      : `This voice note could not be processed: ${detail}`;
  }
  if (
    status.state === 'finalized' &&
    status.transcription !== null &&
    TRANSCRIPTION_WAITING.has(status.transcription)
  ) {
    return 'The recording is saved; the server is still finishing the transcript.';
  }
  return null;
}

function describeUploadError(error: unknown): string {
  if (error instanceof CaptureApiError) {
    if (error.code === 'chunk_conflict') {
      return (
        'This recording conflicts with what the server already has. Nothing was deleted; ' +
        'try again, or discard to start over.'
      );
    }
    if (error.code === 'insecure_context' || error.status === 0) return error.message;
    return error.message;
  }
  return error instanceof Error && error.message
    ? error.message
    : 'Upload failed. Your audio is still on this device.';
}

export class CaptureController {
  private api: CaptureApi;
  private store: CaptureStore;
  private now: () => number;
  private tickMs: number;
  private serverPollMs: number;
  private silence: SilenceMachine;

  private snapshot: CaptureSnapshot = INITIAL_SNAPSHOT;
  private listeners = new Set<() => void>();

  private recorder: Recorder | null = null;
  private meter: LevelMeter | null = null;
  private uploader: Uploader | null = null;
  private context: ContextRecorder;
  private meta: CaptureMeta | null = null;
  private clientId: string | null = null;
  private releaseLock: (() => void) | null = null;
  private tickTimer: ReturnType<typeof setInterval> | null = null;
  private chunkWaiter: (() => void) | null = null;
  private pendingWrites = new Set<Promise<void>>();
  private pumpPromise: Promise<void> | null = null;
  private stopping = false;
  /** Cancels in-flight chunk uploads when the owner discards (walk item #1). */
  private uploadAbort: AbortController | null = null;
  /** True from the start of discard() until the session resets. */
  private discardRequested = false;
  private memoryChunks = new Map<string, ChunkRecord>();
  private captureTask: { clientId: string; promise: Promise<void> } | null = null;
  private sentServerId: string | null = null;
  private sentWatchTimer: ReturnType<typeof setTimeout> | null = null;
  private beforeUnloadHandler: ((event: BeforeUnloadEvent) => void) | null = null;
  private wakeLock: { release: () => Promise<void> } | null = null;
  private visibilityHandler: (() => void) | null = null;
  private onlineHandler: (() => void) | null = null;
  private offlineHandler: (() => void) | null = null;
  private deviceChangeHandler: (() => void) | null = null;

  constructor(options: CaptureControllerOptions = {}) {
    this.api = options.api ?? createCaptureApi();
    this.store = options.store ?? idbStore();
    this.now = options.now ?? (() => Date.now());
    this.tickMs = options.tickMs ?? 250;
    this.serverPollMs = options.serverPollMs ?? 2_000;
    this.silence = createSilenceMachine({
      warnAfterMs: options.silenceWarnAfterMs,
      autoPauseAfterMs: options.silenceAutoPauseAfterMs,
    });
    this.context = createContextRecorder({
      api: this.api,
      store: this.store,
      activeClientId: () => this.clientId,
      activeServerId: () => this.meta?.serverId ?? null,
      recordingMs: () => this.recorder?.elapsedMs() ?? 0,
    });
    this.attachNetworkListeners();
  }

  // ---- useSyncExternalStore surface ------------------------------------

  getSnapshot = (): CaptureSnapshot => this.snapshot;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  private set(patch: Partial<CaptureSnapshot>): void {
    this.snapshot = { ...this.snapshot, ...patch };
    this.listeners.forEach((listener) => {
      listener();
    });
  }

  /** Review-screen hook: anchor a context event to recording time. */
  recordContext = async (
    type: Parameters<ContextRecorder['record']>[0],
    payload: Record<string, unknown>,
  ): Promise<void> => {
    if (!this.clientId) {
      this.refuse('Context cannot be recorded: no recording is running.');
      return;
    }
    await this.context.record(type, payload);
  };

  /** Live recording milliseconds (e2e assertions align context events). */
  recordingMs = (): number => this.recorder?.elapsedMs() ?? this.snapshot.elapsedMs;

  /** Local capture id of the live session. */
  currentClientId = (): string | null => this.clientId;

  /** Server capture id of the live session, or of the last sent recording. */
  currentServerId = (): string | null => this.meta?.serverId ?? this.sentServerId;
  // ---- lifecycle --------------------------------------------------------

  /** Load interrupted recordings to offer (call once on mount). */
  async checkRecovery(): Promise<void> {
    try {
      const recovery = await findRecoverable({ api: this.api, store: this.store });
      this.set({ recovery });
    } catch {
      // Offline at load: nothing to check against the server yet.
    }
  }

  /**
   * Start a recording. `kind` is 'note' (a voice note from Home or the
   * capture screen) or 'review' (a talk-while-you-watch session from the
   * review or compare dock); the server stores it on the capture so the
   * director resolves remarks against context events (capture-api).
   */
  async start(deviceId?: string, kind: CaptureKind = 'note'): Promise<void> {
    if (this.snapshot.state === 'requesting') {
      this.refuse('Already asking for the microphone; wait for the browser prompt.');
      return;
    }
    if (this.isLive()) {
      this.refuse('A recording is already running. Stop or discard it first.');
      return;
    }
    this.stopServerWatch();
    this.sentServerId = null;
    this.discardRequested = false;
    this.uploadAbort = new AbortController();
    this.set({
      state: 'requesting',
      kind,
      error: null,
      notice: null,
      storageWarning: null,
      sent: null,
      gap: null,
      serverStatus: null,
      suspendedNotice: false,
    });
    if (typeof navigator !== 'undefined' && !window.isSecureContext) {
      this.set({
        state: 'error',
        error:
          'Browsers only allow microphone capture on HTTPS or localhost. Open this page over HTTPS (or localhost) to record.',
      });
      return;
    }
    const clientId = crypto.randomUUID();
    const mimeType = pickMimeType();
    this.clientId = clientId;
    this.meta = {
      clientId,
      serverId: null,
      kind,
      mimeType,
      deviceLabel: null,
      startedAt: new Date(this.now()).toISOString(),
      state: 'recording',
      segment: 0,
      nextLocalSeq: 0,
      highestSeq: -1,
      savedThroughMs: 0,
      totalSpeechMs: 0,
      updatedAt: this.now(),
    };
    if (this.meta) this.persistMeta(this.meta);
    try {
      this.recorder = createRecorder({
        onChunk: (chunk) => void this.onChunk(chunk),
        onTrackEnded: () => this.onTrackEnded(),
        takeSpeechMs: () => this.meter?.takeSpeechMs() ?? 0,
        mimeType,
      });
      const stream = await this.recorder.start(deviceId);
      this.meter = createLevelMeter(stream, this.now);
      this.meter.start();
      this.silence.reset();
      this.set({
        state: 'recording',
        mimeType,
        deviceLabel: this.recorder.deviceLabel(),
        currentDeviceId: this.recorder.deviceId(),
        elapsedMs: 0,
        savedThroughMs: 0,
        pendingMs: 0,
        pendingChunks: 0,
        totalSpeechMs: 0,
        sent: null,
        busy: false,
      });
      this.refreshDevices();
      this.updateMeta({ deviceLabel: this.recorder.deviceLabel() });
      this.releaseLock = await acquireRecordingLock(clientId);
      this.startTick();
      this.attachSessionListeners();
      void this.pump();
      void this.ensureServerCapture();
    } catch (error) {
      this.recorder?.stop().catch(() => undefined);
      this.recorder = null;
      this.meter?.stop();
      this.meter = null;
      this.clientId = null;
      this.meta = null;
      await this.deleteLocalCapture(clientId);
      this.set({ state: 'error', error: describeStartError(error) });
    }
  }

  pause(): void {
    if (!this.recorder || !this.isLive()) {
      this.refuse('Pause is not available: there is no live recording.');
      return;
    }
    if (this.snapshot.state === 'auto_paused') {
      this.refuse(
        'The recording paused itself after 30 seconds of silence. Tap Resume to continue.',
      );
      return;
    }
    if (this.snapshot.state === 'paused') {
      this.refuse('The recording is already paused.');
      return;
    }
    this.recorder.pause();
    this.set({ state: 'paused', notice: null });
  }

  resume(): void {
    if (!this.recorder || !this.isLive()) {
      this.refuse('Resume is not available: there is no live recording.');
      return;
    }
    if (this.snapshot.state === 'recording' || this.snapshot.state === 'silent_warning') {
      this.refuse('The recording is already running; there is nothing to resume.');
      return;
    }
    this.recorder.resume();
    this.meter?.resetSilenceTimer();
    this.silence.reset();
    this.set({ state: 'recording', silentForMs: 0, silencePhase: 'listening', notice: null });
  }

  /** "Keep listening" defers the warning but never cancels the auto-pause. */
  keepListening(): void {
    if (this.snapshot.state !== 'silent_warning') {
      this.refuse('There is no silence warning to keep listening for.');
      return;
    }
    this.silence.keepListening();
    this.set({ silencePhase: this.silence.phase(), notice: null });
  }

  async switchDevice(deviceId: string): Promise<void> {
    if (!this.recorder || !this.isLive()) {
      this.refuse('Switching microphone is not available: no recording is running.');
      return;
    }
    try {
      const stream = await this.recorder.switchDevice(deviceId);
      this.meter?.stop();
      this.meter = createLevelMeter(stream, this.now);
      this.meter.start();
      this.silence.reset();
      this.updateMeta({ deviceLabel: this.recorder.deviceLabel() });
      this.set({
        deviceLabel: this.recorder.deviceLabel(),
        currentDeviceId: this.recorder.deviceId(),
        silencePhase: 'listening',
        silentForMs: 0,
        notice: null,
      });
      void this.pump();
    } catch (error) {
      this.set({ error: describeStartError(error) });
    }
  }

  async stop(): Promise<void> {
    if (this.stopping) {
      this.refuse('Stop is already in progress; the note is still being sent.');
      return;
    }
    if (!this.recorder || !this.isLive()) {
      this.refuse('There is nothing to stop: no recording is running.');
      return;
    }
    this.stopping = true;
    this.set({ state: 'stopping', busy: true, error: null, notice: null });
    this.stopTick();
    this.detachSessionListeners();
    try {
      await this.recorder.stop();
      this.meter?.stop();
      await this.settleWrites();
      // Creation may still be waiting for the connection (started offline);
      // Stop waits until the server knows the capture, then uploads and finalizes.
      await this.ensureServerCapture();
      // A pump loop from the recording phase may still be in flight, and it
      // exits on `stopping` — possibly before seeing the last chunk write.
      await this.pumpPromise?.catch(() => undefined);
      await this.pump();
      await this.context.flush();
      const meta = this.meta;
      if (!meta) {
        this.set({
          state: 'error',
          busy: false,
          error:
            'The recording was lost before it could be sent. Nothing was saved; start a new recording.',
        });
        return;
      }
      if (meta.totalSpeechMs === 0) {
        // Nothing was heard: do not finalize. Keep the raw file until dismissed.
        if (meta.serverId) {
          await this.api.discard(meta.serverId).catch(() => undefined);
        }
        this.updateMeta({ state: 'finished' });
        await this.settleWrites();
        this.set({ state: 'nothing_heard', busy: false });
        return;
      }
      await this.sendCapture(meta.clientId, false);
    } catch (error) {
      this.set({
        state: 'error',
        busy: false,
        error:
          error instanceof Error && error.message
            ? error.message
            : 'Stopping failed. Your audio is still on this device.',
      });
    } finally {
      this.stopping = false;
    }
  }

  /** Explicit discard (owner confirmed in the UI). */
  async discard(): Promise<void> {
    if (this.stopping) {
      this.refuse('Stop is already sending this note; wait for it to finish.');
      return;
    }
    if (!this.meta && !this.recorder) {
      this.refuse('There is nothing to discard: no recording is running.');
      return;
    }
    if (this.recorder) {
      await this.recorder.stop().catch(() => undefined);
      this.meter?.stop();
    }
    this.stopping = true;
    this.discardRequested = true;
    this.stopTick();
    this.detachSessionListeners();
    await this.settleWrites();
    const clientId = this.clientId;
    const meta = this.meta;
    // Cancel in-flight chunk uploads first (walk item #1): a late server
    // answer — 409 for a race, 410 after the discard — must never surface
    // as an error on a recording the owner just threw away. The pump
    // settles quietly; the uploader's abort/410 branches cover whatever
    // still reaches the network.
    this.uploadAbort?.abort();
    this.uploader?.stop();
    await this.pumpPromise?.catch(() => undefined);
    this.uploader = null;
    if (meta?.serverId) {
      const discarded = await this.api
        .discard(meta.serverId)
        .then(() => true)
        .catch(() => false);
      if (discarded) {
        // "Discard for good": the raw files go with the state, not just the
        // flag. A failed discard keeps them; the recovery offer still works.
        await this.api.purgeAudio(meta.serverId).catch(() => undefined);
      }
    }
    if (clientId) {
      await this.deleteLocalCapture(clientId).catch(() => undefined);
    }
    this.stopping = false;
    this.resetSession();
    // Keep the aborted controller around: it stays aborted, so a pump loop
    // that outlives this call sees the signal and stays quiet.
    this.discardRequested = false;
    this.set({
      ...INITIAL_SNAPSHOT,
      offline: this.snapshot.offline,
      devices: this.snapshot.devices,
      // Offers for OTHER interrupted recordings survive the discard reset.
      recovery: this.snapshot.recovery,
    });
  }

  async retry(): Promise<void> {
    if (!this.meta) {
      this.refuse('There is nothing to retry: no recording is active.');
      return;
    }
    this.set({ error: null, notice: null });
    void this.pump();
    void this.ensureServerCapture();
  }

  // ---- internals --------------------------------------------------------

  private isLive(): boolean {
    const state = this.snapshot.state;
    return (
      state === 'recording' ||
      state === 'silent_warning' ||
      state === 'auto_paused' ||
      state === 'paused'
    );
  }

  /** Plain-words message when an action cannot be done; never an early silent return. */
  private refuse(message: string): void {
    this.set({ notice: message });
  }

  /**
   * The single owner of the live capture meta. State changes go through this
   * function (mutate in place, persist one snapshot) so an async response from
   * the server can never overwrite increments made by onChunk.
   */
  private updateMeta(patch: Partial<CaptureMeta>, persist = true): CaptureMeta | null {
    const meta = this.meta;
    if (!meta) return null;
    Object.assign(meta, patch, { updatedAt: this.now() });
    if (persist) this.persistMeta(meta);
    return meta;
  }

  private persistMeta(meta: CaptureMeta | null = this.meta): void {
    if (!meta) return;
    const target = { ...meta };
    const raw = this.store.putMeta(target).catch((error: unknown) => {
      this.reportStorageError(error);
    });
    let write: Promise<void>;
    write = raw.finally(() => {
      this.pendingWrites.delete(write);
      this.chunkWaiter?.();
    });
    this.pendingWrites.add(write);
  }

  private reportStorageError(error: unknown): void {
    if (isStorageFullError(error)) {
      this.set({ storageWarning: STORAGE_FULL_MESSAGE });
    }
  }

  /** Persistent store plus the in-memory chunks whose IndexedDB write failed. */
  private overlayStore(): CaptureStore {
    const base = this.store;
    const memory = this.memoryChunks;
    const keyOf = (clientId: string, seq: number) => `${clientId}:${seq}`;
    return {
      putMeta: (meta) => base.putMeta(meta),
      getMeta: (clientId) => base.getMeta(clientId),
      listMeta: () => base.listMeta(),
      deleteMeta: (clientId) => base.deleteMeta(clientId),
      putChunk: (chunk) => base.putChunk(chunk),
      getChunk: async (clientId, seq) =>
        (await base.getChunk(clientId, seq)) ?? memory.get(keyOf(clientId, seq)) ?? null,
      listChunks: async (clientId) => {
        const persisted = await base.listChunks(clientId);
        const seen = new Set(persisted.map((chunk) => keyOf(chunk.clientId, chunk.seq)));
        const extra = [...memory.values()].filter(
          (chunk) => chunk.clientId === clientId && !seen.has(keyOf(chunk.clientId, chunk.seq)),
        );
        return [...persisted, ...extra].sort((a, b) => a.seq - b.seq);
      },
      listPendingChunkClientIds: () => base.listPendingChunkClientIds(),
      deleteChunk: async (clientId, seq) => {
        memory.delete(keyOf(clientId, seq));
        await base.deleteChunk(clientId, seq);
      },
      deleteChunks: async (clientId, seqs) => {
        for (const seq of seqs) memory.delete(keyOf(clientId, seq));
        await base.deleteChunks(clientId, seqs);
      },
      putEvent: (event) => base.putEvent(event),
      listEvents: (clientId) => base.listEvents(clientId),
      deleteEvents: (clientId, seqs) => base.deleteEvents(clientId, seqs),
      deleteCapture: async (clientId) => {
        for (const key of [...memory.keys()]) {
          if (key.startsWith(`${clientId}:`)) memory.delete(key);
        }
        await base.deleteCapture(clientId);
      },
    };
  }

  private deleteLocalCapture(clientId: string): Promise<void> {
    return this.overlayStore().deleteCapture(clientId);
  }

  private async onChunk(chunk: RecorderChunk): Promise<void> {
    const meta = this.meta;
    if (!meta || !this.clientId) return;
    const clientId = this.clientId;
    const seq = meta.nextLocalSeq;
    const record: ChunkRecord = {
      key: `${clientId}:${seq}`,
      clientId,
      seq,
      segment: chunk.segment,
      startMs: chunk.startMs,
      durationMs: chunk.durationMs,
      speechMs: chunk.speechMs,
      blob: chunk.blob,
      createdAt: new Date(this.now()).toISOString(),
    };
    this.updateMeta({
      nextLocalSeq: seq + 1,
      highestSeq: Math.max(meta.highestSeq, seq),
      totalSpeechMs: meta.totalSpeechMs + chunk.speechMs,
    });
    // Durability first: the chunk is in IndexedDB before any upload attempt.
    // If the browser's storage is full the write fails; keep the chunk in
    // memory so it can still be uploaded and Stop never waits on the failure.
    const raw = this.store.putChunk(record);
    let write: Promise<void>;
    write = raw
      .catch((error: unknown) => {
        this.memoryChunks.set(record.key, record);
        this.reportStorageError(error);
      })
      .finally(() => {
        this.pendingWrites.delete(write);
        this.chunkWaiter?.();
      });
    this.pendingWrites.add(write);
    // Reflect the durable queue immediately. While offline the uploader is
    // blocked, so its progress events would otherwise leave the "waiting"
    // counters stale until the network returns; applyProgress overwrites
    // these with the store truth after every ack.
    this.set({
      pendingChunks: this.snapshot.pendingChunks + 1,
      pendingMs: this.snapshot.pendingMs + chunk.durationMs,
      totalSpeechMs: meta.totalSpeechMs,
    });
  }

  private onTrackEnded(): void {
    if (!this.isLive()) return;
    this.set({
      suspendedNotice: true,
      error:
        'Recording was suspended while this tab was in the background. Everything recorded so far is saved; start a new recording to continue.',
    });
    this.stopTick();
  }

  private startTick(): void {
    this.stopTick();
    this.tickTimer = setInterval(() => this.tick(), this.tickMs);
  }

  private stopTick(): void {
    if (this.tickTimer !== null) {
      clearInterval(this.tickTimer);
      this.tickTimer = null;
    }
  }

  private tick(): void {
    const recorder = this.recorder;
    const meter = this.meter;
    if (!recorder || !meter) return;
    const elapsedMs = recorder.elapsedMs();
    const levelState = meter.state();
    const state = this.snapshot.state;
    if (state === 'recording' || state === 'silent_warning') {
      const phase = this.silence.tick(levelState.silentForMs);
      if (phase === 'auto_paused') {
        recorder.pause();
        this.set({
          state: 'auto_paused',
          silencePhase: 'auto_paused',
          silentForMs: levelState.silentForMs,
          elapsedMs,
          level: levelState.level,
          micOk: levelState.micOk,
        });
        return;
      }
      if (phase === 'warning' && state === 'recording') {
        this.set({
          state: 'silent_warning',
          silencePhase: 'warning',
          silentForMs: levelState.silentForMs,
          elapsedMs,
          level: levelState.level,
          micOk: levelState.micOk,
        });
        return;
      }
      if (phase === 'listening' && state === 'silent_warning') {
        this.set({
          state: 'recording',
          silencePhase: 'listening',
          silentForMs: 0,
          elapsedMs,
          level: levelState.level,
          micOk: levelState.micOk,
        });
        return;
      }
    }
    this.set({
      elapsedMs,
      level: levelState.level,
      micOk: levelState.micOk,
      silentForMs: levelState.silentForMs,
      silencePhase: this.silence.phase(),
    });
  }

  private ensureUploader(): Uploader | null {
    if (!this.clientId || !this.meta) return null;
    const clientId = this.clientId;
    this.uploader ??= createUploader({
      api: this.api,
      store: this.overlayStore(),
      clientId,
      serverId: this.meta.serverId,
      onProgress: (progress) => this.applyProgress(clientId, progress),
      retainAckedChunks: () => (this.meta?.totalSpeechMs ?? 0) === 0,
    });
    return this.uploader;
  }

  private applyProgress(
    clientId: string,
    progress: { savedThroughMs: number; pendingMs: number; pendingChunks: number },
  ): void {
    if (this.clientId !== clientId) return;
    this.set({
      savedThroughMs: progress.savedThroughMs,
      pendingMs: progress.pendingMs,
      pendingChunks: progress.pendingChunks,
    });
    // Persist so a crash-recovery offer can report the saved length even
    // when the server has not marked the capture interrupted yet.
    if (this.meta?.clientId === clientId && progress.savedThroughMs > this.meta.savedThroughMs) {
      this.updateMeta({ savedThroughMs: progress.savedThroughMs });
    }
  }

  private waitForChunk(): Promise<void> {
    return new Promise((resolve) => {
      let timer: ReturnType<typeof setTimeout> | null = null;
      const done = () => {
        if (timer !== null) clearTimeout(timer);
        if (this.chunkWaiter === done) this.chunkWaiter = null;
        resolve();
      };
      // Safety timeout: re-check the store in case a write raced the queue.
      timer = setTimeout(done, 2_000);
      this.chunkWaiter = done;
    });
  }

  private async settleWrites(): Promise<void> {
    while (this.pendingWrites.size > 0) {
      await Promise.allSettled([...this.pendingWrites]);
    }
  }

  /** Upload loop: drains the queue, then waits for the next chunk. */
  private pump(): Promise<void> {
    if (this.pumpPromise || !this.clientId || !this.meta) return Promise.resolve();
    this.pumpPromise = this.pumpLoop().finally(() => {
      this.pumpPromise = null;
    });
    return this.pumpPromise;
  }

  private async pumpLoop(): Promise<void> {
    for (;;) {
      const uploader = this.ensureUploader();
      if (!uploader) return;
      try {
        const progress = await uploader.run(this.uploadAbort?.signal);
        if (this.clientId) this.applyProgress(this.clientId, progress);
      } catch (error) {
        if (this.discardRequested || this.uploadAbort?.signal.aborted) {
          // The recording was discarded while this upload was in flight:
          // the failure belongs to a capture the owner threw away.
          return;
        }
        if (this.isRetryable(error)) {
          await this.ensureServerCapture();
          if (!this.meta) return;
          if (!this.meta.serverId && this.snapshot.error) return;
          // Safety net: the uploader backs off internally now (0.5 s -> 15 s,
          // resetting and waking on `online`), so this branch is rare. It
          // must never spin — the offline fault fired 194 requests in ~10 s
          // from an immediate `continue` here.
          await this.waitOnlineOrTimeout(this.uploadAbort?.signal);
          continue;
        }
        this.set({ error: describeUploadError(error) });
        return;
      }
      if (this.stopping || !this.isLive()) return;
      await this.waitForChunk();
    }
  }

  private isRetryable(error: unknown): boolean {
    if (!(error instanceof CaptureApiError)) return true;
    if (error.code === 'insecure_context') return false;
    if (error.code === 'chunk_conflict') return false;
    return error.status === 0 || error.status >= 500;
  }

  private waitOnlineOrTimeout(signal?: AbortSignal): Promise<void> {
    return new Promise((resolve) => {
      if (signal?.aborted) {
        resolve();
        return;
      }
      let timer: ReturnType<typeof setTimeout> | null = null;
      const done = () => {
        if (timer !== null) clearTimeout(timer);
        window.removeEventListener('online', done);
        signal?.removeEventListener('abort', onAbort);
        resolve();
      };
      const onAbort = () => done();
      if (typeof navigator === 'undefined' || navigator.onLine) {
        timer = setTimeout(done, 5_000);
      } else {
        timer = setTimeout(done, 30_000);
        window.addEventListener('online', done);
      }
      signal?.addEventListener('abort', onAbort);
    });
  }

  /** Create the server capture, retrying until online (idempotent by client_id). */
  private ensureServerCapture(): Promise<void> {
    const clientId = this.clientId;
    if (!clientId || !this.meta) return Promise.resolve();
    if (this.captureTask?.clientId === clientId) return this.captureTask.promise;
    const promise = this.createServerCapture(clientId);
    this.captureTask = { clientId, promise };
    void promise
      .catch(() => undefined)
      .finally(() => {
        if (this.captureTask?.clientId === clientId) this.captureTask = null;
      });
    return promise;
  }

  private async createServerCapture(clientId: string): Promise<void> {
    for (;;) {
      const meta = this.meta;
      if (!meta || meta.clientId !== clientId || this.clientId !== clientId) return;
      if (meta.serverId) return;
      const payload = {
        client_id: clientId,
        kind: meta.kind,
        mime_type: meta.mimeType || 'audio/webm',
        device_label: meta.deviceLabel,
        started_at: meta.startedAt,
      };
      try {
        const capture = await this.api.createCapture(payload);
        // Read the live meta again: onChunk may have advanced the counters
        // while createCapture was awaiting the network.
        if (!this.meta || this.meta.clientId !== clientId) return;
        this.updateMeta({ serverId: capture.id });
        return;
      } catch (error) {
        if (this.discardRequested || this.uploadAbort?.signal.aborted) return;
        if (error instanceof CaptureApiError && error.status >= 400 && error.status < 500) {
          this.set({
            error: describeStartError(error),
          });
          return;
        }
        await this.waitOnlineOrTimeout(this.uploadAbort?.signal);
      }
    }
  }

  /** Drain-then-finalize, with gap handling. Used by stop() and recovery. */
  private async sendCapture(clientId: string, acceptGaps: boolean): Promise<void> {
    const liveMeta = this.meta?.clientId === clientId ? this.meta : null;
    const meta = liveMeta ?? (await this.store.getMeta(clientId));
    if (!meta) {
      this.set({
        state: 'error',
        busy: false,
        error: 'The recording could not be found on this device, so nothing was sent.',
      });
      return;
    }
    if (!meta.serverId) {
      // The server never learned about this capture: keep it local. Recovery
      // will offer it once the server is reachable again.
      this.set({
        state: 'error',
        busy: false,
        error:
          'The server could not be reached, so nothing was sent. The recording is safe on this device and will be offered when you are back online.',
      });
      return;
    }
    const outcome = await finalizeRecovery(
      {
        api: this.api,
        store: this.overlayStore(),
        clientId,
        serverId: meta.serverId,
        lastSeq: meta.highestSeq,
      },
      acceptGaps,
    );
    if (outcome.status === 'finalized') {
      const durationMs = Math.max(this.snapshot.elapsedMs, outcome.capture.saved_through_ms);
      await this.deleteLocalCapture(clientId).catch(() => undefined);
      if (this.clientId === clientId) this.resetSession();
      this.watchServerStatus(meta.serverId, outcome.capture);
      this.set({
        state: 'sent',
        busy: false,
        gap: null,
        error: null,
        notice: null,
        storageWarning: null,
        sent: { durationMs, savedThroughMs: outcome.capture.saved_through_ms },
      });
      return;
    }
    if (outcome.status === 'gaps') {
      // Chunks are gone for good: say how much is missing and offer the
      // choice. accept_gaps is only ever sent after an explicit tap.
      this.set({ gap: { ...outcome.gap, clientId }, busy: false });
      return;
    }
    this.set({ state: 'error', busy: false, error: describeUploadError(outcome.error) });
  }

  /** Poll the server capture after sending so processing or audio problems are visible. */
  private watchServerStatus(serverId: string, capture: ServerCapture): void {
    this.stopServerWatch();
    this.sentServerId = serverId;
    this.applyServerStatus(capture);
    if (!isServerWatchPending(capture) && !isReplyPending(capture)) return;
    const poll = async (): Promise<void> => {
      if (this.sentServerId !== serverId) return;
      try {
        const next = await this.api.getCapture(serverId);
        if (this.sentServerId !== serverId) return;
        this.applyServerStatus(next);
        if (isServerWatchPending(next) || isReplyPending(next)) schedule();
      } catch {
        if (this.sentServerId === serverId) schedule();
      }
    };
    const schedule = () => {
      this.sentWatchTimer = setTimeout(() => {
        this.sentWatchTimer = null;
        void poll();
      }, this.serverPollMs);
    };
    schedule();
  }

  private applyServerStatus(capture: ServerCapture): void {
    this.set({
      serverStatus: {
        state: capture.state,
        audioProblem: capture.audio_problem ?? null,
        transcription: capture.transcription,
        transcriptionFailure: capture.transcription_failure ?? null,
        reply: capture.reply ?? null,
      },
    });
  }

  /**
   * "Try again" for a sent recording whose transcription failed: re-queue
   * the job (POST /api/captures/{id}/retry), then watch the server again so
   * the pending text returns and the failure clears when the retry lands.
   * A 409 means the job is already queued, running or done — the refresh
   * below shows the truth either way.
   */
  async retryTranscription(): Promise<void> {
    const serverId = this.sentServerId;
    if (serverId === null) {
      this.refuse('There is nothing to retry: no sent recording is being watched.');
      return;
    }
    this.set({ error: null, notice: null });
    try {
      await this.api.retryCapture(serverId);
    } catch {
      // The status refresh below shows the server's truth; a transient error
      // here does not strand the note, the poll keeps running.
    }
    try {
      const next = await this.api.getCapture(serverId);
      if (this.sentServerId !== serverId) return;
      this.watchServerStatus(serverId, next);
    } catch {
      // Keep the current status; the owner can press again.
    }
  }

  private stopServerWatch(): void {
    if (this.sentWatchTimer !== null) {
      clearTimeout(this.sentWatchTimer);
      this.sentWatchTimer = null;
    }
  }

  /** "Send what was saved" — the only path that sends accept_gaps: true. */
  async sendWhatWasSaved(): Promise<void> {
    if (this.snapshot.busy) {
      this.refuse('The recording is already being sent; wait for it to finish.');
      return;
    }
    const gap = this.snapshot.gap;
    if (!gap) {
      this.refuse('There is nothing to send: no chunks are missing.');
      return;
    }
    this.set({ busy: true, error: null });
    await this.sendCapture(gap.clientId, true);
  }

  /** "Keep trying" — re-upload anything left and finalize again. */
  async keepTrying(): Promise<void> {
    if (this.snapshot.busy) {
      this.refuse('The recording is already being sent; wait for it to finish.');
      return;
    }
    const gap = this.snapshot.gap;
    if (!gap) {
      this.refuse('There is nothing to retry: no chunks are missing.');
      return;
    }
    this.set({ gap: null, busy: true, state: 'stopping' });
    const meta =
      (this.meta?.clientId === gap.clientId ? this.meta : null) ??
      (await this.store.getMeta(gap.clientId));
    if (!meta?.serverId) {
      this.set({
        busy: false,
        error: 'The server does not know about this recording yet, so there is nothing to retry.',
      });
      return;
    }
    if (this.clientId === gap.clientId) {
      await this.pump();
    } else {
      const uploader = createUploader({
        api: this.api,
        store: this.overlayStore(),
        clientId: gap.clientId,
        serverId: meta.serverId,
      });
      try {
        await uploader.run();
      } catch {
        // fall through to finalize; gaps are handled there
      }
    }
    await this.sendCapture(gap.clientId, false);
  }

  // ---- recovery actions ---------------------------------------------------

  async sendRecovery(offer: RecoveryOfferItem): Promise<void> {
    if (this.snapshot.busy) {
      this.refuse('A recording is already being sent; wait for it to finish.');
      return;
    }
    const lock = await isRecordingLockHeld(offer.clientId);
    if (lock.held) {
      this.refuse('That recording is still running in another tab. Stop it there first.');
      return;
    }
    this.set({ busy: true, error: null, notice: null });
    try {
      let meta = await this.store.getMeta(offer.clientId);
      if (!meta && offer.serverId) {
        meta = {
          clientId: offer.clientId,
          serverId: offer.serverId,
          kind: 'note',
          mimeType: '',
          deviceLabel: null,
          startedAt: offer.startedAt,
          state: 'recording',
          segment: 0,
          nextLocalSeq: 0,
          highestSeq: -1,
          savedThroughMs: offer.savedThroughMs,
          totalSpeechMs: 0,
          updatedAt: this.now(),
        };
        await this.store.putMeta(meta);
      }
      if (!meta) {
        this.set({
          busy: false,
          error:
            'This recording is no longer on this device or on the server, so there is nothing to send.',
        });
        return;
      }
      if (!meta.serverId) {
        // The tab was closed before the server ever learned about this capture:
        // create it now (idempotent by client_id), then upload and finalize.
        const serverId = await this.createRecoveryCapture(meta);
        if (!serverId) {
          this.set({ busy: false });
          return;
        }
        meta = (await this.store.getMeta(offer.clientId)) ?? { ...meta, serverId };
      }
      const serverId = meta.serverId;
      if (!serverId) {
        this.set({
          busy: false,
          error: 'The server did not create this recording, so nothing was sent.',
        });
        return;
      }
      // The server may already have discarded this capture (another tab, or
      // a discard that raced a crash): drop the offer instead of offering
      // "Send it" for a recording that is gone for good (walk item #1).
      const current = await this.api.getCapture(serverId).catch(() => null);
      if (current?.state === 'discarded') {
        await this.deleteLocalCapture(offer.clientId).catch(() => undefined);
        this.set({
          busy: false,
          recovery: this.snapshot.recovery.filter((item) => item.clientId !== offer.clientId),
        });
        return;
      }
      // Upload whatever local chunks remain before finalizing.
      const uploader = createUploader({
        api: this.api,
        store: this.overlayStore(),
        clientId: offer.clientId,
        serverId,
        onProgress: (progress) => {
          if (this.clientId === offer.clientId && this.meta) {
            this.applyProgress(offer.clientId, progress);
          }
        },
      });
      try {
        await uploader.run();
      } catch (error) {
        if (!this.isRetryable(error)) {
          this.set({ busy: false, error: describeUploadError(error) });
          return;
        }
        // Offline: wait until we are back, then drain once more.
        await this.waitOnlineOrTimeout();
        try {
          await uploader.run();
        } catch (retryError) {
          if (!this.isRetryable(retryError)) {
            this.set({ busy: false, error: describeUploadError(retryError) });
            return;
          }
          this.set({
            busy: false,
            error: 'Could not reach the server. The recording is safe and will be offered again.',
          });
          return;
        }
      }
      // Server-side chunks we never knew about locally count toward last_seq.
      const server = await this.api.getCapture(serverId).catch(() => null);
      if (server) {
        if (server.state === 'discarded') {
          // Discarded between the upload and this check: the offer is gone.
          await this.deleteLocalCapture(offer.clientId).catch(() => undefined);
          this.set({
            busy: false,
            recovery: this.snapshot.recovery.filter((item) => item.clientId !== offer.clientId),
          });
          return;
        }
        const refreshed = await this.store.getMeta(offer.clientId);
        if (refreshed) {
          const serverLast = server.next_seq > 0 ? server.next_seq - 1 : -1;
          const highestSeq = Math.max(refreshed.highestSeq, serverLast);
          if (highestSeq > refreshed.highestSeq) {
            refreshed.highestSeq = highestSeq;
            refreshed.updatedAt = this.now();
            await this.store.putMeta(refreshed);
            if (this.meta?.clientId === offer.clientId) {
              this.updateMeta({ highestSeq }, false);
            }
          }
        }
        if (server.next_seq === 0 && !offer.hasLocalChunks) {
          // Nothing was ever saved: discard rather than finalize empty audio.
          await this.api.discard(serverId).catch(() => undefined);
          await this.deleteLocalCapture(offer.clientId).catch(() => undefined);
          this.set({
            busy: false,
            recovery: this.snapshot.recovery.filter((item) => item.clientId !== offer.clientId),
          });
          return;
        }
      }
      await this.sendCapture(offer.clientId, false);
      this.set({ busy: false });
      if (this.snapshot.state === 'sent' || this.snapshot.gap) {
        this.set({
          recovery: this.snapshot.recovery.filter((item) => item.clientId !== offer.clientId),
        });
      }
    } catch (error) {
      this.set({ busy: false, error: describeUploadError(error) });
    }
  }

  private async createRecoveryCapture(meta: CaptureMeta): Promise<string | null> {
    for (;;) {
      try {
        const capture = await this.api.createCapture({
          client_id: meta.clientId,
          kind: meta.kind,
          mime_type: meta.mimeType || 'audio/webm',
          device_label: meta.deviceLabel,
          started_at: meta.startedAt,
        });
        meta.serverId = capture.id;
        meta.updatedAt = this.now();
        await this.store.putMeta({ ...meta });
        if (this.meta?.clientId === meta.clientId) {
          this.updateMeta({ serverId: capture.id });
        }
        return capture.id;
      } catch (error) {
        if (error instanceof CaptureApiError && error.status >= 400 && error.status < 500) {
          this.set({ busy: false, error: describeStartError(error) });
          return null;
        }
        await this.waitOnlineOrTimeout();
      }
    }
  }

  async discardRecovery(offer: RecoveryOfferItem): Promise<void> {
    if (offer.serverId) {
      await this.api.discard(offer.serverId).catch(() => undefined);
    }
    await this.deleteLocalCapture(offer.clientId).catch(() => undefined);
    this.set({
      recovery: this.snapshot.recovery.filter((item) => item.clientId !== offer.clientId),
      notice: null,
    });
  }

  // ---- nothing-heard actions ----------------------------------------------

  /** Best-effort playback of the kept raw chunks. */
  async listenNothingHeard(): Promise<void> {
    if (!this.clientId) {
      this.refuse('There is no kept recording to listen to.');
      return;
    }
    const chunks = await this.overlayStore().listChunks(this.clientId);
    if (chunks.length === 0) {
      this.refuse('The kept recording is no longer on this device, so there is nothing to play.');
      return;
    }
    try {
      const blob = new Blob(
        chunks.map((chunk) => chunk.blob),
        {
          type: this.snapshot.mimeType || 'audio/webm',
        },
      );
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audio.onended = () => URL.revokeObjectURL(url);
      await audio.play();
    } catch {
      this.set({
        error: 'This browser could not play the kept recording back. It is still on the device.',
      });
    }
  }

  /**
   * "Send it anyway": the level meter heard nothing, but the server's own
   * analysis may still find quiet speech. The discarded capture cannot be
   * finalized, so send the kept local chunks as a fresh capture.
   */
  async sendNothingHeardAnyway(): Promise<void> {
    const oldMeta = this.meta;
    const oldClientId = this.clientId;
    if (!oldMeta || !oldClientId) {
      this.refuse('There is no kept recording to send.');
      return;
    }
    if (this.snapshot.busy) {
      this.refuse('The recording is already being sent.');
      return;
    }
    const chunks = await this.overlayStore().listChunks(oldClientId);
    if (chunks.length === 0) {
      this.refuse('The kept recording is no longer on this device, so there is nothing to send.');
      return;
    }
    this.set({ busy: true, error: null, notice: null, serverStatus: null });
    const newClientId = crypto.randomUUID();
    const highestSeq = chunks[chunks.length - 1]?.seq ?? -1;
    const newMeta: CaptureMeta = {
      ...oldMeta,
      clientId: newClientId,
      serverId: null,
      segment: 0,
      nextLocalSeq: highestSeq + 1,
      highestSeq,
      savedThroughMs: 0,
      totalSpeechMs: 0,
      state: 'recording',
      updatedAt: this.now(),
    };
    const overlay = this.overlayStore();
    for (const chunk of chunks) {
      const copy: ChunkRecord = {
        ...chunk,
        key: `${newClientId}:${chunk.seq}`,
        clientId: newClientId,
        // The owner says there is something to hear: the level meter's zero
        // must not let the server drop it; speech recognition decides.
        speechMs: null,
      };
      try {
        await this.store.putChunk(copy);
      } catch (error) {
        this.memoryChunks.set(copy.key, copy);
        this.reportStorageError(error);
      }
    }
    this.meta = newMeta;
    this.clientId = newClientId;
    try {
      await overlay.putMeta({ ...newMeta });
      await this.ensureServerCapture();
      const serverId = this.meta?.serverId;
      if (!serverId) {
        this.set({
          busy: false,
          error:
            this.snapshot.error ??
            'The server could not be reached, so the kept recording was not sent.',
        });
        return;
      }
      const uploader = createUploader({
        api: this.api,
        store: overlay,
        clientId: newClientId,
        serverId,
        onProgress: (progress) => this.applyProgress(newClientId, progress),
      });
      try {
        await uploader.run();
      } catch (error) {
        if (this.isRetryable(error)) {
          await this.waitOnlineOrTimeout();
          try {
            await uploader.run();
          } catch (retryError) {
            if (this.isRetryable(retryError)) {
              this.set({
                busy: false,
                error: 'Could not reach the server. The recording is still on this device.',
              });
              return;
            }
            this.set({ busy: false, error: describeUploadError(retryError) });
            return;
          }
        } else {
          this.set({ busy: false, error: describeUploadError(error) });
          return;
        }
      }
      await this.sendCapture(newClientId, false);
      if (this.snapshot.state === 'sent') {
        await this.deleteLocalCapture(oldClientId).catch(() => undefined);
      }
    } catch (error) {
      this.set({ busy: false, error: describeUploadError(error) });
    }
  }

  async dismissNothingHeard(): Promise<void> {
    if (!this.clientId) {
      this.refuse('There is no kept recording to dismiss.');
      return;
    }
    await this.deleteLocalCapture(this.clientId).catch(() => undefined);
    this.resetSession();
    this.set({
      ...INITIAL_SNAPSHOT,
      offline: this.snapshot.offline,
      devices: this.snapshot.devices,
    });
  }

  // ---- session listeners ---------------------------------------------------

  private attachSessionListeners(): void {
    this.beforeUnloadHandler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      // Chrome shows its own wording; the notice below covers the rest.
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', this.beforeUnloadHandler);
    this.visibilityHandler = () => {
      if (document.visibilityState !== 'visible') return;
      void this.requestWakeLock();
      if (!this.isLive() || !this.recorder) return;
      const tracks = this.recorder.stream()?.getAudioTracks() ?? [];
      if (tracks.length === 0 || tracks.some((track) => track.readyState === 'ended')) {
        this.onTrackEnded();
      }
    };
    document.addEventListener('visibilitychange', this.visibilityHandler);
    this.deviceChangeHandler = () => void this.refreshDevices();
    navigator.mediaDevices?.addEventListener('devicechange', this.deviceChangeHandler);
    void this.requestWakeLock();
  }

  private detachSessionListeners(): void {
    if (this.beforeUnloadHandler) {
      window.removeEventListener('beforeunload', this.beforeUnloadHandler);
      this.beforeUnloadHandler = null;
    }
    if (this.visibilityHandler) {
      document.removeEventListener('visibilitychange', this.visibilityHandler);
      this.visibilityHandler = null;
    }
    if (this.deviceChangeHandler) {
      navigator.mediaDevices?.removeEventListener('devicechange', this.deviceChangeHandler);
      this.deviceChangeHandler = null;
    }
    if (this.wakeLock) {
      void this.wakeLock.release().catch(() => undefined);
      this.wakeLock = null;
    }
  }

  private async requestWakeLock(): Promise<void> {
    try {
      const lock = await navigator.wakeLock?.request('screen');
      if (lock) this.wakeLock = { release: () => lock.release() };
    } catch {
      this.wakeLock = null; // not fatal: the screen may just sleep
    }
  }

  private attachNetworkListeners(): void {
    if (typeof window === 'undefined') return;
    this.offlineHandler = () => this.set({ offline: true });
    this.onlineHandler = () => {
      this.set({ offline: false });
      void this.context.flush();
      if (this.meta) {
        void this.ensureServerCapture();
        if (this.isLive() || this.snapshot.state === 'stopping') {
          void this.pump();
        }
      }
      void this.checkRecovery();
    };
    window.addEventListener('online', this.onlineHandler);
    window.addEventListener('offline', this.offlineHandler);
  }

  private async refreshDevices(): Promise<void> {
    try {
      const devices = await listAudioInputs();
      this.set({
        devices: devices.map((device) => ({
          deviceId: device.deviceId,
          label: device.label || 'Microphone',
        })),
      });
    } catch {
      // Keep the previous list.
    }
  }

  private resetSession(): void {
    this.stopTick();
    this.detachSessionListeners();
    if (this.releaseLock) {
      this.releaseLock();
      this.releaseLock = null;
    }
    this.meter?.stop();
    this.meter = null;
    this.recorder = null;
    this.uploader = null;
    this.meta = null;
    this.clientId = null;
    this.captureTask = null;
    this.pendingWrites.clear();
    this.chunkWaiter = null;
  }

  /** Tear everything down (tests, route changes). */
  destroy(): void {
    if (typeof window !== 'undefined') {
      if (this.onlineHandler) window.removeEventListener('online', this.onlineHandler);
      if (this.offlineHandler) window.removeEventListener('offline', this.offlineHandler);
    }
    this.onlineHandler = null;
    this.offlineHandler = null;
    this.stopServerWatch();
    this.sentServerId = null;
    this.uploadAbort?.abort();
    this.uploader?.stop();
    this.resetSession();
  }
}
