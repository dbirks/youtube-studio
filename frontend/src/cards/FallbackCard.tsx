/**
 * fallback card: plain text for a card that failed validation or rendering.
 * No actions, ever (design handoff "Director cards").
 */

export interface FallbackCardProps {
  text: string;
  /** True when the card failed validation; shows the dashed warning frame. */
  invalid?: boolean;
}

export function FallbackCard({ text, invalid = false }: FallbackCardProps) {
  return (
    <div className={`fallback-card${invalid ? ' fallback-card--invalid' : ''}`}>
      {invalid ? (
        <span className="fallback-card__note muted">
          Shown as text: this card couldn't be displayed
        </span>
      ) : null}
      <p className="fallback-card__text text-2">{text}</p>
    </div>
  );
}
