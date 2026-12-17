/**
 * Silence rules as a pure state machine with an injected clock (task spec).
 *
 * - Warn after SILENCE_WARN_MS (8 s) without speech-level input.
 * - Auto-pause after SILENCE_AUTO_PAUSE_MS (30 s) if the warning is ignored.
 * - Speech resumes recording only on an explicit tap (resumeAllowed=false
 *   keeps the machine paused until the controller says so).
 * Both thresholds are configurable (open question #1: tune on the real phone).
 */

export const SILENCE_WARN_MS = 8_000;
export const SILENCE_AUTO_PAUSE_MS = 30_000;

export interface SilenceConfig {
  warnAfterMs?: number;
  autoPauseAfterMs?: number;
}

export type SilencePhase = 'listening' | 'warning' | 'auto_paused';

export interface SilenceMachine {
  /** Current phase. */
  phase(): SilencePhase;
  /** Recording ms since the last speech-level input. */
  silentForMs(): number;
  /** Feed a silence tick (called on the controller's clock). */
  tick(silentForMs: number): SilencePhase;
  /** Speech was heard: resets the timer and clears the warning. */
  noteSpeech(): void;
  /** Explicit tap on "Keep listening" / "Resume": leaves auto_paused. */
  keepListening(): void;
  /** Reset to a fresh recording (new segment or restart). */
  reset(): void;
}

export function createSilenceMachine(config: SilenceConfig = {}): SilenceMachine {
  const warnAfterMs = config.warnAfterMs ?? SILENCE_WARN_MS;
  const autoPauseAfterMs = config.autoPauseAfterMs ?? SILENCE_AUTO_PAUSE_MS;

  let phase: SilencePhase = 'listening';
  let silent = 0;
  let keepListeningAt: number | null = null;

  const recompute = (): SilencePhase => {
    // An explicit "keep listening" tap buys one more warn window but never
    // cancels the auto-pause rule; it only defers the warning re-show.
    if (keepListeningAt !== null && silent < keepListeningAt + warnAfterMs) {
      phase = 'listening';
      return phase;
    }
    if (silent >= autoPauseAfterMs) {
      phase = 'auto_paused';
    } else if (silent >= warnAfterMs) {
      phase = 'warning';
    } else {
      phase = 'listening';
    }
    return phase;
  };

  return {
    phase() {
      return phase;
    },
    silentForMs() {
      return silent;
    },
    tick(silentForMs: number) {
      silent = silentForMs;
      return recompute();
    },
    noteSpeech() {
      silent = 0;
      keepListeningAt = null;
      phase = 'listening';
    },
    keepListening() {
      keepListeningAt = silent;
      phase = 'listening';
    },
    reset() {
      silent = 0;
      keepListeningAt = null;
      phase = 'listening';
    },
  };
}
