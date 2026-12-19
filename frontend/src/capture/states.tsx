/**
 * The capture states in one place (handoff "Speech capture" 1–8 and the
 * capture screen): refused actions, missing chunks, suspension, silence
 * warning, auto-pause, offline, storage full and upload problems. The
 * capture screen and the review/compare feedback docks render the SAME
 * components so no state is copied and every capture state has a home
 * wherever a mic is.
 *
 * Markup and data-testids are the ones the capture e2e specs assert; do not
 * rename them without updating e2e/capture-*.spec.ts.
 */

import type { ReactElement } from 'react';
import { formatClock } from '../screens/capture/useCaptureController';
import { Icon } from '../ui';
import type { CaptureController, CaptureSnapshot } from './controller';

/** States in which the recorder is live (chunking and uploading). */
export const LIVE_STATES = ['recording', 'silent_warning', 'auto_paused', 'paused'] as const;

export function isLiveState(state: CaptureSnapshot['state']): boolean {
  return (LIVE_STATES as readonly string[]).includes(state);
}

export interface CaptureStateBannersProps {
  controller: CaptureController;
  snapshot: CaptureSnapshot;
}

/**
 * Banners that belong to the session as a whole, whatever the state:
 * a refused action, chunks gone for good, and a platform suspension.
 */
export function CaptureSessionBanners({
  controller,
  snapshot,
}: CaptureStateBannersProps): ReactElement | null {
  const banners: ReactElement[] = [];

  if (snapshot.notice) {
    banners.push(
      <div key="notice" className="banner banner--warn" role="status" data-testid="capture-notice">
        <div className="banner__title">Cannot do that</div>
        <div className="banner__body">{snapshot.notice}</div>
      </div>,
    );
  }

  if (snapshot.gap) {
    banners.push(
      <div key="gap" className="banner banner--warn" role="status" data-testid="capture-gap">
        <div className="banner__title">Part of the recording is missing</div>
        <div className="banner__body">
          {snapshot.gap.missingSeqs.length} chunks (about {formatClock(snapshot.gap.missingMs)} of
          audio) are gone and cannot be recovered.
        </div>
        <div className="banner__actions">
          <button
            type="button"
            className="btn btn--md btn--primary"
            onClick={() => void controller.sendWhatWasSaved()}
          >
            Send what was saved
          </button>
          <button
            type="button"
            className="btn btn--md btn--secondary"
            onClick={() => void controller.keepTrying()}
          >
            Keep trying
          </button>
        </div>
      </div>,
    );
  }

  if (snapshot.suspendedNotice) {
    banners.push(
      <div
        key="suspended"
        className="banner banner--warn"
        role="status"
        data-testid="capture-suspended"
      >
        <div className="banner__title">Recording was suspended</div>
        <div className="banner__body">{snapshot.error}</div>
      </div>,
    );
  }

  if (banners.length === 0) return null;
  return (
    <div className="capture-states" data-testid="capture-session-states">
      {banners}
    </div>
  );
}

/**
 * Banners about a live or stopping recording: the silence warning and its
 * auto-pause, the offline notice, full browser storage and upload problems.
 * The capture screen renders these between the waveform and the controls;
 * the feedback docks render them inside the dock.
 */
export function CaptureLiveBanners({
  controller,
  snapshot,
}: CaptureStateBannersProps): ReactElement | null {
  const live = isLiveState(snapshot.state);
  const banners: ReactElement[] = [];

  if (snapshot.state === 'silent_warning') {
    banners.push(
      <div
        key="silence"
        className="banner banner--warn"
        role="status"
        data-testid="capture-silence"
      >
        <div className="banner__title">I'm not hearing anything</div>
        <div className="banner__body">
          No sound for 8 seconds. Check that the right microphone is on and not muted. Silence isn't
          saved as a note.
        </div>
        <div className="banner__actions">
          <button
            type="button"
            className="btn btn--md btn--secondary"
            onClick={() => document.getElementById('capture-device')?.focus()}
          >
            Switch microphone
          </button>
          <button
            type="button"
            className="btn btn--md btn--secondary"
            onClick={() => controller.keepListening()}
          >
            Keep listening
          </button>
        </div>
      </div>,
    );
  }

  if (snapshot.state === 'auto_paused') {
    banners.push(
      <div
        key="auto-paused"
        className="banner banner--warn"
        role="status"
        data-testid="capture-auto-paused"
      >
        <div className="banner__title">The recording paused itself</div>
        <div className="banner__body">
          30 seconds of silence. Anything you said before that is already saved. Recording resumes
          only when you say so.
        </div>
        <div className="banner__actions">
          <button
            type="button"
            className="btn btn--md btn--primary"
            onClick={() => controller.resume()}
          >
            Resume recording
          </button>
        </div>
      </div>,
    );
  }

  if (snapshot.offline && (live || snapshot.state === 'stopping')) {
    banners.push(
      <div
        key="offline"
        className="banner banner--warn capture-offline-banner"
        role="status"
        data-testid="capture-offline"
      >
        <div className="capture-offline-banner__head">
          <Icon
            name="wifi-off"
            size={20}
            strokeWidth={2}
            className="capture-offline-banner__icon"
          />
          <div className="banner__title">No connection</div>
        </div>
        <div className="banner__body">
          Keep talking. Audio is saved on this device; {formatClock(snapshot.pendingMs)} will upload
          when you're back online. Saved on the server through{' '}
          {formatClock(snapshot.savedThroughMs)}.
        </div>
      </div>,
    );
  }

  if (snapshot.storageWarning) {
    banners.push(
      <div
        key="storage"
        className="banner banner--warn"
        role="status"
        data-testid="capture-storage-full"
      >
        <div className="banner__title">Storage is full</div>
        <div className="banner__body">{snapshot.storageWarning}</div>
      </div>,
    );
  }

  if (snapshot.error && !snapshot.suspendedNotice && (live || snapshot.state === 'stopping')) {
    banners.push(
      <div key="error" className="banner banner--warn" role="status" data-testid="capture-error">
        <div className="banner__title">Upload problem</div>
        <div className="banner__body">{snapshot.error}</div>
        <div className="banner__actions">
          <button
            type="button"
            className="btn btn--md btn--secondary"
            onClick={() => void controller.retry()}
          >
            Try again
          </button>
        </div>
      </div>,
    );
  }

  if (banners.length === 0) return null;
  return (
    <div className="capture-states" data-testid="capture-live-states">
      {banners}
    </div>
  );
}

/** Everything at once: what the feedback docks render. */
export function CaptureStateBanners(props: CaptureStateBannersProps): ReactElement | null {
  const session = CaptureSessionBanners(props);
  const live = CaptureLiveBanners(props);
  if (session === null && live === null) return null;
  return (
    <div className="capture-states capture-states--dock" data-testid="capture-states">
      {session}
      {live}
    </div>
  );
}
