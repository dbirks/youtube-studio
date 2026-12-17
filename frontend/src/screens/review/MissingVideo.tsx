/**
 * The notice for a ready revision whose video file is missing (usage
 * review 2026-12): Review, Compare and Versions must never show an
 * empty black player for a version the studio says is ready — the same for
 * a file that exists but fails to load. The notice says what is wrong and
 * offers the remediation: make the version again. "Make it again" uses the
 * contract's POST /api/projects/{id}/more (a director run for this
 * project); a ready revision is terminal, so the retry endpoint does not
 * apply to it.
 */

import { useMutation } from '@tanstack/react-query';
import { useParams } from 'react-router';
import { apiPost } from '../../api/client';
import { Button } from '../../ui';
import './missing-video.css';

export interface MissingVideoProps {
  /** The revision whose video file is missing (the note names it). */
  revision: { id: string; number: number; title: string };
  /** Phone review uses the smaller text. */
  phone?: boolean;
}

export function MissingVideo({ revision, phone = false }: MissingVideoProps) {
  const { projectId = '' } = useParams<{ projectId: string }>();
  const makeAgain = useMutation({
    mutationFn: () =>
      apiPost<{ run_id: string }>(`/projects/${projectId}/more`, {
        note: `Make "${revision.title}" (rev ${String(revision.number)}) again — its video file is missing.`,
      }),
  });

  return (
    <div
      className={`missing-video${phone ? ' missing-video--phone' : ''}`}
      data-testid="missing-video"
    >
      <span className="missing-video__title">The video file of this version is missing.</span>
      <span className="missing-video__hint muted">
        Make it again: ask the director for a new version of this candidate.
      </span>
      {makeAgain.isSuccess ? (
        <span className="missing-video__done" data-testid="missing-video-asked">
          Asked the director to make it again — watch Working now.
        </span>
      ) : (
        <Button
          variant="secondary"
          size={phone ? 'sm' : 'md'}
          disabled={makeAgain.isPending || projectId === ''}
          onClick={() => makeAgain.mutate()}
          data-testid="missing-video-make-again"
        >
          {makeAgain.isPending ? 'Asking…' : 'Make it again'}
        </Button>
      )}
      {makeAgain.isError ? (
        <span className="missing-video__error" data-testid="missing-video-error">
          Could not ask the director just now; try again in a moment.
        </span>
      ) : null}
    </div>
  );
}
