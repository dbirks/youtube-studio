/**
 * Home right column (handoff 01 Home, canvas R2-home.dc.html aside): New note
 * mic, the director conversation, and Working now. Rendered through a portal
 * into the shell's panel slot.
 */

import type { ReactElement } from 'react';
import { useNavigate } from 'react-router';
import { useTaskRetry, useTaskStop } from '../../api/queries';
import type { Card, HomeBanner, Message, Task } from '../../api/types';
import { CardView, fallbackText } from '../../cards';
import { MicButton, ProgressBar, SectionLabel, Banner as WarnBanner } from '../../ui';
import { formatClock, formatSpoken } from './format';

export interface HomeAsideProps {
  messages: Message[];
  tasks: Task[];
  banners: HomeBanner[];
  /**
   * Card ids already rendered in the Home main column. Inside the
   * conversation they appear once as a one-line reference (visual review 12).
   */
  columnCardIds: ReadonlySet<string>;
}

const CARD_REFERENCE_LABELS: Record<Card['kind'], string> = {
  question: 'Question',
  candidate_gallery: 'Candidates',
  evidence: 'Evidence',
  change_to_approve: 'Change to approve',
  work_row: 'Work row',
  idea: 'Idea',
  fallback: 'Note',
};

/** One-line reference for a card shown elsewhere on Home. */
function CardReference({ card }: { card: Card }): ReactElement {
  const label = CARD_REFERENCE_LABELS[card.kind] ?? 'Card';
  return (
    <span className="conv__card-ref" data-testid="conv-card-ref">
      {label} · {fallbackText(card)}
    </span>
  );
}

function TranscriptionNote({ message }: { message: Message }): ReactElement | null {
  if (message.transcription === null || message.transcription.state === 'done') return null;
  if (message.transcription.state === 'failed') {
    return <span className="conv__transcribe-failed">Transcription failed; the note is kept.</span>;
  }
  return (
    <span className="conv__transcribing">
      <span className="running-dot" aria-hidden="true" />
      {message.transcription.state === 'pending'
        ? 'Queued for transcription'
        : `Still transcribing (${Math.round((message.transcription.progress ?? 0) * 100)}%)`}
    </span>
  );
}

function MessageBubble({ message }: { message: Message }) {
  if (message.role === 'owner') {
    return (
      <div className="conv__bubble" data-testid="conv-owner">
        <span className="conv__bubble-meta">
          You · {formatClock(message.created_at)}
          {message.spoken_ms !== null ? ` · ${formatSpoken(message.spoken_ms)} spoken` : ''}
        </span>
        <span className="conv__bubble-text">{message.text}</span>
        <TranscriptionNote message={message} />
      </div>
    );
  }
  return (
    <div className="conv__director" data-testid="conv-director">
      <span className="conv__bubble-meta">Director</span>
      <span className="conv__director-text text-2">{message.text}</span>
      <TranscriptionNote message={message} />
    </div>
  );
}

function TaskRow({ task }: { task: Task }) {
  const stop = useTaskStop();
  const retry = useTaskRetry();
  const running = task.state === 'running' || task.state === 'queued';
  return (
    <div className="working__row" data-testid="working-row">
      <div className="working__row-head">
        <span className="working__title">{task.title}</span>
        {running ? (
          <button
            type="button"
            className="working__action"
            disabled={stop.isPending}
            onClick={() => stop.mutate(task.id)}
          >
            Stop
          </button>
        ) : null}
        {task.state === 'failed' ? (
          <button
            type="button"
            className="working__action"
            disabled={retry.isPending}
            onClick={() => retry.mutate(task.id)}
          >
            Retry
          </button>
        ) : null}
      </div>
      {task.state === 'failed' && task.error !== null ? (
        <span className="working__detail working__detail--failed">{task.error}</span>
      ) : (
        <span className="working__detail">
          {task.detail}
          {task.state === 'queued' ? ' · queued' : ''}
        </span>
      )}
      {task.progress !== null && running ? (
        <ProgressBar value={Math.round(task.progress * 100)} label={`${task.title} progress`} />
      ) : null}
    </div>
  );
}

export function HomeAside({ messages, tasks, banners, columnCardIds }: HomeAsideProps) {
  const navigate = useNavigate();
  const endpointBanner = banners.find((banner) => banner.code === 'model_endpoint_down');

  return (
    <div className="home-aside" data-testid="home-aside">
      <div className="home-aside__mic-row">
        <MicButton size={56} aria-label="New voice note" onClick={() => navigate('/capture')} />
        <div className="home-aside__mic-copy">
          <span className="home-aside__mic-title">New note</span>
          <span className="muted">Talk as long as you like. N to start.</span>
        </div>
      </div>

      <div className="home-aside__label-row">
        <SectionLabel>DIRECTOR</SectionLabel>
        <button
          type="button"
          className="home-aside__link"
          onClick={() => navigate('/conversation')}
        >
          Whole conversation
        </button>
      </div>
      <div className="conv">
        {messages.length === 0 ? (
          <p className="muted conv__empty">No messages yet. Talk to the director with the mic.</p>
        ) : null}
        {messages.map((message) => (
          <div key={message.id} className="conv__item">
            <MessageBubble message={message} />
            {message.cards.map((card) =>
              columnCardIds.has(card.id) ? (
                <CardReference key={card.id} card={card} />
              ) : (
                <CardView key={card.id} card={card} />
              ),
            )}
          </div>
        ))}
      </div>

      <div className="home-aside__label-row">
        <SectionLabel>WORKING NOW · {tasks.length}</SectionLabel>
        <button
          type="button"
          className="home-aside__link"
          onClick={() => navigate('/settings/limits')}
        >
          Limits
        </button>
      </div>
      {endpointBanner ? (
        <WarnBanner title="Model endpoint down">{endpointBanner.text}</WarnBanner>
      ) : null}
      <div className="working">
        {tasks.length === 0 ? <p className="muted working__empty">Nothing running.</p> : null}
        {tasks.map((task) => (
          <TaskRow key={task.id} task={task} />
        ))}
      </div>
    </div>
  );
}
