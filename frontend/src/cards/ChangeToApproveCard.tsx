/**
 * change_to_approve card: everything that writes to YouTube goes through
 * here (ADR 0009). Per-item before/after, kept fields listed. The Approve
 * control is rendered by the app, not described by the agent, and posts the
 * fixed `approve` intent. Intents: approve, edit, reject.
 */

export interface ChangeToApproveCardProps {
  payload: {
    target: string;
    summary: string;
    items: { video: string; field: string; before: string; after: string }[];
    kept_fields: string[];
    skipped: string[];
  };
  onAction: (intent: string, args?: Record<string, unknown>) => void;
  interactive: boolean;
}

export function ChangeToApproveCard({ payload, onAction, interactive }: ChangeToApproveCardProps) {
  const count = payload.items.length;
  return (
    <div className="director-card__body">
      <div className="director-card__head">
        <span className="director-card__eyebrow director-card__eyebrow--info">
          {payload.target === '' ? 'Channel' : payload.target} · {count}{' '}
          {count === 1 ? 'video' : 'videos'} would change
        </span>
      </div>
      <p className="director-card__text">{payload.summary}</p>
      <div className="change__items">
        {payload.items.map((item) => (
          <div key={`${item.video}-${item.field}`} className="change__item">
            <span className="change__video">{item.video}</span>
            <span className="change__diff mono">
              <span className="change__before">…{item.before}</span>
              <span className="change__after">+ {item.after}</span>
            </span>
          </div>
        ))}
      </div>
      <p className="director-card__aside">
        {payload.kept_fields.length > 0
          ? `${payload.kept_fields.join(', ')} ${payload.kept_fields.length === 1 ? 'is' : 'are'} kept.`
          : ''}
        {payload.skipped.length > 0
          ? ` ${payload.skipped.length} ${payload.skipped.length === 1 ? 'video' : 'videos'} skipped.`
          : ''}
      </p>
      <div className="director-card__actions">
        <button
          type="button"
          className="btn btn--md btn--primary"
          disabled={!interactive}
          onClick={() => onAction('approve')}
        >
          Approve {count === 1 ? 'change' : `${count} changes`}
        </button>
        <button
          type="button"
          className="btn btn--md btn--secondary"
          disabled={!interactive}
          onClick={() => onAction('edit')}
        >
          Edit
        </button>
        <button
          type="button"
          className="btn btn--md btn--quiet"
          disabled={!interactive}
          onClick={() => onAction('reject')}
        >
          Reject
        </button>
      </div>
    </div>
  );
}
