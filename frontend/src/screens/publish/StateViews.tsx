/**
 * Publish screen non-content states: loading, request error, endpoint down
 * and "no revision to publish". Plain short text, one retry action.
 */

import { ApiError } from '../../api/client';
import { Button } from '../../ui';

function isEndpointDown(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === 'network_error' || error.status === 0 || error.status >= 500)
  );
}

export function PublishLoading() {
  return (
    <div className="publish" data-testid="publish-loading">
      <h1>Publish</h1>
      <p className="muted">Loading…</p>
    </div>
  );
}

export function PublishError({
  error,
  projectId,
  onRetry,
}: {
  error: unknown;
  projectId?: string;
  onRetry: () => void;
}) {
  const down = isEndpointDown(error);
  return (
    <div className="publish" data-testid={down ? 'publish-down' : 'publish-error'}>
      <h1>Publish</h1>
      <p className="muted publish__state-text">
        {down
          ? "Can't reach the studio server. Nothing is lost; this page loads again when the server is back."
          : "This revision can't be opened for publishing right now."}
      </p>
      <div className="publish__state-actions">
        <Button variant="secondary" onClick={onRetry}>
          Try again
        </Button>
        {projectId ? (
          <Button variant="quiet" href={`/projects/${projectId}/review`}>
            Back to the project
          </Button>
        ) : null}
      </div>
    </div>
  );
}

export function PublishEmpty({ projectId }: { projectId: string | undefined }) {
  return (
    <div className="publish" data-testid="publish-empty">
      <h1>Publish</h1>
      <p className="muted publish__state-text">
        No revision is ready to publish yet. Finish a video in the project first.
      </p>
      <Button variant="secondary" href={`/projects/${projectId ?? ''}/review`}>
        Back to the project
      </Button>
    </div>
  );
}
