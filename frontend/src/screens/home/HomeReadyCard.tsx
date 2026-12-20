/**
 * "Ready for you" card (handoff 01 Home, canvas R2-home.dc.html): thumbnail,
 * project title, the director's one line on which to watch first, a chip per
 * candidate (rendering ones dashed with %), Watch latest and Compare all.
 */

import { useNavigate } from 'react-router';
import type { Candidate, HomeReady as HomeReadyData, RevisionSummary } from '../../api/types';
import { SectionLabel } from '../../ui';
import { formatTimecode } from './format';
import { posterRevisionFor, ReadyPoster } from './ReadyPoster';

/** The newest ready revision summary across candidates (poster source). */
function latestReadyRevision(candidates: Candidate[]): RevisionSummary | null {
  let best: { readyAt: string; revision: RevisionSummary } | null = null;
  for (const candidate of candidates) {
    const id = candidate.latest_ready_revision_id;
    if (id === null) continue;
    const revision = candidate.revisions.find((item) => item.id === id);
    if (revision === undefined) continue;
    const readyAt = revision.ready_at ?? '';
    if (best === null || readyAt > best.readyAt) best = { readyAt, revision };
  }
  return best?.revision ?? null;
}

/**
 * The director's one line: status line and suggestion, separated by a full
 * stop so they never run together ("1 rendering Start with…").
 */
function readyLine(statusLine: string, suggestion: string | null): string {
  if (suggestion === null || suggestion === '') return statusLine;
  if (statusLine === '') return suggestion;
  return statusLine.endsWith('.') || statusLine.endsWith('!') || statusLine.endsWith('?')
    ? `${statusLine} ${suggestion}`
    : `${statusLine}. ${suggestion}`;
}

/**
 * Name the videos in the director's recommendation (ui-screens-fit item 6).
 * Older picks stored the revision id the pick-first model was told to name
 * ("Watch 4bbc8b63 first…"); the card reads the video's title instead. Same
 * rule as the backend's GET /api/home: match the full uuid and the
 * 8-character prefix against the project's revisions, longest first, and
 * swap in the candidate's title.
 */
function namedSuggestion(ready: HomeReadyData): string | null {
  const suggestion = ready.project.suggestion;
  if (suggestion === null || suggestion === '') return suggestion;
  const pairs: [string, string][] = [];
  for (const candidate of ready.candidates) {
    for (const revision of candidate.revisions) {
      pairs.push([revision.id, candidate.title]);
      const short = revision.id.split('-')[0];
      if (short !== undefined && short !== '') pairs.push([short, candidate.title]);
    }
  }
  pairs.sort((a, b) => b[0].length - a[0].length);
  let text = suggestion;
  for (const [token, title] of pairs) {
    text = text.split(token).join(title);
  }
  return text;
}

function CandidateChips({ candidates }: { candidates: Candidate[] }) {
  const navigate = useNavigate();
  return (
    <div className="ready-card__chips">
      {candidates.map((candidate) => {
        const ready = candidate.latest_ready_revision_id !== null;
        const failed = !ready && candidate.revisions.some((r) => r.state === 'failed');
        const rendering = !ready && !failed;
        const revision = candidate.revisions.find(
          (r) => r.id === candidate.latest_ready_revision_id,
        );
        const progress = candidate.revisions.find((r) => r.progress !== null);
        const label = ready
          ? `${candidate.title} · ${formatTimecode(revision?.duration_ms ?? 0)}`
          : rendering
            ? `${candidate.title} · ${Math.round((progress?.progress ?? 0) * 100)}%`
            : `${candidate.title} · failed`;
        if (ready) {
          return (
            <button
              key={candidate.id}
              type="button"
              className="chip chip--candidate"
              onClick={() =>
                navigate(`/projects/${candidate.project_id}/review?candidate=${candidate.id}`)
              }
            >
              {label}
            </button>
          );
        }
        return (
          <span
            key={candidate.id}
            className={`chip chip--candidate${rendering ? ' chip--dashed' : ''}${failed ? ' chip--failed' : ''}`}
          >
            {label}
          </span>
        );
      })}
    </div>
  );
}

export function HomeReadyCard({ ready }: { ready: HomeReadyData }) {
  const navigate = useNavigate();
  /* The latest ready revision represents the project, unless it serves no
     poster and an earlier ready one does (walk-fixes1: the thumbnail was an
     empty dark box on the real app). */
  const posterRevision = posterRevisionFor(latestReadyRevision(ready.candidates), ready.candidates);
  const project = ready.project;
  const line = readyLine(project.status_line, namedSuggestion(ready));

  return (
    <div className="ready-card" data-testid="ready-card">
      <div className="ready-card__thumb">
        <ReadyPoster revision={posterRevision} />
      </div>
      <div className="ready-card__body">
        <SectionLabel>READY FOR YOU</SectionLabel>
        <span className="ready-card__title">{project.title}</span>
        <span className="ready-card__line text-2">{line}</span>
        <CandidateChips candidates={ready.candidates} />
        <div className="ready-card__actions">
          <button
            type="button"
            className="btn btn--lg btn--primary"
            onClick={() => navigate(`/projects/${project.id}/review`)}
          >
            ▶&nbsp; Watch latest
          </button>
          <button
            type="button"
            className="btn btn--lg btn--secondary"
            onClick={() => navigate(`/projects/${project.id}/compare`)}
          >
            Compare all
          </button>
        </div>
      </div>
    </div>
  );
}
