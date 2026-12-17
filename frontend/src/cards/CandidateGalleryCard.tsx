/**
 * candidate_gallery card: ready candidates of one project as thumbnails.
 * Intents: open_review(revision_id), compare(revision_ids).
 */

export interface CandidateGalleryCardProps {
  payload: {
    project: string | null;
    candidates: { revision_id: string; title: string; duration_ms: number | null; state: string }[];
  };
  onAction: (intent: string, args?: Record<string, unknown>) => void;
  interactive: boolean;
}

function formatDuration(durationMs: number | null): string {
  if (durationMs === null) return '';
  const totalSeconds = Math.round(durationMs / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = String(totalSeconds % 60).padStart(2, '0');
  return `${minutes}:${seconds}`;
}

export function CandidateGalleryCard({
  payload,
  onAction,
  interactive,
}: CandidateGalleryCardProps) {
  const ready = payload.candidates.filter((candidate) => candidate.state === 'ready');
  const latest = ready[ready.length - 1];
  return (
    <div className="director-card__body">
      <div className="director-card__head">
        <span className="director-card__eyebrow director-card__eyebrow--text2">
          {payload.project ?? 'Project'} · {ready.length} ready
        </span>
      </div>
      <div className="gallery__row">
        {payload.candidates.map((candidate) => (
          <button
            key={candidate.revision_id}
            type="button"
            className="gallery__item"
            disabled={!interactive || candidate.state !== 'ready'}
            onClick={() => onAction('open_review', { revision_id: candidate.revision_id })}
          >
            <span className="gallery__thumb" aria-hidden="true">
              <span className="gallery__play">▶</span>
              {candidate.duration_ms !== null ? (
                <span className="gallery__duration mono">
                  {formatDuration(candidate.duration_ms)}
                </span>
              ) : null}
            </span>
            <span className="gallery__title">{candidate.title}</span>
          </button>
        ))}
      </div>
      <div className="director-card__actions">
        <button
          type="button"
          className="btn btn--md btn--primary"
          disabled={!interactive || latest === undefined}
          onClick={() => {
            if (latest) onAction('open_review', { revision_id: latest.revision_id });
          }}
        >
          Watch latest
        </button>
        <button
          type="button"
          className="btn btn--md btn--secondary"
          disabled={!interactive || ready.length < 2}
          onClick={() =>
            onAction('compare', {
              revision_ids: ready.map((candidate) => candidate.revision_id),
            })
          }
        >
          Compare
        </button>
      </div>
    </div>
  );
}
