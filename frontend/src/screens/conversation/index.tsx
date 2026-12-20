/**
 * Whole conversation (handoff 01 "Whole conversation" opens it; route
 * /conversation). Every message and card, oldest at the top and newest at
 * the bottom, older messages loaded when the owner scrolls up
 * (GET /api/messages?before=&limit= with has_more). Voice notes play from
 * the server (GET /api/captures/{id}/audio); each owner message shows its
 * transcription state inline. Owner and director messages both show their
 * time.
 *
 * Order: the backend returns each page oldest-to-newest, the first page
 * holding the newest messages. The display list reverses the page order and
 * keeps each page's order, so the list runs oldest-to-newest whatever the
 * pagination state. (Usage review: the director's answer used to show above
 * the owner's note because the pages were reversed a second time.)
 *
 * Raw and cleaned transcripts are separate records (app contract "Flow");
 * the messages endpoint exposes the message text and the transcription
 * state only, so the transcript block says what is available in plain
 * words instead of inventing text.
 */

import { useInfiniteQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import { ApiError, apiGet } from '../../api/client';
import { useCaptureRetry } from '../../api/queries';
import type { Message, MessagesResponse } from '../../api/types';
import { CardView } from '../../cards';
import { useIsPhone } from '../../shell/Header';
import { Button } from '../../ui';
import { formatClock, formatSpoken } from '../home/format';
import './conversation.css';

const PAGE_SIZE = 30;

/** The fetched pages into one oldest-to-newest list: the first page holds
 * the newest messages, so the page order reverses; each page's messages
 * already run oldest-to-newest (the backend contract). */
export function mergeMessagePages(pages: MessagesResponse[]): Message[] {
  return [...pages].reverse().flatMap((page) => page.messages);
}

function useConversation() {
  return useInfiniteQuery({
    queryKey: ['messages', 'all'],
    queryFn: ({ pageParam }: { pageParam: string | undefined }) =>
      apiGet<MessagesResponse>('/messages', {
        query: { limit: PAGE_SIZE, ...(pageParam !== undefined ? { before: pageParam } : {}) },
      }),
    // Each page arrives oldest-to-newest and holds the newest messages; the
    // cursor is the oldest message of the last page so the next page holds
    // the messages before it.
    getNextPageParam: (lastPage: MessagesResponse) => {
      if (!lastPage.has_more) return undefined;
      return lastPage.messages[0]?.id;
    },
    initialPageParam: undefined as string | undefined,
  });
}

function TranscriptionNote({ message }: { message: Message }) {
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

/** Play the recording of a voice note (capture audio, joined on the server). */
function VoiceNote({ captureId }: { captureId: string }) {
  const [state, setState] = useState<'idle' | 'loading' | 'ready' | 'failed'>('idle');
  const [url, setUrl] = useState<string | null>(null);
  const objectUrl = useRef<string | null>(null);

  const play = useCallback(async (): Promise<void> => {
    if (state === 'ready' && url !== null) return;
    setState('loading');
    try {
      const response = await fetch(`/api/captures/${captureId}/audio`);
      if (!response.ok) {
        setState('failed');
        return;
      }
      const blob = await response.blob();
      objectUrl.current = URL.createObjectURL(blob);
      setUrl(objectUrl.current);
      setState('ready');
    } catch {
      setState('failed');
    }
  }, [captureId, state, url]);

  useEffect(
    () => () => {
      if (objectUrl.current !== null) URL.revokeObjectURL(objectUrl.current);
    },
    [],
  );

  if (state === 'failed') {
    return (
      <span className="conv__voice-note conv__voice-note--missing" data-testid="voice-note-missing">
        The recording is not available on the server.
      </span>
    );
  }
  if (state === 'ready' && url !== null) {
    // biome-ignore lint/a11y/useMediaCaption: a voice note has no caption track; it is speech audio.
    return <audio controls src={url} data-testid="voice-note-audio" preload="metadata" />;
  }
  return (
    <button
      type="button"
      className="btn btn--sm btn--secondary conv__voice-note"
      data-testid="voice-note-play"
      disabled={state === 'loading'}
      onClick={() => void play()}
    >
      {state === 'loading' ? 'Loading…' : 'Play the recording'}
    </button>
  );
}

/** What the server exposes about the transcript of one voice note. */
function TranscriptBlock({ message }: { message: Message }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="conv__transcript">
      <button
        type="button"
        className="conv__transcript-toggle"
        data-testid="transcript-toggle"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        {open ? 'Hide transcript' : 'Transcript'}
      </button>
      {open ? (
        <div className="conv__transcript-body" data-testid="transcript-body">
          <p>
            <span className="section-label">MESSAGE TEXT</span>
            {message.text === '' ? (
              <span className="muted">
                The server has no text for this message yet; the recording is kept.
              </span>
            ) : (
              <span>{message.text}</span>
            )}
          </p>
          <p className="muted">
            Raw and cleaned transcripts are separate records. The conversation shows the message
            text; the raw and cleaned versions appear here when the server exposes them.
          </p>
        </div>
      ) : null}
    </div>
  );
}

function MessageRow({ message }: { message: Message }) {
  if (message.role === 'owner') {
    return (
      <div className="conv__item" data-testid="conversation-message">
        <div className="conv__bubble">
          <span className="conv__bubble-meta">
            You · {formatClock(message.created_at)}
            {message.spoken_ms !== null ? ` · ${formatSpoken(message.spoken_ms)} spoken` : ''}
          </span>
          {message.text !== '' ? (
            <span className="conv__bubble-text" data-testid="message-text">
              {message.text}
            </span>
          ) : null}
          {message.capture_id !== null ? <VoiceNote captureId={message.capture_id} /> : null}
          <TranscriptionNote message={message} />
          <TranscriptBlock message={message} />
        </div>
        {message.cards.map((card) => (
          <CardView key={card.id} card={card} />
        ))}
      </div>
    );
  }
  return (
    <div className="conv__item" data-testid="conversation-message">
      <div className="conv__director">
        <span className="conv__bubble-meta">Director · {formatClock(message.created_at)}</span>
        <span className="conv__director-text text-2">{message.text}</span>
        <TranscriptionNote message={message} />
      </div>
      {message.cards.map((card) => (
        <CardView key={card.id} card={card} />
      ))}
    </div>
  );
}

export default function ConversationScreen() {
  const isPhone = useIsPhone();
  const conversation = useConversation();
  const scrollRef = useRef<HTMLDivElement>(null);
  const scrolledToBottom = useRef(false);
  const pendingOlder = useRef<number | null>(null);

  /* The page uses its full width: the shell's empty right panel is hidden. */
  useEffect(() => {
    document.body.dataset.screen = 'conversation';
    return () => {
      delete document.body.dataset.screen;
    };
  }, []);

  /* Flatten the pages into one oldest-to-newest list. */
  const messages = mergeMessagePages(conversation.data?.pages ?? []);
  const hasMore = (conversation.data?.pages ?? []).some((page) => page.has_more);

  /* Newest at the bottom once loaded. */
  useLayoutEffect(() => {
    const element = scrollRef.current;
    if (element === null || scrolledToBottom.current || messages.length === 0) return;
    scrolledToBottom.current = true;
    element.scrollTop = element.scrollHeight;
  }, [messages.length]);

  /* Keep the view stable while older messages are prepended. The refs are
     the inputs; messages.length is the render that changed the height. */
  // biome-ignore lint/correctness/useExhaustiveDependencies: refs are inputs, length is the trigger
  useLayoutEffect(() => {
    const element = scrollRef.current;
    if (element === null || pendingOlder.current === null) return;
    element.scrollTop += element.scrollHeight - pendingOlder.current;
    pendingOlder.current = null;
  }, [messages.length]);

  const loadOlder = useCallback((): void => {
    if (!hasMore || conversation.isFetchingNextPage || messages.length === 0) return;
    const element = scrollRef.current;
    if (element !== null) pendingOlder.current = element.scrollHeight;
    void conversation.fetchNextPage();
  }, [hasMore, conversation, messages.length]);

  const handleScroll = useCallback((): void => {
    const element = scrollRef.current;
    if (element === null) return;
    if (element.scrollTop < 80) loadOlder();
  }, [loadOlder]);

  return (
    <div className="conversation" data-testid="conversation">
      <div className="conversation__head">
        {!isPhone ? (
          <Link to="/" className="conversation__back">
            ← Home
          </Link>
        ) : null}
        {!isPhone ? <h1>Conversation</h1> : null}
        <p className="muted">
          Everything you and the director have exchanged. Older messages load as you scroll up.
        </p>
      </div>

      {conversation.isError ? (
        <div className="banner banner--warn" role="alert" data-testid="conversation-error">
          <div className="banner__title">
            {conversation.error instanceof ApiError &&
            conversation.error.code !== 'network_error' &&
            conversation.error.status > 0 &&
            conversation.error.status < 500
              ? "Conversation can't be loaded right now"
              : "Can't reach the studio server"}
          </div>
          <div className="banner__body">
            Your messages are safe; this page loads again when the server is back.
          </div>
          <div className="banner__actions">
            <Button variant="secondary" onClick={() => void conversation.refetch()}>
              Try again
            </Button>
            {!isPhone ? (
              <Link className="btn btn--md btn--quiet" to="/">
                Back to Home
              </Link>
            ) : null}
          </div>
        </div>
      ) : null}

      {conversation.isPending ? (
        <p className="muted" data-testid="conversation-loading">
          Loading…
        </p>
      ) : null}

      {!conversation.isPending && messages.length === 0 && !conversation.isError ? (
        <p className="muted" data-testid="conversation-empty">
          No messages yet. Talk to the director with the mic.
        </p>
      ) : null}

      <div className="conversation__scroll" ref={scrollRef} onScroll={handleScroll}>
        {hasMore ? (
          <button
            type="button"
            className="btn btn--sm btn--secondary conversation__older"
            data-testid="conversation-older"
            disabled={conversation.isFetchingNextPage}
            onClick={loadOlder}
          >
            {conversation.isFetchingNextPage ? 'Loading older messages…' : 'Load older messages'}
          </button>
        ) : messages.length > 0 ? (
          <p className="muted conversation__beginning" data-testid="conversation-beginning">
            The beginning of the conversation.
          </p>
        ) : null}
        {messages.map((message) => (
          <MessageRow key={message.id} message={message} />
        ))}
      </div>
    </div>
  );
}
