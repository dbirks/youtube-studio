/**
 * Capture screen (handoff 11–13). Phone: full-width; desktop: centred,
 * max 560px (capture.css). No faked transcript text and no "Heard so far"
 * chips: the transcript card only says the transcript appears after stop.
 */

import { useEffect, useState } from 'react';
import type { CaptureSnapshot } from '../../capture/controller';
import { CaptureLiveBanners, CaptureSessionBanners } from '../../capture/states';
import { Icon } from '../../ui';
import { SentFollowUp } from './SentFollowUp';
import { requestStartTalk, takeStartTalkRequest } from './startTalk';
import { Waveform } from './Waveform';
import './capture.css';
import {
  formatClock,
  formatWallClock,
  useCaptureController,
  useReducedMotion,
} from './useCaptureController';

/** Test seam for e2e assertions (capture e2e specs). */
declare global {
  interface Window {
    __studioCapture?: {
      recordContext: (type: string, payload: Record<string, unknown>) => void;
      recordingMs: () => number;
      getClientId: () => string | null;
      getServerId: () => string | null;
      getSnapshot: () => CaptureSnapshot;
    };
  }
}

// A tap on the Home mic means "start talking"; starting once the capture
// screen mounts avoids a second tap and works even when the connection
// dropped while Home was open (this module is loaded eagerly at app start).
// The N shortcut raises the same request from anywhere (startTalk.ts).
if (typeof document !== 'undefined') {
  document.addEventListener(
    'click',
    (event) => {
      const target = event.target;
      if (
        target instanceof Element &&
        target.closest('button[aria-label="New voice note"]') !== null
      ) {
        requestStartTalk();
      }
    },
    true,
  );
}

