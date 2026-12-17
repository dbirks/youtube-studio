/**
 * Capture screen (handoff 11–13). Phone: full-width; desktop: centred,
 * max 560px (capture.css). No faked transcript text and no "Heard so far"
 * chips: the transcript card only says the transcript appears after stop.
 */

import { useEffect, useState } from 'react';
import type { CaptureSnapshot } from '../../capture/controller';
import { describeServerStatus } from '../../capture/controller';
import { Icon } from '../../ui';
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
let pendingHomeTalk = false;
if (typeof document !== 'undefined') {
  document.addEventListener(
    'click',
    (event) => {
      const target = event.target;
      if (
        target instanceof Element &&
        target.closest('button[aria-label="New voice note"]') !== null
      ) {
        pendingHomeTalk = true;
      }
    },
    true,
  );
}

function takeHomeTalkRequest(): boolean {
  const pending = pendingHomeTalk;
  pendingHomeTalk = false;
  return pending;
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
    if (takeHomeTalkRequest()) void controller.start();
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
  const serverStatusText = describeServerStatus(snapshot.serverStatus);

  return (
    <div className="capture" data-testid="capture-screen" data-state={snapshot.state}>
      {showOffers ? <RecoveryOffers controller={controller} snapshot={snapshot} /> : null}

      {snapshot.notice ? (
        <div className="banner banner--warn" role="status" data-testid="capture-notice">
          <div className="banner__title">Cannot do that</div>
          <div className="banner__body">{snapshot.notice}</div>
        </div>
      ) : null}

      {snapshot.gap ? (
        <div className="banner banner--warn" role="status" data-testid="capture-gap">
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
        </div>
      ) : null}

      {snapshot.suspendedNotice ? (
        <div className="banner banner--warn" role="status" data-testid="capture-suspended">
          <div className="banner__title">Recording was suspended</div>
          <div className="banner__body">{snapshot.error}</div>
        </div>
      ) : null}

      {snapshot.state === 'idle' ||
      snapshot.state === 'requesting' ||
      snapshot.state === 'error' ? (
        <IdleView
          controller={controller}
          snapshot={snapshot}
          onRequest={() => void controller.start()}
        />
      ) : snapshot.state === 'sent' ? (
        <div className="capture__result" data-testid="capture-sent">
          <h1>Sent</h1>
          <p className="muted">
            {formatClock(snapshot.sent?.durationMs ?? 0)} recorded · saved on the server through{' '}
            {formatClock(snapshot.sent?.savedThroughMs ?? 0)}. The transcript appears after you
            stop.
          </p>
          {serverStatusText ? (
            <div
              className="banner banner--warn capture__server-status"
              role="status"
              data-testid="capture-server-status"
            >
              <div className="banner__title">On the server</div>
              <div className="banner__body">{serverStatusText}</div>
            </div>
          ) : null}
          <button
            type="button"
            className="btn btn--lg btn--primary"
            onClick={() => void controller.start()}
          >
            New recording
          </button>
        </div>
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
            <span className="capture__saved" data-testid="capture-saved-through">
              <Icon name="check" size={14} strokeWidth={2.2} />
              Saved on the server through {formatClock(snapshot.savedThroughMs)}
              {snapshot.pendingMs > 0
                ? ` · ${formatClock(snapshot.pendingMs)} waiting on this device`
                : ''}
            </span>
          </div>

          <Waveform
            level={snapshot.level}
            active={live}
            micOk={snapshot.micOk}
            reducedMotion={reducedMotion}
          />

          <div className="capture__stack">
            {snapshot.state === 'silent_warning' ? (
              <>
                <div className="banner banner--warn" role="status" data-testid="capture-silence">
                  <div className="banner__title">I'm not hearing anything</div>
                  <div className="banner__body">
                    No sound for 8 seconds. Check that the right microphone is on and not muted.
                    Silence isn't saved as a note.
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
                </div>
                <p className="capture__footnote">
                  After 30 s of silence the recording pauses itself. Anything you said before that
                  is already saved.
                </p>
              </>
            ) : null}

            {snapshot.state === 'auto_paused' ? (
              <div className="banner banner--warn" role="status" data-testid="capture-auto-paused">
                <div className="banner__title">The recording paused itself</div>
                <div className="banner__body">
                  30 seconds of silence. Anything you said before that is already saved. Recording
                  resumes only when you say so.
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
              </div>
            ) : null}

            {snapshot.offline && (live || snapshot.state === 'stopping') ? (
              <div className="banner banner--warn" role="status" data-testid="capture-offline">
                <div className="banner__title">No connection</div>
                <div className="banner__body">
                  Keep talking. Audio is saved on this device; {formatClock(snapshot.pendingMs)}{' '}
                  will upload when you're back online. Saved on the server through{' '}
                  {formatClock(snapshot.savedThroughMs)}.
                </div>
              </div>
            ) : null}

            {snapshot.storageWarning ? (
              <div className="banner banner--warn" role="status" data-testid="capture-storage-full">
                <div className="banner__title">Storage is full</div>
                <div className="banner__body">{snapshot.storageWarning}</div>
              </div>
            ) : null}

            {snapshot.error && !snapshot.suspendedNotice ? (
              <div className="banner banner--warn" role="status" data-testid="capture-error">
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
              </div>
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
