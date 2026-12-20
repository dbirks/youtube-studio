/**
 * Review shows the latest ready revision; a newer one being made, or one that failed, used to be
 * invisible there (seen live: the director said "I will change ..." and the revision then failed
 * with nothing on the screen). This line says what happened to the newer revision, with Retry or
 * Continue when it stopped.
 */

import { useRevisionRetry } from '../../api/queries';
import type { Candidate } from '../../api/types';
import { plainFailureSummary } from '../../ui';
import { newestRevision } from './CandidateList';
import { isStoppableRevision, isStoppedRevision } from './stop';

export function newerRevisionOf(candidate: Candidate | null, watchingNumber: number | null) {
  if (candidate === null) return null;
  const newest = newestRevision(candidate);
  if (newest === null || newest.state === 'ready') return null;
  if (watchingNumber !== null && newest.number <= watchingNumber) return null;
  return newest;
}

/** Its own component so the notice needs a query client only when it offers Retry. */
function RetryNewer({ revisionId, stopped }: { revisionId: string; stopped: boolean }) {
  const retry = useRevisionRetry();
  // Only while the request is in flight: a retry that fails again must offer Try again again (seen live).
  const busy = retry.isPending;
  return (
    <button
      type="button"
      className="btn btn--sm btn--secondary"
      data-testid="review-newer-retry"
      disabled={busy}
      onClick={() => retry.mutate(revisionId)}
    >
      {busy ? 'Retrying…' : stopped ? 'Continue' : 'Try again'}
    </button>
  );
}

export function NewerRevision({
  candidate,
  watchingNumber,
}: {
  candidate: Candidate | null;
  watchingNumber: number | null;
}) {
  const newest = newerRevisionOf(candidate, watchingNumber);
  if (newest === null) return null;
  const stopped = isStoppedRevision(newest);
  const watching = watchingNumber !== null ? ` You are watching revision ${watchingNumber}.` : '';
  let text: string;
  if (stopped) {
    text = `Revision ${newest.number} was stopped. What was finished is kept.`;
  } else if (newest.state === 'failed') {
    text = `Revision ${newest.number} could not be finished: ${plainFailureSummary(newest.error)}`;
  } else if (isStoppableRevision(newest)) {
    const percent = newest.progress !== null ? ` ${Math.round(newest.progress * 100)}%` : '';
    text = `Revision ${newest.number} is being made (${newest.state}${percent}).${watching}`;
  } else {
    return null;
  }
  const canRetry = stopped || newest.state === 'failed' || newest.stuck_queued === true;
  return (
    <p
      className={`review__newer${newest.state === 'failed' && !stopped ? ' review__newer--failed' : ''}`}
      data-testid="review-newer-revision"
      data-state={stopped ? 'stopped' : newest.state}
    >
      <span>{text}</span>
      {canRetry ? <RetryNewer revisionId={newest.id} stopped={stopped} /> : null}
    </p>
  );
}
