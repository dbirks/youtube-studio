/**
 * Stopping a video that is being made (contract: POST /api/revisions/{id}/stop).
 *
 * The owner can stop a queued or in-progress revision; the worker cancels it
 * within seconds, keeps the finished work and marks the revision failed with
 * the plain reason below. The screens show a quiet "Stop" while the video is
 * in progress, "Stopping…" while the cancel settles, and "Stopped" with
 * "Continue" (the retry endpoint continues from the saved steps) afterwards.
 */

/** The error the server writes when the owner stopped the video. */
export const STOPPED_ERROR = 'Stopped by owner';

/** The detail the server writes after a stop settled. */
export const STOPPED_DETAIL = 'Stopped. What was finished is kept; you can continue it.';

/** Contract states in which a revision is still being made (stoppable). */
const STOPPABLE_STATES = new Set([
  'queued',
  'scripting',
  'voicing',
  'animating',
  'rendering',
  'checking',
]);

/** True while a revision is still being made, so it can be stopped. */
export function isStoppableRevision(revision: { state: string }): boolean {
  return STOPPABLE_STATES.has(revision.state);
}

/**
 * True when a failed revision was stopped by the owner rather than failing on
 * its own: the stage then says "Stopped" and offers "Continue" instead of
 * "Render failed" with "Retry".
 */
export function isStoppedRevision(revision: { state: string; error: string | null }): boolean {
  return revision.state === 'failed' && revision.error === STOPPED_ERROR;
}
