/**
 * Feedback dock (handoff 02): the mic, "Talk while you watch", a live input
 * level meter with "mic OK", and chips showing exactly what remarks pin to —
 * candidate + revision, time + scene, open panel section.
 *
 * The mic drives the shared capture controller (src/capture/controller.ts):
 * start opens a real recording of kind "review", stop sends it. Every
 * capture state (silence, offline, recovery, storage full, nothing heard,
 * processing, audio problem) is rendered here through the same components
 * the capture screen uses (src/capture/states.tsx) — nothing is copied.
 */

import type { ReactElement } from 'react';
import { Link } from 'react-router';
import {
  type CaptureController,
  type CaptureSnapshot,
  describeServerStatus,
} from '../../capture/controller';
import { CaptureStateBanners } from '../../capture/states';
import { Button } from '../../ui';
import { formatClock, formatWallClock } from '../capture/useCaptureController';
import { formatTimecode } from '../home/format';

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
  panelLabel: string;
  controller: CaptureController;
  snapshot: CaptureSnapshot;
  /** True while a review session is live (recording, paused or warning). */
  recording: boolean;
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

/** One line about what the server says about a sent recording. Shared with
 * the phone review sheet (small-ui-left item 4): phone and desktop owe the
 * owner the same sent/reply line. */
export function serverLine(snapshot: CaptureSnapshot): string | null {
  if (snapshot.state === 'error' && snapshot.error !== null) return snapshot.error;
  if (snapshot.state !== 'sent' && snapshot.serverStatus === null) return null;
  if (snapshot.state === 'nothing_heard') {
    return 'Nothing was heard, so nothing was sent. The raw recording is kept until it is dismissed on the capture screen.';
  }
  if (snapshot.state === 'sent') {
    // The director's reply for this capture replaces the bare "Sent": the
    // dock owes the owner an answer, not just an acknowledgement.
    const reply = snapshot.serverStatus?.reply;
    if (reply !== null && reply !== undefined && reply.text !== '') return reply.text;
    return describeServerStatus(snapshot.serverStatus) ?? 'Sent to the director.';
  }
  return null;
}

export function FeedbackDock({
  candidateTitle,
  revisionNumber,
  timeMs,
  sceneTitle,
  panelLabel,
  controller,
  snapshot,
  recording,
  onTalkToggle,
}: FeedbackDockProps): ReactElement {
  const level = Math.max(0, snapshot.level);
  const micOk = recording && snapshot.micOk;
  const statusLine = serverLine(snapshot);
  const saving = snapshot.pendingMs > 0 || snapshot.state === 'stopping';
  // A sent recording whose transcription failed says so and offers the Retry
  // press (POST /api/captures/{id}/retry); the pending text returns while the
  // retry runs, and the failure clears when it lands.
  const showTranscriptionRetry =
    snapshot.state === 'sent' &&
    snapshot.serverStatus !== null &&
    snapshot.serverStatus.state === 'finalized' &&
    snapshot.serverStatus.transcription === 'failed';
  /* The reply for this capture, once the director workflow wrote it: plain
     text (clamped to two lines) plus the way to the whole conversation. */
  const showReply =
    snapshot.state === 'sent' &&
    snapshot.serverStatus?.reply !== null &&
    snapshot.serverStatus?.reply !== undefined;

  return (
    <div className="dock" data-testid="feedback-dock" data-state={snapshot.state}>
      <button
        type="button"
        className={`mic dock__mic${recording ? ' mic--recording' : ''}`}
        aria-label={recording ? 'Stop the review session' : 'Start a review session'}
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
          <span className="dock__title">
            {recording ? 'Recording your remarks' : 'Talk while you watch'}
          </span>
          <span className="dock__meter" aria-hidden="true">
            {METER_BARS.map((bar) => (
              <span
                key={bar.id}
                className={`dock__meter-bar${recording ? ' dock__meter-bar--live' : ''}`}
                style={{ height: `${meterHeight(bar, recording, level)}px` }}
              />
            ))}
          </span>
          {micOk ? (
            <span className="dock__mic-ok" data-testid="mic-ok">
              mic OK
            </span>
          ) : null}
          {recording ? (
            <span className="dock__recording-time mono" data-testid="dock-elapsed">
              {formatClock(snapshot.elapsedMs)}
              {saving ? ` · saving` : ''}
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
          {recording ? (
            <span className="dock__chip" data-testid="dock-saved-through">
              saved through {formatClock(snapshot.savedThroughMs)}
            </span>
          ) : null}
        </div>
        {statusLine !== null ? (
          <p className="dock__status muted" data-testid="dock-status">
            {showReply ? (
              <span className="dock__reply" data-testid="dock-reply">
                {statusLine}
              </span>
            ) : (
              statusLine
            )}
            {showReply ? (
              <Link className="dock__reply-link" to="/conversation" data-testid="dock-reply-link">
                Open the conversation →
              </Link>
            ) : null}
            {showTranscriptionRetry ? (
              <Button
                size="sm"
                variant="secondary"
                data-testid="dock-retry-transcription"
                onClick={() => void controller.retryTranscription()}
              >
                Try again
              </Button>
            ) : null}
          </p>
        ) : null}
        {!recording && snapshot.recovery.length > 0 ? (
          <div className="dock__recovery" data-testid="dock-recovery">
            {snapshot.recovery.map((offer) => (
              <p key={offer.clientId} className="dock__status muted">
                A recording from {formatWallClock(offer.startedAt)} was interrupted ·{' '}
                {formatClock(offer.savedThroughMs)} saved.
                <button
                  type="button"
                  className="btn btn--sm btn--primary"
                  onClick={() => void controller.sendRecovery(offer)}
                >
                  Send
                </button>
                <button
                  type="button"
                  className="btn btn--sm btn--secondary"
                  onClick={() => void controller.discardRecovery(offer)}
                >
                  Discard
                </button>
              </p>
            ))}
          </div>
        ) : null}
        <CaptureStateBanners controller={controller} snapshot={snapshot} />
      </div>
    </div>
  );
}
