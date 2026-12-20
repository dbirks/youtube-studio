/**
 * Candidate list beside the stage (handoff 02): thumbnail, name, length and
 * state; rendering ones dashed with %; ← → switches. Failed rows keep the
 * reason and offer Retry.
 */

import { useState } from 'react';
import { useRevisionRetry, useRevisionStop } from '../../api/queries';
import type { Candidate, RevisionSummary } from '../../api/types';
import { Poster, plainFailureSummary } from '../../ui';
import { formatTimecode } from '../home/format';
import { isStoppableRevision, isStoppedRevision } from './stop';

export interface CandidateListProps {
  candidates: Candidate[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}

function latestReady(candidate: Candidate): RevisionSummary | null {
  if (candidate.latest_ready_revision_id === null) return null;
  return candidate.revisions.find((r) => r.id === candidate.latest_ready_revision_id) ?? null;
}

export function newestRevision(candidate: Candidate): RevisionSummary | null {
  return [...candidate.revisions].sort((a, b) => b.number - a.number)[0] ?? null;
}

function CandidateRetry({ revision }: { revision: RevisionSummary }) {
  const retry = useRevisionRetry();
  const stopped = isStoppedRevision(revision);
  return (
    <button
      type="button"
      className="candidate__retry"
      disabled={retry.isPending}
      onClick={() => retry.mutate(revision.id)}
    >
      {retry.isPending ? 'Retrying…' : stopped ? 'Continue' : 'Retry'}
    </button>
  );
}

/** Quiet stop for a candidate still being made (nothing is lost). */
function CandidateStop({ revision }: { revision: RevisionSummary }) {
  const stop = useRevisionStop();
  const [requested, setRequested] = useState(false);
  const stopping = stop.isPending || requested;
  return (
    <button
      type="button"
      className="candidate__retry"
      data-testid="candidate-stop"
      disabled={stopping}
      onClick={() => stop.mutate(revision.id, { onSuccess: () => setRequested(true) })}
    >
      {stopping ? 'Stopping…' : 'Stop'}
    </button>
  );
}

/** True when the raw server error adds something to the plain summary, so
 * the row can offer it behind "Details" instead of as the first line
 * (ui-review-fit2 item 4). */
function hasRawDetail(error: string | null): boolean {
  const text = (error ?? '').trim();
  return text !== '' && text !== plainFailureSummary(text);
}

/**
 * Candidate thumbnail: the ready revision's poster_url (contract: the
 * summary carries it, so no whole-revision fetch for an image); the quiet
 * striped placeholder only when the poster is missing (visual review 10).
 */
function CandidateThumb({ revision }: { revision: RevisionSummary }) {
  return (
    <span className="candidate__thumb" aria-hidden="true">
      <Poster src={revision.poster_url} alt="" />
    </span>
  );
}

export function CandidateList({ candidates, selectedId, onSelect }: CandidateListProps) {
  return (
    <div className="candidates" data-testid="candidate-list">
      <span className="section-label">CANDIDATES · ← →</span>
      {candidates.map((candidate) => {
        const ready = latestReady(candidate);
        const selected = candidate.id === selectedId;
        if (ready !== null) {
          return (
            <button
              key={candidate.id}
              type="button"
              className={`candidate${selected ? ' candidate--selected' : ''}`}
              aria-pressed={selected}
              data-testid="candidate-row"
              onClick={() => onSelect(candidate.id)}
            >
              <CandidateThumb revision={ready} />
              <span className="candidate__copy">
                <span className={`candidate__name${selected ? ' candidate__name--selected' : ''}`}>
                  {candidate.title}
                </span>
                <span className="candidate__meta mono">
                  {formatTimecode(ready.duration_ms ?? 0)}
                  {selected ? ' · watching' : ''}
                </span>
              </span>
            </button>
          );
        }
        const newest = newestRevision(candidate);
        const failed = newest?.state === 'failed';
        /* A queued revision with no workflow progress for over ten minutes
           (its workflow was lost) gets the same Retry as a failed one. */
        const stuckQueued = newest?.state === 'queued' && newest.stuck_queued === true;
        const stopped = newest !== null && isStoppedRevision(newest);
        const percent =
          newest?.progress !== null && newest?.progress !== undefined
            ? Math.round(newest.progress * 100)
            : null;
        return (
          <div
            key={candidate.id}
            className={`candidate candidate--static${failed ? ' candidate--failed' : ''}${
              selected ? ' candidate--selected' : ''
            }`}
            data-testid="candidate-row"
          >
            <button
              type="button"
              className="candidate__select"
              aria-pressed={selected}
              onClick={() => onSelect(candidate.id)}
            >
              <span
                className={`candidate__thumb candidate__thumb--${failed && !stopped ? 'failed' : 'rendering'} mono`}
              >
                {stopped ? '–' : failed ? '✕' : percent === null ? '…' : `${percent}%`}
              </span>
              <span className="candidate__copy">
                <span className="candidate__name">{candidate.title}</span>
                {stopped ? (
                  <span className="candidate__meta mono">Stopped</span>
                ) : failed ? (
                  /* One plain sentence first; the raw check output stays on
                     the phone review and the versions screen behind
                     "Show details" (the row is a button: no details here). */
                  <span className="candidate__meta candidate__meta--failed">
                    {newest !== undefined ? plainFailureSummary(newest.error) : 'render failed'}
                  </span>
                ) : (
                  <span className="candidate__meta mono">
                    {newest?.state ?? 'queued'}
                    {percent !== null ? ` · ${percent}%` : ''}
                  </span>
                )}
              </span>
            </button>
            {(failed || stuckQueued) && newest !== null ? (
              <CandidateRetry revision={newest} />
            ) : newest !== null && isStoppableRevision(newest) ? (
              <CandidateStop revision={newest} />
            ) : null}
            {failed && newest !== null && hasRawDetail(newest.error) ? (
              /* The raw check output stays behind "Details"; the plain
                 summary above is what the owner reads first. */
              <details className="candidate__details" data-testid="candidate-details">
                <summary>Details</summary>
                <span className="candidate__details-text">{newest.error}</span>
              </details>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
