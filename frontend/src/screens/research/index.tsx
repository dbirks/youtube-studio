/**
 * Research screen (route /projects/:projectId/research): what the director
 * found during a research run, in reading order — what you asked, the picture
 * in one paragraph with its example, where the picture stops being true, what
 * the viewer should predict, the treatment ideas (which one is being made,
 * matched by title against the project's candidates), the open points, what
 * each task found, the claims as sentences with a mark, and the sources last
 * (docs/contracts/app.md "Research page").
 *
 * The page is what the project link opens while there is no finished video.
 * While research runs it fills in from task/project/message events; a part
 * the director never wrote is missing here too, never invented.
 */

import { useParams } from 'react-router';
import { ApiError } from '../../api/client';
import { useProject } from '../../api/queries';
import { useBodyScreen } from '../home/screenHooks';
import {
  AskSection,
  ClaimsSection,
  ListSection,
  OpenPointsSection,
  PictureSection,
  SourcesSection,
  TasksSection,
  TreatmentsSection,
} from './sections';
import { isEmptyResearch, isResearchActive } from './types';
import { useResearch } from './useResearch';
import './research.css';

export default function ResearchScreen() {
  const { projectId = '' } = useParams<{ projectId: string }>();
  useBodyScreen('research');
  const research = useResearch(projectId);
  /* Candidates answer "which treatment is being made" (title match); the
     project carries the title and the one-line state. */
  const projectQuery = useProject(projectId);

  if (research.isPending) {
    return (
      <div className="research" data-testid="research-loading">
        <p className="muted">Loading…</p>
      </div>
    );
  }

  if (research.isError) {
    const gone = research.error instanceof ApiError && research.error.status === 404;
    return (
      <div className="research" data-testid="research-error">
        <h1>Research</h1>
        <p className="muted research__state-text">
          {gone
            ? 'This project no longer exists.'
            : 'Can’t reach the studio server. The research is safe; this page loads again when the server is back.'}
        </p>
        {!gone ? (
          <button
            type="button"
            className="btn btn--md btn--secondary"
            onClick={() => void research.refetch()}
          >
            Retry
          </button>
        ) : null}
      </div>
    );
  }

  const page = research.data;
  const projectData = projectQuery.data;
  const project = projectData?.project ?? null;

  if (isEmptyResearch(page)) {
    return (
      <div className="research" data-testid="research">
        <header className="research__header">
          <h1>{project?.title ?? 'Research'}</h1>
          <p className="muted">{project?.status_line ?? ''}</p>
        </header>
        <p className="muted research__state-text" data-testid="research-empty">
          The director has not started researching this project yet. Send a note and the research
          will fill in here as it is written.
        </p>
      </div>
    );
  }

  /* "Which one is being made": a treatment whose title matches a candidate
     that already has a revision row (production queued or further). The
     candidate list comes from GET /api/projects/{id}; the research endpoint
     itself does not carry candidates. */
  const treatmentTitles = new Set((page.treatments ?? []).map((t) => t.title));
  const producingTitles = new Set(
    (projectData?.candidates ?? [])
      .filter((candidate) => treatmentTitles.has(candidate.title) && candidate.revisions.length > 0)
      .map((candidate) => candidate.title),
  );

  const active = isResearchActive(page);

  return (
    <div className="research" data-testid="research">
      <header className="research__header">
        <h1>{project?.title ?? 'Research'}</h1>
        <p className="muted research__status" data-testid="research-status">
          {active
            ? 'Research is running — parts appear here as the director writes them.'
            : (project?.status_line ?? '')}
        </p>
      </header>

      <div className="research__reading">
        <AskSection note={page.note} answer={page.answer} />
        {page.mental_object !== null ? (
          <>
            <PictureSection mental={page.mental_object} />
            <ListSection
              label="WHERE THE PICTURE STOPS BEING TRUE"
              testId="research-breaks"
              items={page.mental_object.breaks_at}
            />
            <ListSection
              label="WHAT YOU SHOULD BE ABLE TO PREDICT"
              testId="research-predict"
              items={page.mental_object.viewer_can_predict}
            />
          </>
        ) : null}
        {page.treatments !== null ? (
          <TreatmentsSection treatments={page.treatments} producingTitles={producingTitles} />
        ) : null}
        {page.open_points !== null ? <OpenPointsSection points={page.open_points} /> : null}
        <TasksSection tasks={page.tasks} />
        <ClaimsSection claims={page.claims} />
        <SourcesSection sources={page.sources} />
      </div>
    </div>
  );
}
