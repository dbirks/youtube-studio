/**
 * Home right column (handoff 01 Home, canvas R2-home.dc.html aside): New note
 * mic, the director conversation, and Working now. Rendered through a portal
 * into the shell's panel slot.
 *
 * Usage review 2: "Working now" lists the backend's single activity
 * list (tasks, transcription, and the project phase between tasks) in plain
 * words with the time since each piece began; the count in this header, the
 * top bar and the sidebar are that same list's length. Usage review 4:
 * on an empty Home the middle mic stays alone — the aside mic hides there.
 */

import { type ReactElement, useLayoutEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import { useCaptureRetry, useTaskRetry, useTaskStop } from '../../api/queries';
import type { ActivityItem, Card, HomeBanner, Message, Task } from '../../api/types';
import { CardView, fallbackText } from '../../cards';
import {
  Button,
  MicButton,
  ProgressBar,
  RevisionFailure,
  SectionLabel,
  Banner as WarnBanner,
} from '../../ui';
import { activityFor } from './activity';
import { plainTechnicalFailure } from './failureText';
import { formatClock, formatElapsed, formatSpoken } from './format';
import { useNowTick } from './screenHooks';
import { useMicStatus } from './useMicStatus';

export interface HomeAsideProps {
  messages: Message[];
  tasks: Task[];
  banners: HomeBanner[];
  /**
   * Card ids already rendered in the Home main column. Inside the
   * conversation they appear once as a one-line reference (visual review 12).
   */
  columnCardIds: ReadonlySet<string>;
  /** The backend's single activity list when present (GET /api/home). */
  activity?: ActivityItem[];
  /** First run: the aside mic hides so the middle mic stays alone. */
  hideMic?: boolean;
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
  const retry = useCaptureRetry();
  if (message.transcription === null || message.transcription.state === 'done') return null;
  if (message.transcription.state === 'failed') {
    const detail = message.transcription.failure?.trim() ?? '';
    const captureId = message.capture_id;
    return (
      <span className="conv__transcribe-failed" data-testid="conv-transcribe-failed">
        {detail === ''
          ? 'This voice note could not be processed; the note is kept.'
          : `This voice note could not be processed: ${detail}`}
        {captureId !== null ? (
          <Button
            size="sm"
            variant="secondary"
            style={{ marginLeft: 8 }}
            data-testid="conv-retry-transcription"
            onClick={() => retry.mutate(captureId)}
          >
            Try again
          </Button>
        ) : null}
      </span>
    );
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

/**
 * A director message clamped to three lines with a "more" toggle (ui-screens-
 * fit item 6): long messages used to push WORKING NOW past the 900px fold.
 * The toggle appears only when the clamped text really overflows.
 */
function DirectorText({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false);
  const [overflowing, setOverflowing] = useState(false);
  const ref = useRef<HTMLSpanElement>(null);
  // biome-ignore lint/correctness/useExhaustiveDependencies: re-measure the clamp whenever the message text changes (a refetch can replace it)
  useLayoutEffect(() => {
    const element = ref.current;
    if (element === null) return;
    if (expanded) {
      setOverflowing(false);
      return;
    }
    setOverflowing(element.scrollHeight > element.clientHeight + 2);
  }, [text, expanded]);
  return (
    <>
      <span
        ref={ref}
        className={`conv__director-text text-2${expanded ? '' : ' conv__director-text--clamped'}`}
      >
        {text}
      </span>
      {expanded || overflowing ? (
        <button
          type="button"
          className="conv__more"
          data-testid="conv-more"
          aria-expanded={expanded}
          onClick={() => setExpanded((previous) => !previous)}
        >
          {expanded ? 'less' : 'more'}
        </button>
      ) : null}
    </>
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
      <span className="conv__bubble-meta">Director · {formatClock(message.created_at)}</span>
      <DirectorText text={message.text} />
      <TranscriptionNote message={message} />
    </div>
  );
}

/** One plain-words activity row with the time since it began. */
function ActivityRow({ item, now }: { item: ActivityItem; now: number }) {
  const stop = useTaskStop();
  const retry = useTaskRetry();
  const running = item.state === 'running' || item.state === 'queued';
  const elapsed = formatElapsed(item.started_at, now);
  return (
    <div className="working__row" data-testid="working-row" data-kind={item.kind}>
      <div className="working__row-head">
        <span className="working__title">{item.label}</span>
        {item.task_id !== null && running ? (
          <button
            type="button"
            className="working__action"
            disabled={stop.isPending}
            onClick={() => stop.mutate(item.task_id as string)}
          >
            Stop
          </button>
        ) : null}
        {item.task_id !== null && item.state === 'failed' ? (
          <button
            type="button"
            className="working__action"
            disabled={retry.isPending}
            onClick={() => retry.mutate(item.task_id as string)}
          >
            Retry
          </button>
        ) : null}
      </div>
      <span className="working__detail">
        {item.detail === '' ? item.state : item.detail}
        {item.project_title === null ? '' : ` · ${item.project_title}`}
        {elapsed === null ? '' : ` · ${elapsed} in`}
        {item.state === 'queued' && item.kind === 'task' ? ' · queued' : ''}
      </span>
      {item.progress !== null && running ? (
        <ProgressBar value={Math.round(item.progress * 100)} label={`${item.label} progress`} />
      ) : null}
    </div>
  );
}

/** The plain summary of a failed research question stays this short: the
 * raw failure runs to paragraphs and belongs behind "Show details"
 * (home-truth: Home says only true, short things). */
const FAILED_TASK_MAX_CHARS = 90;

/**
 * A failed research question: one plain muted line (the first sentence of
 * the server error, capped), the full text behind "Show details" — the same
 * pattern as RevisionFailure — and the Retry that re-queues the task. A raw
 * technical dump (a 429 body, an exception line) gets the backend's own
 * plain sentence first, with the dump behind "Show details" (ui-walk item 2).
 */
function FailedTaskRow({ task }: { task: Task }) {
  const retry = useTaskRetry();
  const raw = (task.error ?? '').trim();
  const technical = plainTechnicalFailure(raw);
  return (
    <div className="working__row" data-testid="working-row">
      <div className="working__row-head">
        <span className="working__title">{task.title}</span>
        <button
          type="button"
          className="working__action"
          disabled={retry.isPending}
          onClick={() => retry.mutate(task.id)}
        >
          Retry
        </button>
      </div>
      {raw === '' ? (
        <span className="working__detail">The task failed.</span>
      ) : technical !== null ? (
        <span className="working__detail" data-testid="working-failure-technical">
          <span className="revision-failure__summary">{technical}</span>
          <details className="revision-failure__details">
            <summary>Show details</summary>
            <span className="revision-failure__full">{raw}</span>
          </details>
        </span>
      ) : (
        <RevisionFailure
          error={task.error}
          maxSummaryChars={FAILED_TASK_MAX_CHARS}
          className="working__detail"
        />
      )}
    </div>
  );
}

export function HomeAside({
  messages,
  tasks,
  banners,
  columnCardIds,
  activity,
  hideMic = false,
}: HomeAsideProps) {
  const navigate = useNavigate();
  const now = useNowTick();
  const micStatus = useMicStatus();
  const endpointBanner = banners.find((banner) => banner.code === 'model_endpoint_down');
  const items = activityFor(activity, tasks);
  const failed = tasks.filter((task) => task.state === 'failed');
  /* The header count must match the rows listed below it (ui-walk item 11:
     "WORKING NOW · 0" once sat above four failed rows). Running work keeps
     the WORKING NOW count; failed rows are "need you" work, never counted
     as running, and always say how many there are. */
  const workingLabel =
    items.length === 0
      ? failed.length === 0
        ? 'WORKING NOW · 0'
        : `NOTHING RUNNING · ${String(failed.length)} NEED YOU`
      : failed.length === 0
        ? `WORKING NOW · ${String(items.length)}`
        : `WORKING NOW · ${String(items.length)} · ${String(failed.length)} NEED YOU`;

  return (
    <div className="home-aside" data-testid="home-aside">
      {hideMic ? null : (
        <div className="home-aside__mic-row">
          <MicButton size={56} aria-label="New voice note" onClick={() => navigate('/capture')} />
          <div className="home-aside__mic-copy">
            <span className="home-aside__mic-title">New note</span>
            <span className="muted">Talk as long as you like. N to start.</span>
            {micStatus === 'ok' ? (
              <span className="home-aside__mic-ok" data-testid="home-mic-ok">
                mic OK
              </span>
            ) : null}
          </div>
        </div>
      )}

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
        <SectionLabel>{workingLabel}</SectionLabel>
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
      <div className="working" data-testid="working-list">
        {items.length === 0 && failed.length === 0 ? (
          <p className="muted working__empty">Nothing running.</p>
        ) : null}
        {items.map((item) => (
          <ActivityRow key={item.id} item={item} now={now} />
        ))}
        {failed.map((task) => (
          <FailedTaskRow key={task.id} task={task} />
        ))}
      </div>
    </div>
  );
}
