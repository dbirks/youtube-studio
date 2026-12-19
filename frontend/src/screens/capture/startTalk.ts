/**
 * Starting a recording from outside the Capture screen (home-truth item 3).
 *
 * Two triggers, one controller:
 * - The N shortcut (and any direct "start now" caller) starts the shared
 *   controller immediately: the key press is the user gesture, and the
 *   recording must not wait for the Capture screen to mount, so the start
 *   happens in the shortcut's own task and the screen simply shows the live
 *   controller when it renders.
 * - The Home/phone mic buttons raise a pending request instead (they are
 *   one click from mounting the screen): the Capture mount effect consumes
 *   it once and starts there. A consumed request never starts a surprise
 *   recording on a later visit.
 */

import { getSharedController } from './useCaptureController';

let pending = false;

/** Raise a pending start request (the mic-button click path). */
export function requestStartTalk(): void {
  pending = true;
}

/** Consume a pending request; true once, for the Capture mount effect. */
export function takeStartTalkRequest(): boolean {
  const was = pending;
  pending = false;
  return was;
}

/**
 * Start the one shared recording controller now, whether or not the Capture
 * screen is mounted. Callers must hold the user gesture (keydown, click);
 * the controller itself refuses (with a notice) when a recording is already
 * requesting or live, and reports a missing microphone as an honest error.
 */
export function startTalkNow(): void {
  void getSharedController().start();
}
