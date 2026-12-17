/**
 * /projects/:projectId with no page (usage review: it said "Not found").
 * It opens the page that fits the project's state, the same rule the side
 * menu uses for a project link: the review once there is a finished video
 * (state ready or producing, or a suggested revision), the research page
 * while there is nothing to review yet. The project record carries the same
 * fields the menu reads, so an archived or finished project resolves too.
 */

import { Link, Navigate, useParams } from 'react-router';
import { ApiError } from '../../api/client';
import { useProject } from '../../api/queries';
import { Button } from '../../ui';
import NotFoundScreen from '../not-found';

/** The side menu's rule (SideMenu.projectHref via shell data): review when
 * there is something to review, research while there is not. */
export function hasVideoToReview(state: string, suggestedRevisionId: string | null): boolean {
  return state === 'ready' || state === 'producing' || suggestedRevisionId !== null;
}

function isEndpointDown(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === 'network_error' || error.status === 0 || error.status >= 500)
  );
}

export default function ProjectEntryScreen() {
  const { projectId = '' } = useParams<{ projectId: string }>();
  const projectQuery = useProject(projectId);

  if (projectQuery.isPending) {
    return <p className="muted">Loading…</p>;
  }

  if (projectQuery.isError) {
    if (projectQuery.error instanceof ApiError && projectQuery.error.status === 404) {
      return <NotFoundScreen />;
    }
    const down = isEndpointDown(projectQuery.error);
    return (
      <div className="screen-placeholder" data-testid="project-entry-error">
        <h1>Project</h1>
        <p className="muted">
          {down
            ? "Can't reach the studio server. This page loads again when the server is back."
            : "This project can't be opened right now."}
        </p>
        <div className="project-entry__actions">
          <Button variant="secondary" onClick={() => void projectQuery.refetch()}>
            Try again
          </Button>
          <Link className="btn btn--md btn--quiet" to="/">
            Back to Home
          </Link>
        </div>
      </div>
    );
  }

  const project = projectQuery.data.project;
  const target = hasVideoToReview(project.state, project.suggested_revision_id)
    ? 'review'
    : 'research';
  return <Navigate to={`/projects/${project.id}/${target}`} replace />;
}
