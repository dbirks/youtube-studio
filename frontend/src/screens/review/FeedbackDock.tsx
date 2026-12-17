/**
 * Feedback dock (handoff 02): the mic, "Talk while you watch", a live input
 * level meter with "mic OK", and chips showing exactly what remarks pin to —
 * candidate + revision, time + scene, open panel section.
 *
 * The mic and level come from the capture slice through captureBridge when it
 * is registered; until then the dock offers the mic button (which opens
 * capture) and an idle meter that never claims "mic OK".
 */

import { formatTimecode } from '../home/format';
import { getCaptureSession } from './captureBridge';
import type { PanelSection } from './useReview';

interface MeterBar {
  id: string;
  idleHeight: number;
  seed: number;
}

/** Fixed bar positions; ids keep React keys independent of array indices. */
const METER_BARS: MeterBar[] = [4, 9, 14, 5, 10, 15, 6, 11, 16, 7, 12, 17, 8, 13].map(
  (idleHeight, index) => ({ id: `meter-bar-${index}`, idleHeight, seed: index }),
);

export interface FeedbackDockProps {
  candidateTitle: string | null;
  revisionNumber: number | null;
  /** null while the revision is not ready: no video time exists yet. */
  timeMs: number | null;
  sceneTitle: string | null;
  panelSection: PanelSection;
  panelLabel: string;
  talking: boolean;
  onTalkToggle: () => void;
}

function meterHeight(bar: MeterBar, talking: boolean, level: number): number {
  if (!talking) {
    // Idle: the drawn-but-inactive bars from the canvas.
    return bar.idleHeight;
  }
  const base = 4 + ((bar.seed * 37) % 12);
  return Math.max(3, Math.round(base * (0.5 + level)));
}

export function FeedbackDock({
  candidateTitle,
  revisionNumber,
  timeMs,
  sceneTitle,
  panelLabel,
  talking,
  onTalkToggle,
}: FeedbackDockProps) {
  const session = getCaptureSession();
  const snapshot = session?.getSnapshot() ?? null;
  const level = snapshot?.level !== undefined && snapshot.level >= 0 ? snapshot.level : 0.5;
  const micOk = talking && (snapshot?.micOk ?? false);

  return (
    <div className="dock" data-testid="feedback-dock">
      <button
        type="button"
        className={`mic dock__mic${talking ? ' mic--recording' : ''}`}
        aria-label={talking ? 'Stop the review session' : 'Start a review session'}
        data-testid="dock-mic"
        onClick={onTalkToggle}
      >
        <svg
          width="22"
          height="22"
          viewBox="0 0 24 24"
          fill="none"
          stroke="var(--on-record)"
          strokeWidth="2"
          strokeLinecap="round"
          aria-hidden="true"
        >
          <rect x="9" y="3" width="6" height="11" rx="3" />
          <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
        </svg>
      </button>
      <div className="dock__copy">
        <div className="dock__title-row">
          <span className="dock__title">Talk while you watch</span>
          <span className="dock__meter" aria-hidden="true">
            {METER_BARS.map((bar) => (
              <span
                key={bar.id}
                className={`dock__meter-bar${talking ? ' dock__meter-bar--live' : ''}`}
                style={{ height: `${meterHeight(bar, talking, level)}px` }}
              />
            ))}
          </span>
          {micOk ? (
            <span className="dock__mic-ok" data-testid="mic-ok">
              mic OK
            </span>
          ) : null}
        </div>
        <div className="dock__chips mono" data-testid="dock-chips">
          {candidateTitle !== null && revisionNumber !== null ? (
            <span className="dock__chip">
              {candidateTitle} · rev {revisionNumber}
            </span>
          ) : null}
          {timeMs !== null ? (
            <span className="dock__chip">
              {formatTimecode(timeMs)} · {sceneTitle ?? 'no scene'}
            </span>
          ) : null}
          <span className="dock__chip">{panelLabel} panel</span>
        </div>
      </div>
    </div>
  );
}
