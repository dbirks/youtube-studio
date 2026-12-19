/**
 * Input level metering: AnalyserNode RMS over the mic stream.
 *
 * - SPEECH_RMS_THRESHOLD is a named constant (task requirement), tuned so the
 *   fake-audio e2e fixtures count as speech and true silence does not.
 * - speechMs accumulates per chunk window; the recorder asks for the delta
 *   when a chunk is emitted (X-Chunk-Speech-Ms header).
 * - "mic OK" when speech was heard in the last MIC_OK_WINDOW_MS (5 s).
 */

export const SPEECH_RMS_THRESHOLD = 0.02;

/** "mic OK" window: speech within the last 5 s (handoff screen 12). */
export const MIC_OK_WINDOW_MS = 5000;

/** How often the analyser is sampled (ms). */
const SAMPLE_INTERVAL_MS = 100;

export interface LevelState {
  /** Current RMS level, 0..1 (roughly). */
  level: number;
  /** Speech-level input seen in the last MIC_OK_WINDOW_MS. */
  micOk: boolean;
  /** Speech ms accumulated since the last call to takeSpeechMs(). */
  pendingSpeechMs: number;
  /** Recording ms since the last speech-level sample. */
  silentForMs: number;
  /** Total speech ms since start. */
  totalSpeechMs: number;
}

export interface LevelMeter {
  start(): void;
  stop(): void;
  state(): LevelState;
  /** Consume accumulated speech ms (call once per emitted chunk). */
  takeSpeechMs(): number;
  /** Forget the silence clock (after an explicit resume or device switch). */
  resetSilenceTimer(): void;
  /** Feed an explicit sample (tests, or when the analyser is unavailable). */
  sample(rms: number, nowMs?: number): void;
}

export function createLevelMeter(
  stream: MediaStream | null,
  clock: () => number = () => Date.now(),
): LevelMeter {
  let audioContext: AudioContext | null = null;
  let analyser: AnalyserNode | null = null;
  let buffer: Float32Array<ArrayBuffer> | null = null;
  let timer: ReturnType<typeof setInterval> | null = null;
  let gestureHandler: (() => void) | null = null;

  let level = 0;
  let lastSpeechAt: number | null = null;
  let lastSampleAt: number | null = null;
  let pendingSpeechMs = 0;
  let totalSpeechMs = 0;
  let silentForMs = 0;

  const sample = (rms: number, nowMs = clock()) => {
    level = rms;
    const delta = lastSampleAt === null ? 0 : Math.min(nowMs - lastSampleAt, 1000);
    lastSampleAt = nowMs;
    if (rms >= SPEECH_RMS_THRESHOLD) {
      lastSpeechAt = nowMs;
      pendingSpeechMs += delta;
      totalSpeechMs += delta;
      silentForMs = 0;
    } else {
      silentForMs += delta;
    }
  };

  /**
   * A context created without a user gesture — recording auto-starts right
   * after navigating from Home — begins suspended. Browsers only allow
   * resume() after activation, so retry on every sample and on the next tap
   * or key press; until then the level is honestly zero.
   */
  const ensureRunning = (): void => {
    if (audioContext && audioContext.state === 'suspended') {
      void audioContext.resume().catch(() => undefined);
    }
  };

  const readAnalyser = () => {
    if (!analyser || !buffer) return;
    // A suspended context meters pure zero (the waveform would sit flat no
    // matter how loudly he speaks): keep trying to resume it.
    ensureRunning();
    analyser.getFloatTimeDomainData(buffer);
    let sum = 0;
    for (let i = 0; i < buffer.length; i += 1) {
      const value = buffer[i] ?? 0;
      sum += value * value;
    }
    sample(Math.sqrt(sum / buffer.length));
  };

  return {
    start() {
      if (!stream) return;
      try {
        audioContext = new AudioContext();
        const source = audioContext.createMediaStreamSource(stream);
        analyser = audioContext.createAnalyser();
        analyser.fftSize = 2048;
        source.connect(analyser);
        buffer = new Float32Array(analyser.fftSize);
        lastSampleAt = clock();
        ensureRunning();
        gestureHandler = ensureRunning;
        document.addEventListener('pointerdown', gestureHandler);
        document.addEventListener('keydown', gestureHandler);
        timer = setInterval(readAnalyser, SAMPLE_INTERVAL_MS);
      } catch {
        // No Web Audio (rare): the meter stays flat; silence rules still run
        // off whatever samples arrive. The UI shows the level as text.
        analyser = null;
      }
    },
    stop() {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
      if (gestureHandler) {
        document.removeEventListener('pointerdown', gestureHandler);
        document.removeEventListener('keydown', gestureHandler);
        gestureHandler = null;
      }
      if (audioContext) {
        void audioContext.close().catch(() => undefined);
        audioContext = null;
      }
      analyser = null;
      buffer = null;
    },
    state(): LevelState {
      const now = clock();
      return {
        level,
        micOk: lastSpeechAt !== null && now - lastSpeechAt <= MIC_OK_WINDOW_MS,
        pendingSpeechMs,
        silentForMs,
        totalSpeechMs,
      };
    },
    takeSpeechMs() {
      const value = pendingSpeechMs;
      pendingSpeechMs = 0;
      return value;
    },
    resetSilenceTimer() {
      silentForMs = 0;
      lastSampleAt = clock();
    },
    sample,
  };
}
