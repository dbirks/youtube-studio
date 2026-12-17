/**
 * Card dispatcher: validates the payload at runtime, renders one component
 * per kind, and shows invalid cards as fallback text with no actions
 * (design handoff "Director cards").
 *
 * Actions post fixed intents to POST /api/cards/{id}/actions. A 409
 * `stale_card` shows "This has changed since it was shown" and refetches
 * (the refetch is wired in useCardAction's onError).
 */

import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { isStaleCardError, useCardAction } from '../api/queries';
import type { Card } from '../api/types';
import { CandidateGalleryCard } from './CandidateGalleryCard';
import { ChangeToApproveCard } from './ChangeToApproveCard';
import { EvidenceCard } from './EvidenceCard';
import { FallbackCard } from './FallbackCard';
import { IdeaCard } from './IdeaCard';
import { QuestionCard } from './QuestionCard';
import { type CardPayload, fallbackText, validateCard } from './schemas';
import { WorkRowCard } from './WorkRowCard';
import './cards.css';

export type CardActionHandler = (intent: string, args?: Record<string, unknown>) => void;

export interface CardViewProps {
  card: Card;
  className?: string;
}

export function CardView({ card, className }: CardViewProps) {
  const validated = useMemo(() => validateCard(card), [card]);
  const action = useCardAction();
  const [staleKey, setStaleKey] = useState<string | null>(null);
  const cardKey = `${card.id}:${card.state}`;

  useEffect(() => {
    if (action.error !== null && isStaleCardError(action.error))
      setStaleKey(`${card.id}:${card.state}`);
  }, [action.error, card.id, card.state]);

  const onAction = useCallback<CardActionHandler>(
    (intent, args) => {
      setStaleKey(null);
      action.mutate({ cardId: card.id, intent, ...(args ? { args } : {}) });
    },
    [action, card.id],
  );

  const staleNotice = staleKey !== null && staleKey === cardKey;

  const interactive = card.state === 'open' && !action.isPending;

  let body: ReactNode;
  if (validated === null) {
    body = <FallbackCard text={fallbackText(card)} invalid />;
  } else {
    const shared = { onAction, interactive };
    switch (validated.kind) {
      case 'question':
        body = <QuestionCard payload={validated.payload} {...shared} />;
        break;
      case 'candidate_gallery':
        body = <CandidateGalleryCard payload={validated.payload} {...shared} />;
        break;
      case 'evidence':
        body = <EvidenceCard payload={validated.payload} {...shared} />;
        break;
      case 'change_to_approve':
        body = <ChangeToApproveCard payload={validated.payload} {...shared} />;
        break;
      case 'work_row':
        body = <WorkRowCard payload={validated.payload} {...shared} />;
        break;
      case 'idea':
        body = <IdeaCard payload={validated.payload} {...shared} />;
        break;
      case 'fallback':
        body = <FallbackCard text={validated.payload.text} />;
        break;
    }
  }

  const classes = ['director-card', className].filter(Boolean).join(' ');
  return (
    <div className={classes} data-testid={`card-${card.kind}`} data-card-state={card.state}>
      {body}
      {staleNotice ? (
        <p role="status" className="director-card__stale">
          This has changed since it was shown.
        </p>
      ) : null}
      {card.state === 'answered' ? <p className="director-card__closed muted">Answered.</p> : null}
      {card.state === 'dismissed' ? (
        <p className="director-card__closed muted">Dismissed.</p>
      ) : null}
    </div>
  );
}

export type { CardPayload };
