/**
 * The empty state for a project id the server does not know: GET answers
 * 404, which is the server answering — the link is old or the project was
 * removed. Only real network failures say "Can't reach the studio server"
 * (ui-screens-fit item 5: tell 404 from network errors). Every project
 * route (review, compare, versions, narrate, publish) shows this on 404.
 */

import { Button } from './Button';

export interface ProjectNotFoundProps {
  /**
   * True when the phone header already shows "Project not found" (the
   * full-screen phone review route raises the header for this state,
   * walk-fixes1): the body skips its own heading so the title is not
   * repeated (phone rule 1).
   */
  hideHeading?: boolean;
}

export function ProjectNotFound({ hideHeading = false }: ProjectNotFoundProps) {
  return (
    <div className="screen-placeholder" data-testid="project-not-found">
      {hideHeading ? null : <h1>Project not found</h1>}
      <p className="muted">
        The link may be old, or the project was removed. Nothing of yours was lost.
      </p>
      <Button href="/library" variant="secondary">
        Go to Library
      </Button>
    </div>
  );
}