export default function CaptureScreen() {
  const { controller, snapshot } = useCaptureController();
  const reducedMotion = useReducedMotion();
  const [confirmingDiscard, setConfirmingDiscard] = useState(false);

  useEffect(() => {
    document.body.dataset.screen = 'capture';
    window.__studioCapture = {
      recordContext: (type, payload) => void controller.recordContext(type as never, payload),
      recordingMs: () => controller.recordingMs(),
      getClientId: () => controller.currentClientId(),
      getServerId: () => controller.currentServerId(),
      getSnapshot: () => controller.getSnapshot(),
    };
    return () => {
      delete document.body.dataset.screen;
      delete window.__studioCapture;
    };
  }, [controller]);

  useEffect(() => {
    /* A pending start request (Home/phone mic click) starts the recording
       when this screen mounts: the tap was the user gesture, so there is no
       second tap. The N shortcut starts the controller before it mounts. */
    if (takeStartTalkRequest()) void controller.start();
  }, [controller]);

  const live =
    snapshot.state === 'recording' ||
    snapshot.state === 'silent_warning' ||
    snapshot.state === 'auto_paused' ||
    snapshot.state === 'paused';
  const showOffers =
    snapshot.recovery.length > 0 &&
    !live &&
    snapshot.state !== 'stopping' &&
    snapshot.state !== 'requesting';

  return (
    <div className="capture" data-testid="capture-screen" data-state={snapshot.state}>
      {showOffers ? <RecoveryOffers controller={controller} snapshot={snapshot} /> : null}

      <CaptureSessionBanners controller={controller} snapshot={snapshot} />

      {snapshot.state === 'idle' ||
      snapshot.state === 'requesting' ||
      snapshot.state === 'error' ? (
        <IdleView
          controller={controller}
          snapshot={snapshot}
          onRequest={() => void controller.start()}
        />
      ) : snapshot.state === 'sent' ? (
        <SentFollowUp
          controller={controller}
          serverStatus={snapshot.serverStatus}
          durationMs={snapshot.sent?.durationMs ?? 0}
        />
      ) : snapshot.state === 'nothing_heard' ? (
        <div className="capture__result" data-testid="capture-nothing-heard">
          <h1>Nothing was heard, so nothing was sent</h1>
          <p className="muted">The raw recording is kept until you dismiss it.</p>
          <div className="capture__actions">
            <button
              type="button"
              className="btn btn--md btn--secondary"
              onClick={() => void controller.listenNothingHeard()}
            >
              Listen
            </button>
            <button
              type="button"
              className="btn btn--md btn--primary"
              data-testid="capture-send-anyway"
              disabled={snapshot.busy}
              onClick={() => void controller.sendNothingHeardAnyway()}
            >
              Send it anyway
            </button>
            <button
              type="button"
              className="btn btn--md btn--secondary"
              onClick={() => void controller.dismissNothingHeard()}
            >
              Dismiss
            </button>
          </div>
        </div>
      ) : (
        <>
          <div className="capture__head">
            <span className="capture__kind">NEW NOTE</span>
            <DeviceControl controller={controller} snapshot={snapshot} />
          </div>

          <div className="capture__timer-block">
            <span
              className={`capture__timer${
                snapshot.state === 'silent_warning' || snapshot.state === 'auto_paused'
                  ? ' capture__timer--grey'
                  : ''
              }`}
              data-testid="capture-timer"
            >
              {formatClock(snapshot.elapsedMs)}
            </span>
            {snapshot.totalSpeechMs === 0 && !snapshot.micOk ? (
              /* Design 12: nothing but silence was captured, and silence is
                 never filed as a note — so do not claim saved audio. */
              <span className="capture__saved" data-testid="capture-saved-through">
                Silence isn't saved as a note.
              </span>
            ) : snapshot.savedThroughMs === 0 ? (
              /* No chunk acknowledged yet (small-ui-left item 3): the line
                 used to read "Saved on the server through 0:00" for a tick
                 after recording starts. Say saving instead. */
              <span className="capture__saved" data-testid="capture-saved-through">
                Saving…
              </span>
            ) : (
              <span className="capture__saved" data-testid="capture-saved-through">
                <Icon name="check" size={14} strokeWidth={2.2} />
                Saved on the server through {formatClock(snapshot.savedThroughMs)}
                {snapshot.pendingMs > 0
                  ? ` · ${formatClock(snapshot.pendingMs)} waiting on this device`
                  : ''}
              </span>
            )}
          </div>

          <Waveform
            level={snapshot.level}
            active={live}
            micOk={snapshot.micOk}
            reducedMotion={reducedMotion}
          />

          <div className="capture__stack">
            <CaptureLiveBanners controller={controller} snapshot={snapshot} />
            {snapshot.state === 'silent_warning' ? (
              <p className="capture__footnote">
                After 30 s of silence the recording pauses itself. Anything you said before that is
                already saved.
              </p>
            ) : null}
          </div>

          <div className="capture__transcript" data-testid="capture-transcript">
            <span className="section-label">
              {snapshot.offline && live ? 'TRANSCRIPT · PAUSED OFFLINE' : 'TRANSCRIPT'}
            </span>
            <p>The transcript appears after you stop.</p>
            {snapshot.offline && live ? (
              <span className="capture__transcript-note">The rest appears after upload.</span>
            ) : null}
          </div>

          <div className="capture__controls">
            {confirmingDiscard ? (
              <>
                <button
                  type="button"
                  className="btn btn--md btn--secondary"
                  data-testid="capture-discard-confirm"
                  onClick={() => {
                    setConfirmingDiscard(false);
                    void controller.discard();
                  }}
                >
                  Discard for good
                </button>
                <button
                  type="button"
                  className="btn btn--md btn--quiet"
                  onClick={() => setConfirmingDiscard(false)}
                >
                  Keep recording
                </button>
              </>
            ) : (
              <button
                type="button"
                className="capture__discard"
                data-testid="capture-discard"
                onClick={() => setConfirmingDiscard(true)}
              >
                Discard
              </button>
            )}
            <button
              type="button"
              className="capture__stop"
              aria-label="Stop and send to the director"
              data-testid="capture-stop"
              disabled={snapshot.state === 'stopping'}
              onClick={() => void controller.stop()}
            >
              <span className="capture__stop-square" />
            </button>
            <button
              type="button"
              className="capture__pause"
              data-testid="capture-pause"
              disabled={snapshot.state === 'stopping'}
              onClick={() =>
                snapshot.state === 'paused' ? controller.resume() : controller.pause()
              }
            >
              {snapshot.state === 'paused' ? 'Resume' : 'Pause'}
            </button>
          </div>
        </>
      )}
    </div>
  );
}

