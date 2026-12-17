/**
 * evidence card: one claim, its status tag, where the source says it, and
 * where it is used. Intents: open_source, open_usage.
 */

import { Tag } from '../ui';

export interface EvidenceCardProps {
  payload: {
    claim: string;
    status: 'sourced' | 'assumed' | 'disputed' | 'measured' | 'derived';
    source: {
      title: string;
      url: string;
      locator: string | null;
      retrieved_at: string | null;
    } | null;
    used_in: string[];
  };
  onAction: (intent: string, args?: Record<string, unknown>) => void;
  interactive: boolean;
}

/** Sourced, measured and worked-out evidence shows the ok "source" tag; disputed and
 * assumed show the amber "assumed" tag (handoff tokens). */
function tagKind(status: EvidenceCardProps['payload']['status']): 'source' | 'assumed' {
  return status === 'sourced' || status === 'measured' || status === 'derived'
    ? 'source'
    : 'assumed';
}

function formatRetrieved(retrievedAt: string | null): string {
  if (retrievedAt === null) return '';
  const date = new Date(retrievedAt);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

export function EvidenceCard({ payload, onAction, interactive }: EvidenceCardProps) {
  return (
    <div className="director-card__body">
      <div className="director-card__head">
        <span className="director-card__eyebrow director-card__eyebrow--text2">Evidence</span>
      </div>
      <div className="claim-row">
        <Tag kind={tagKind(payload.status)}>{payload.status}</Tag>
        <span className="claim-row__text">{payload.claim}</span>
      </div>
      {payload.source ? (
        <div className="evidence__source">
          <a
            href={payload.source.url}
            target="_blank"
            rel="noreferrer"
            className="evidence__source-link"
            onClick={() => onAction('open_source', { url: payload.source?.url })}
          >
            {payload.source.title}
          </a>
          <span className="evidence__source-meta mono muted">
            {payload.source.locator ? `section “${payload.source.locator}” · ` : ''}
            {formatRetrieved(payload.source.retrieved_at) !== ''
              ? `retrieved ${formatRetrieved(payload.source.retrieved_at)}`
              : ''}
          </span>
        </div>
      ) : null}
      {payload.used_in.length > 0 ? (
        <div className="evidence__used">
          <span className="muted">Used in: {payload.used_in.join(', ')}</span>
          <button
            type="button"
            className="btn btn--sm btn--quiet btn--underline"
            disabled={!interactive}
            onClick={() => onAction('open_usage')}
          >
            Show usage
          </button>
        </div>
      ) : null}
    </div>
  );
}
