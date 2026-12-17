/**
 * idea card: a director-proposed topic or draft. Never starts expensive work
 * without a yes. Intents: draft, read_brief, not_now.
 */

export interface IdeaCardProps {
  payload: {
    title: string | null;
    summary: string;
    source: string | null;
    brief_ref: string | null;
  };
  onAction: (intent: string, args?: Record<string, unknown>) => void;
  interactive: boolean;
}

export function IdeaCard({ payload, onAction, interactive }: IdeaCardProps) {
  return (
    <div className="director-card__body">
      <div className="director-card__head">
        <span className="director-card__eyebrow director-card__eyebrow--info">
          Idea from the director
        </span>
        {payload.source !== null ? (
          <span className="director-card__meta mono">from your {payload.source}</span>
        ) : null}
      </div>
      {payload.title !== null &&
      payload.title !== '' &&
      payload.title !== 'Idea from the director' ? (
        <p className="director-card__text">{payload.title}</p>
      ) : null}
      <p className="director-card__text">{payload.summary}</p>
      <div className="director-card__actions">
        <button
          type="button"
          className="btn btn--md btn--secondary"
          disabled={!interactive}
          onClick={() => onAction('draft')}
        >
          Draft the videos
        </button>
        <button
          type="button"
          className="btn btn--md btn--secondary"
          disabled={!interactive || payload.brief_ref === null}
          onClick={() => {
            if (payload.brief_ref !== null)
              onAction('read_brief', { brief_ref: payload.brief_ref });
          }}
        >
          Read the brief
        </button>
        <button
          type="button"
          className="btn btn--md btn--quiet"
          disabled={!interactive}
          onClick={() => onAction('not_now')}
        >
          Not now
        </button>
      </div>
    </div>
  );
}
