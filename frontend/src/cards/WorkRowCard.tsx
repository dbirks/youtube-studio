/**
 * work_row card: a task's goal, project, state, progress and detail, with
 * Stop/Retry and expandable steps. Intents: stop, retry, expand.
 */

import { useState } from 'react';
import { ProgressBar } from '../ui';

export interface WorkRowCardProps {
  payload: {
    goal: string;
    project: string | null;
    state: 'queued' | 'running' | 'stopped' | 'failed' | 'done';
    progress: number | null;
    detail: string;
    error: string | null;
    steps: string[];
  };
  onAction: (intent: string, args?: Record<string, unknown>) => void;
  interactive: boolean;
}

function dotClass(state: WorkRowCardProps['payload']['state']): string {
  switch (state) {
    case 'running':
      return 'work-row__dot--running';
    case 'failed':
    case 'stopped':
      return 'work-row__dot--failed';
    case 'done':
      return 'work-row__dot--done';
    default:
      return 'work-row__dot--queued';
  }
}

export function WorkRowCard({ payload, onAction, interactive }: WorkRowCardProps) {
  const [expanded, setExpanded] = useState(false);
  const running = payload.state === 'running' || payload.state === 'queued';
  const subLine = [payload.project, payload.detail]
    .filter((part) => part !== '' && part !== null)
    .join(' · ');
  return (
    <div className="director-card__body work-row">
      <div className="work-row__head">
        <span className={`work-row__dot ${dotClass(payload.state)}`} aria-hidden="true" />
        <div className="work-row__main">
          <span className="work-row__goal">{payload.goal}</span>
          {payload.state === 'failed' && payload.error !== null ? (
            <span className="work-row__detail work-row__detail--failed">
              {payload.error}
              {subLine === '' ? '' : ` · ${subLine}`}
            </span>
          ) : subLine === '' ? null : (
            <span className="work-row__detail">{subLine}</span>
          )}
          {payload.progress !== null && running ? (
            <ProgressBar
              value={Math.round(payload.progress * 100)}
              label={`${payload.goal} progress`}
            />
          ) : null}
        </div>
        {running ? (
          <button
            type="button"
            className="btn btn--sm btn--quiet btn--underline"
            disabled={!interactive}
            onClick={() => onAction('stop')}
          >
            Stop
          </button>
        ) : null}
        {payload.state === 'failed' ? (
          <button
            type="button"
            className="btn btn--sm btn--quiet btn--underline"
            disabled={!interactive}
            onClick={() => onAction('retry')}
          >
            Retry
          </button>
        ) : null}
        {payload.steps.length > 0 ? (
          <button
            type="button"
            className="work-row__expand mono"
            aria-expanded={expanded}
            aria-label={expanded ? 'Collapse steps' : 'Expand steps'}
            onClick={() => {
              setExpanded((value) => !value);
              onAction('expand', { expanded: !expanded });
            }}
          >
            {expanded ? '▾' : '▸'}
          </button>
        ) : null}
      </div>
      {expanded ? (
        <ol className="work-row__steps">
          {payload.steps.map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
      ) : null}
    </div>
  );
}
