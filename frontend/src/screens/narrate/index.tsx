/**
 * Record narration (handoff 05): the video muted and following the voice, a
 * teleprompter with done lines dimmed, the current line large and the next
 * lines readable, stop (orange), Redo this line and Pause, and the takes
 * list with the synthetic voice.
 *
 * The contract (docs/contracts/app.md, capture-api.md) has no narration
 * endpoints yet: no take list, no start/stop-take, no per-take audio. The
 * screen is built from the revision's script and voice; recording and the
 * takes list say in plain words that the server cannot do them yet, and
 * the exact endpoints needed are recorded in the task report. Nothing here
 * pretends a take was recorded.
 */

import { Link, useParams, useSearchParams } from 'react-router';
import { useProject, useRevision } from '../../api/queries';
import type { Revision } from '../../api/types';
import { formatTimecode } from '../home/format';
import './narrate.css';

function pickRevisionId(
  candidates: {
    latest_ready_revision_id: string | null;
    revisions: { id: string; number: number }[];
  }[],
  suggestedRevisionId: string | null,
): string | null {
  if (suggestedRevisionId !== null) {
    const owner = candidates.find((candidate) =>
      candidate.revisions.some((revision) => revision.id === suggestedRevisionId),
    );
    if (owner) return suggestedRevisionId;
  }
  for (const candidate of candidates) {
    if (candidate.latest_ready_revision_id !== null) {
      return candidate.latest_ready_revision_id;
    }
  }
  return candidates[0]?.revisions[0]?.id ?? null;
}

function Teleprompter({ revision, activeIndex }: { revision: Revision; activeIndex: number }) {
  return (
    <div className="narrate__prompter" data-testid="narrate-prompter">
      {revision.script.map((line, index) => {
        const done = index < activeIndex;
        const current = index === activeIndex;
        return (
          <p
            key={line.id}
            className={`narrate__line${done ? ' narrate__line--done' : ''}${
              current ? ' narrate__line--current' : ''
            }`}
            data-testid="narrate-line"
            data-state={done ? 'done' : current ? 'current' : 'upcoming'}
          >
            <span className="narrate__line-time mono">{formatTimecode(line.start_ms)}</span>
            <span className="narrate__line-text">{line.spoken}</span>
          </p>
        );
      })}
    </div>
  );
}

export default function NarrateScreen() {
  const { projectId = '' } = useParams<{ projectId: string }>();
  const [searchParams] = useSearchParams();
  const projectQuery = useProject(projectId);
  const project = projectQuery.data?.project ?? null;

  /* The narration revision: an explicit ?revision= wins, else the project's
     suggested revision, else the newest ready one. */
  const revisionParam = searchParams.get('revision');
  const suggested =
    revisionParam !== null
      ? revisionParam
      : pickRevisionId(projectQuery.data?.candidates ?? [], project?.suggested_revision_id ?? null);
  const revisionQuery = useRevision(suggested);
  const revision = revisionQuery.data ?? null;

  if (projectQuery.isPending) {
    return (
      <div className="narrate" data-testid="narrate-loading">
        <p className="muted">Loading…</p>
      </div>
    );
  }
  if (projectQuery.isError) {
    return (
      <div className="narrate" data-testid="narrate-error">
        <h1>Record narration</h1>
        <p className="muted">
          Can't reach the studio server. Your script and takes are safe; this page loads again when
          the server is back.
        </p>
      </div>
    );
  }
  if (revision === null) {
    return (
      <div className="narrate" data-testid="narrate-empty">
        <h1>Record narration</h1>
        <p className="muted">
          No revision to narrate yet. The director writes the script first; then the teleprompter
          and the takes live here.
        </p>
        <Link className="btn btn--md btn--secondary" to="/">
          Back to Home
        </Link>
      </div>
    );
  }

  return (
    <div className="narrate" data-testid="narrate">
      <div className="narrate__head">
        <Link to={`/projects/${projectId}/review`} className="narrate__back">
          ← Review
        </Link>
        <h1>Record narration</h1>
        <span className="mono narrate__meta">
          {revision.title} · rev {revision.number}
          {revision.duration_ms !== null ? ` · ${formatTimecode(revision.duration_ms)}` : ''}
        </span>
      </div>

      <div className="narrate__stage">
        <div className="narrate__video-note muted">video muted · follows your voice</div>
        {revision.state === 'ready' ? (
          <div className="narrate__video-box">
            <video
              src={revision.video_url}
              poster={revision.poster_url === '' ? undefined : revision.poster_url}
              muted
              playsInline
              preload="metadata"
              data-testid="narrate-video"
            />
          </div>
        ) : (
          <div className="narrate__video-box narrate__video-box--static">
            <span className="mono">{revision.state}</span>
          </div>
        )}
      </div>

      <div className="narrate__prompter-panel">
        <span className="section-label">TELEPROMPTER</span>
        <Teleprompter revision={revision} activeIndex={0} />
        <p className="narrate__note muted">
          When you stop, the director compares what you said with the script, then re-times the
          visuals and captions to your voice. No take is overwritten.
        </p>
        <div className="narrate__controls">
          <button
            type="button"
            className="btn btn--md btn--primary"
            disabled
            data-testid="narrate-record"
          >
            Recording your narration
          </button>
          <button type="button" className="btn btn--md btn--secondary" disabled>
            Redo this line
          </button>
          <button type="button" className="btn btn--md btn--secondary" disabled>
            Pause
          </button>
        </div>
        <p className="narrate__unavailable" data-testid="narrate-unavailable">
          Recording a take is not available yet: the server has no narration endpoint, so nothing
          can be recorded, kept or re-timed. The script above is ready; when the endpoint lands, the
          takes list appears here and no take is ever overwritten.
        </p>
      </div>

      <div className="narrate__takes">
        <span className="section-label">TAKES</span>
        <p className="muted" data-testid="narrate-takes-empty">
          No takes yet. The takes list (each take, its span and length, its state, and Play) appears
          when the server can store takes.
        </p>
        <div
          className="narrate__take narrate__take--synthetic"
          data-testid="narrate-take-synthetic"
        >
          <span className="narrate__take-name">Synthetic</span>
          <span className="muted">
            {revision.voice.model} · {revision.voice.voice}
            {revision.state === 'ready' ? ` · in rev ${revision.number}` : ''}
          </span>
        </div>
      </div>
    </div>
  );
}
