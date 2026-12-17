/**
 * The working row shown once a revision is approved: one line per pipeline
 * step (ladder from types.ts), a progress bar while running, the YouTube
 * link when done, Resume only when the server says can_resume, and a plain
 * explanation when the upload needs attention. Unknown states fall back to
 * a single plain row instead of a ladder.
 */

import { Button, ProgressBar } from '../../ui';
import { operationHeadline, type PublishOperation, publishStepStatuses } from './types';

interface OperationRowProps {
  operation: PublishOperation;
  onResume: () => void;
  resumePending: boolean;
}

function StepDot({ status }: { status: 'done' | 'running' | 'pending' | 'failed' }) {
  if (status === 'done') {
    return (
      <span className="publish__step-dot publish__step-dot--done" aria-hidden="true">
        ✓
      </span>
    );
  }
  if (status === 'failed') {
    return (
      <span className="publish__step-dot publish__step-dot--failed" aria-hidden="true">
        !
      </span>
    );
  }
  if (status === 'running') {
    return (
      <span className="publish__step-dot publish__step-dot--running" aria-hidden="true">
        ●
      </span>
    );
  }
  return <span className="publish__step-dot publish__step-dot--pending" aria-hidden="true" />;
}

export function OperationRow({ operation, onResume, resumePending }: OperationRowProps) {
  const steps = publishStepStatuses(operation);
  const needsAttention = operation.state === 'needs_attention' || operation.state === 'failed';
  const done = operation.state === 'complete' || operation.youtube_url !== null;

  return (
    <div
      className="publish__operation"
      data-testid="publish-operation"
      data-state={operation.state}
    >
      <div className="publish__operation-head">
        <span className="publish__operation-state" data-testid="publish-operation-headline">
          {operationHeadline(operation)}
        </span>
        {operation.progress !== null && !done ? (
          <ProgressBar
            value={Math.round(operation.progress * 100)}
            label="Upload progress"
            className="publish__operation-progress"
          />
        ) : null}
      </div>

      {operation.warning !== null ? (
        <p
          className="publish__operation-warning"
          role="alert"
          data-testid="publish-operation-warning"
        >
          {operation.warning}
        </p>
      ) : null}

      {steps !== null ? (
        <ol className="publish__steps">
          {steps.map((step) => (
            <li className={`publish__step publish__step--${step.status}`} key={step.label}>
              <StepDot status={step.status} />
              <span>{step.label}</span>
            </li>
          ))}
        </ol>
      ) : null}

      {needsAttention ? (
        <p
          className="publish__operation-explain"
          role="alert"
          data-testid="publish-operation-attention"
        >
          {operation.state === 'needs_attention'
            ? 'The upload stopped and needs you. Check the reason below, fix it, then resume.'
            : 'The upload failed. The reason is below; resuming continues from the saved work.'}
          {operation.error !== null ? ` ${operation.error}` : ''}
        </p>
      ) : null}
      {!needsAttention && operation.error !== null ? (
        <p className="publish__operation-explain" data-testid="publish-operation-reason">
          {operation.error}
        </p>
      ) : null}

      <div className="publish__operation-actions">
        {operation.youtube_url !== null ? (
          <a
            className="publish__youtube-link"
            href={operation.youtube_url}
            target="_blank"
            rel="noreferrer"
            data-testid="publish-youtube-link"
          >
            Watch on YouTube
          </a>
        ) : null}
        {operation.can_resume ? (
          <Button variant="secondary" size="md" onClick={onResume} disabled={resumePending}>
            {resumePending ? 'Resuming…' : 'Resume'}
          </Button>
        ) : null}
      </div>
    </div>
  );
}
