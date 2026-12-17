/**
 * The "More like this" button on each treatment: it starts a voice note
 * (capture kind "note") anchored to that treatment, the way the review dock
 * anchors remarks to a revision and time. The anchor is one context event of
 * type "treatment" recorded right after the session starts; the capture API
 * stores event types as plain strings, and the director resolves the note
 * into a remark from the events (capture-api). Errors surface through the
 * shared capture snapshot, so this button only starts and stops.
 */

import { useState } from 'react';
import { isLiveState } from '../../capture/states';
import { useCaptureController } from '../capture/useCaptureController';
import type { ResearchTreatment } from './types';

export function MoreLikeThis({ treatment }: { treatment: ResearchTreatment }) {
  const { controller, snapshot } = useCaptureController();
  const [attempted, setAttempted] = useState(false);
  const recording = isLiveState(snapshot.state);

  const toggle = async (): Promise<void> => {
    const state = controller.getSnapshot().state;
    if (isLiveState(state) || state === 'stopping') {
      void controller.stop();
      return;
    }
    setAttempted(true);
    await controller.start(undefined, 'note');
    /* Anchor this recording to the treatment it is about. The controller
       refuses context when nothing is live, so a failed mic start is a
       no-op here and the snapshot carries the reason. */
    if (isLiveState(controller.getSnapshot().state)) {
      await controller.recordContext('treatment' as never, {
        treatment_title: treatment.title,
      });
    }
  };

  return (
    <div className="research__voice">
      <button
        type="button"
        className={`btn btn--md btn--secondary research__more-like${
          recording ? ' research__more-like--recording' : ''
        }`}
        data-testid="more-like-this"
        aria-pressed={recording}
        onClick={() => void toggle()}
      >
        {recording ? 'Stop' : 'More like this'}
      </button>
      <span className="muted research__voice-hint">
        {recording
          ? `Recording · ${Math.floor(snapshot.elapsedMs / 1000)}s — speak, then stop`
          : 'Talk by voice; the note anchors to this idea'}
      </span>
      {attempted && snapshot.state === 'error' && snapshot.error !== null ? (
        <span className="research__voice-error" data-testid="voice-error">
          {snapshot.error}
        </span>
      ) : null}
    </div>
  );
}