function RecoveryRow({
  controller,
  offer,
}: {
  controller: ReturnType<typeof useCaptureController>['controller'];
  offer: NonNullable<CaptureSnapshot['recovery']>[number];
}) {
  return (
    <div className="capture__offer" data-testid="capture-recovery" data-client-id={offer.clientId}>
      <p>
        A recording from {formatWallClock(offer.startedAt)} was interrupted ·{' '}
        {formatClock(offer.savedThroughMs)} saved
      </p>
      <div className="capture__offer-actions">
        <button
          type="button"
          className="btn btn--md btn--primary"
          onClick={() => void controller.sendRecovery(offer)}
        >
          Send
        </button>
        <button
          type="button"
          className="btn btn--md btn--secondary"
          onClick={() => void controller.discardRecovery(offer)}
        >
          Discard
        </button>
      </div>
    </div>
  );
}

function RecoveryOffers({
  controller,
  snapshot,
}: {
  controller: ReturnType<typeof useCaptureController>['controller'];
  snapshot: CaptureSnapshot;
}) {
  const [expanded, setExpanded] = useState(false);
  const [newest, ...others] = snapshot.recovery;
  if (!newest) return null;
  return (
    <div className="capture__offers" data-testid="capture-offers">
      <RecoveryRow controller={controller} offer={newest} />
      {others.length > 0 ? (
        <details
          className="capture__more-offers"
          data-testid="capture-more-offers"
          open={expanded}
          onToggle={(event) => setExpanded(event.currentTarget.open)}
        >
          <summary>
            {others.length} more interrupted {others.length === 1 ? 'recording' : 'recordings'}
          </summary>
          <div className="capture__offers-list">
            {others.map((offer) => (
              <RecoveryRow key={offer.clientId} controller={controller} offer={offer} />
            ))}
          </div>
        </details>
      ) : null}
    </div>
  );
}

function IdleView({
  controller,
  snapshot,
  onRequest,
}: {
  controller: ReturnType<typeof useCaptureController>['controller'];
  snapshot: ReturnType<typeof useCaptureController>['snapshot'];
  onRequest: () => void;
}) {
  return (
    <div className="capture__hero" data-testid="capture-idle">
      {snapshot.state === 'requesting' ? null : (
        <button
          type="button"
          className="mic mic--80"
          aria-label="Start recording"
          data-testid="capture-start"
          onClick={onRequest}
        >
          <Icon name="mic" size={32} strokeWidth={2} />
        </button>
      )}
      <p>{snapshot.state === 'requesting' ? 'Asking for the microphone…' : 'Tap to talk'}</p>
      {snapshot.error ? (
        <div className="banner banner--warn" role="alert" data-testid="capture-mic-error">
          <div className="banner__title">Microphone</div>
          <div className="banner__body">{snapshot.error}</div>
          <div className="banner__actions">
            <button type="button" className="btn btn--md btn--secondary" onClick={onRequest}>
              Try again
            </button>
          </div>
        </div>
      ) : null}
      <DeviceControl controller={controller} snapshot={snapshot} />
    </div>
  );
}

function DeviceControl({
  controller,
  snapshot,
}: {
  controller: ReturnType<typeof useCaptureController>['controller'];
  snapshot: ReturnType<typeof useCaptureController>['snapshot'];
}) {
  if (snapshot.devices.length > 1) {
    return (
      <select
        id="capture-device"
        className="capture__device"
        aria-label="Microphone"
        data-testid="capture-device-select"
        value={snapshot.currentDeviceId ?? ''}
        onChange={(event) => void controller.switchDevice(event.target.value)}
      >
        {snapshot.devices.map((device) => (
          <option key={device.deviceId} value={device.deviceId}>
            {device.label}
          </option>
        ))}
      </select>
    );
  }
  return (
    <span className="capture__device" data-testid="capture-device-label">
      {snapshot.deviceLabel ?? 'Microphone'}
    </span>
  );
}
