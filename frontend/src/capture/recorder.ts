/**
 * Microphone recording: getUserMedia + MediaRecorder with a 3 s timeslice.
 *
 * - Picks a supported mime type: audio/webm;codecs=opus first, then audio/mp4.
 * - Device list + switching; every switch (and every page reload, which
 *   starts a fresh controller) begins a NEW segment, because each MediaRecorder
 *   instance starts a new container header (contract rule 4).
 * - The recording clock excludes pauses: chunk startMs/durationMs and context
 *   event at_ms are recording time, not wall time.
 */

export const CHUNK_TIMESLICE_MS = 3_000;

export interface RecorderChunk {
  blob: Blob;
  segment: number;
  /** Recording ms at chunk start (pauses excluded). */
  startMs: number;
  /** Recording ms of audio in this chunk. */
  durationMs: number;
  /** Speech ms the level meter detected during this chunk. */
  speechMs: number;
}

export interface RecorderOptions {
  onChunk: (chunk: RecorderChunk) => void;
  /** The mic track ended (device unplugged / OS revoked it). */
  onTrackEnded?: () => void;
  /** Consume speech ms accumulated since the previous chunk. */
  takeSpeechMs: () => number;
  mimeType?: string;
}

export const MIME_CANDIDATES = ['audio/webm;codecs=opus', 'audio/mp4'] as const;

export function pickMimeType(): string {
  for (const candidate of MIME_CANDIDATES) {
    if (typeof MediaRecorder !== 'undefined' && MediaRecorder.isTypeSupported(candidate)) {
      return candidate;
    }
  }
  // Empty string means "let the browser choose".
  return '';
}

export async function listAudioInputs(): Promise<MediaDeviceInfo[]> {
  if (!navigator.mediaDevices?.enumerateDevices) return [];
  const devices = await navigator.mediaDevices.enumerateDevices();
  listCache = devices.filter((device) => device.kind === 'audioinput');
  return listCache;
}

/** Last enumeration, used for device labels without extra permission prompts. */
let listCache: MediaDeviceInfo[] = [];

export interface Recorder {
  /** Start recording (optionally on a specific device). Returns the stream. */
  start(deviceId?: string): Promise<MediaStream>;
  pause(): void;
  resume(): void;
  isPaused(): boolean;
  /** Stop and flush the final chunk. Idempotent. */
  stop(): Promise<void>;
  /** Stop, flush, and restart on another device as a new segment. */
  switchDevice(deviceId: string): Promise<MediaStream>;
  /** Recording ms so far, excluding pauses. */
  elapsedMs(): number;
  stream(): MediaStream | null;
  mimeType(): string;
  /** deviceId of the active audio track, when known. */
  deviceId(): string | null;
  /** Human-readable label of the active device, when known. */
  deviceLabel(): string | null;
}

export function createRecorder(options: RecorderOptions): Recorder {
  let stream: MediaStream | null = null;
  let recorder: MediaRecorder | null = null;
  let segment = 0;
  const mimeType = options.mimeType ?? pickMimeType();
  let activeDeviceId: string | null = null;

  // Recording clock: advances only while actually recording.
  let clockMs = 0;
  let lastResumeAt: number | null = null;
  let chunkStartMs = 0;
  let stopped = false;

  const now = () =>
    lastResumeAt === null ? clockMs : clockMs + (performance.now() - lastResumeAt);

  const emitChunk = (blob: Blob) => {
    if (blob.size === 0) return;
    const end = now();
    options.onChunk({
      blob,
      segment,
      startMs: Math.round(chunkStartMs),
      durationMs: Math.max(0, Math.round(end - chunkStartMs)),
      speechMs: Math.round(options.takeSpeechMs()),
    });
    chunkStartMs = end;
  };

  const attach = (media: MediaRecorder) => {
    media.ondataavailable = (event) => {
      if (event.data && event.data.size > 0) emitChunk(event.data);
    };
  };

  const openStream = async (deviceId?: string): Promise<MediaStream> => {
    const audio: MediaTrackConstraints = {
      echoCancellation: true,
      noiseSuppression: true,
      channelCount: 1,
    };
    if (deviceId) audio.deviceId = { exact: deviceId };
    const media = await navigator.mediaDevices.getUserMedia({ audio });
    media.getAudioTracks().forEach((track) => {
      track.addEventListener('ended', () => options.onTrackEnded?.());
    });
    return media;
  };

  const beginRecording = (media: MediaStream) => {
    stream = media;
    stopped = false;
    const track = media.getAudioTracks()[0];
    activeDeviceId = track?.getSettings().deviceId ?? null;
    const mediaRecorder = new MediaRecorder(media, mimeType ? { mimeType } : undefined);
    attach(mediaRecorder);
    mediaRecorder.start(CHUNK_TIMESLICE_MS);
    recorder = mediaRecorder;
    lastResumeAt = performance.now();
    chunkStartMs = now();
  };

  return {
    async start(deviceId?: string) {
      const media = await openStream(deviceId);
      beginRecording(media);
      return media;
    },
    pause() {
      if (recorder && recorder.state === 'recording') {
        clockMs = now();
        lastResumeAt = null;
        recorder.pause();
      }
    },
    resume() {
      if (recorder && recorder.state === 'paused') {
        lastResumeAt = performance.now();
        recorder.resume();
      }
    },
    isPaused() {
      return recorder?.state === 'paused';
    },
    async stop() {
      if (!recorder || stopped) return;
      stopped = true;
      clockMs = now();
      lastResumeAt = null;
      const media = recorder;
      const flushed = new Promise<void>((resolve) => {
        if (media.state === 'inactive') {
          // Already dead (track ended / platform suspended): no flush will
          // come, so resolve instead of hanging forever.
          resolve();
          return;
        }
        media.onstop = () => resolve();
        media.ondataavailable = (event) => {
          if (event.data && event.data.size > 0) emitChunk(event.data);
        };
      });
      if (media.state !== 'inactive') media.stop();
      await flushed;
      stream?.getTracks().forEach((track) => {
        track.stop();
      });
      stream = null;
      recorder = null;
    },
    async switchDevice(deviceId: string) {
      await this.stop();
      segment += 1;
      const media = await openStream(deviceId);
      beginRecording(media);
      return media;
    },
    elapsedMs() {
      return Math.round(now());
    },
    stream() {
      return stream;
    },
    mimeType() {
      return mimeType;
    },
    deviceId() {
      return activeDeviceId;
    },
    deviceLabel() {
      if (!activeDeviceId) return null;
      const device = listCache.find((entry) => entry.deviceId === activeDeviceId);
      return device?.label || 'Microphone';
    },
  };
}
