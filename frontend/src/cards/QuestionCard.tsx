/**
 * question card: prompt, choices, the assumption made so far, and "Answer by
 * voice" (design handoff "Director cards"). Intents: answer(choice_id),
 * answer_by_voice.
 */

export interface QuestionCardProps {
  payload: {
    prompt: string;
    choices: { id: string; label: string }[];
    assumption_so_far: string | null;
    project: string | null;
    blocking: boolean;
  };
  onAction: (intent: string, args?: Record<string, unknown>) => void;
  interactive: boolean;
}

export function QuestionCard({ payload, onAction, interactive }: QuestionCardProps) {
  return (
    <div className="director-card__body">
      <div className="director-card__head">
        <span className="director-card__eyebrow director-card__eyebrow--needs">
          {payload.project ?? 'Question'}
        </span>
        <span className="director-card__meta mono">
          {payload.blocking ? 'blocking' : 'not blocking'}
        </span>
      </div>
      <p className="director-card__text">{payload.prompt}</p>
      {payload.assumption_so_far ? (
        <p className="director-card__aside">{payload.assumption_so_far}</p>
      ) : null}
      <div className="director-card__actions">
        {payload.choices.map((choice, index) => (
          <button
            key={choice.id}
            type="button"
            className={`btn btn--sm btn--choice${index === 0 ? ' btn--choice-first' : ''}`}
            disabled={!interactive}
            onClick={() => onAction('answer', { choice_id: choice.id })}
          >
            {choice.label}
          </button>
        ))}
        <button
          type="button"
          className="btn btn--sm btn--quiet btn--underline"
          disabled={!interactive}
          onClick={() => onAction('answer_by_voice')}
        >
          Answer by voice
        </button>
      </div>
    </div>
  );
}
