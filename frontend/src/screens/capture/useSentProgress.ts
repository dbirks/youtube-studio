/**
 * Live follow-up of one sent recording (owner observation 1).
 *
 * After "Stop and send" the page used to freeze on one sentence forever
 * while the real pipeline moved on in seconds. This hook reads the same
 * rows the director writes — the owner Message for the capture, its
 * transcript (GET /api/messages/{id}/transcripts) and the director's
 * answer — and refreshes them from the server-sent events plus a slow poll,
 * so the sent view can show each step as it really happens.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { apiGet } from '../../api/client';
import { onStudioEvents } from '../../api/events';
import type { Message } from '../../api/types';

export interface TranscriptVariants {
  raw: string | null;
  cleaned: string | null;
  interpretation: string | null;
  corrections: string | null;
}

export interface SentProgress {
  /** The owner message for this capture, once the server created it. */
  owner: Message | null;
  /** Finished transcript text (cleaned preferred, then raw, then reading). */
  transcript: string | null;
  /** The director's answer after this note, once it exists. */
  director: Message | null;
  /** True while a refresh is in flight or failing quietly. */
  loading: boolean;
}

const REFRESH_EVENTS = new Set(['message.created', 'message.updated', 'capture.updated']);
const POLL_MS = 2_500;

function transcriptText(variants: TranscriptVariants | null): string | null {
  if (variants === null) return null;
  for (const variant of ['cleaned', 'raw', 'interpretation'] as const) {
    const text = variants[variant];
    if (text !== null && text.trim() !== '') return text;
  }
  return null;
}

export function useSentProgress(captureId: string | null): SentProgress {
  const [state, setState] = useState<SentProgress>({
    owner: null,
    transcript: null,
    director: null,
    loading: false,
  });
  const lastOwnerKey = useRef<string>('');

  useEffect(() => {
    if (captureId === null) return undefined;
    let active = true;

    const refresh = async (): Promise<void> => {
      try {
        const listing = await apiGet<{ messages: Message[]; has_more: boolean }>('/messages', {
          query: { limit: 200 },
        });
        if (!active) return;
        const owner = listing.messages.find((message) => message.capture_id === captureId) ?? null;
        let transcript: string | null = null;
        let director: Message | null = null;
        if (owner !== null) {
          if (owner.transcription?.state === 'done') {
            try {
              const variants = await apiGet<TranscriptVariants>(
                `/messages/${owner.id}/transcripts`,
              );
              if (active) transcript = transcriptText(variants);
            } catch {
              // The transcripts row may not exist yet; the note is kept.
            }
          }
          director =
            listing.messages
              .filter(
                (message) =>
                  message.role === 'director' &&
                  message.created_at >= owner.created_at &&
                  message.id !== owner.id,
              )
              .sort((a, b) => a.created_at.localeCompare(b.created_at))
              .at(-1) ?? null;
        }
        if (!active) return;
        const key = `${owner?.id ?? ''}|${owner?.transcription?.state ?? ''}|${
          owner?.transcription?.progress ?? ''
        }|${transcript ?? ''}|${director?.id ?? ''}`;
        if (key !== lastOwnerKey.current) {
          lastOwnerKey.current = key;
          setState({ owner, transcript, director, loading: false });
        } else {
          setState((previous) =>
            previous.owner === null && owner === null && !previous.loading
              ? previous
              : { owner, transcript, director, loading: false },
          );
        }
      } catch {
        if (active) setState((previous) => ({ ...previous, loading: false }));
      }
    };

    void refresh();
    const timer = setInterval(() => void refresh(), POLL_MS);
    const unsubscribe = onStudioEvents((event) => {
      if (REFRESH_EVENTS.has(event.name)) void refresh();
    });
    return () => {
      active = false;
      clearInterval(timer);
      unsubscribe();
    };
  }, [captureId]);

  return state;
}

/** The phase the sent view is waiting on, for the "still waiting" note. */
export function waitingPhase(progress: SentProgress): 'saved' | 'transcript' | 'director' {
  if (progress.owner === null) return 'saved';
  if (progress.owner.transcription?.state !== 'done') return 'transcript';
  if (progress.director === null) return 'director';
  return 'director';
}

export const WAITING_PHASE_LABELS: Record<ReturnType<typeof waitingPhase>, string> = {
  saved: 'the server to pick the recording up',
  transcript: 'the transcript to finish',
  director: 'the director to answer',
};

/** After this long without a step changing, say what is waiting (owner obs 1). */
export const STALLED_AFTER_MS = 120_000;

export function useSentFollowUp(captureId: string | null) {
  const progress = useSentProgress(captureId);
  const [now, setNow] = useState(() => Date.now());
  const phase = useMemo(() => waitingPhase(progress), [progress]);
  const phaseChangedAt = useRef(Date.now());
  const lastPhase = useRef(phase);
  if (lastPhase.current !== phase) {
    lastPhase.current = phase;
    phaseChangedAt.current = Date.now();
  }
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 5_000);
    return () => clearInterval(timer);
  }, []);
  const complete = progress.director !== null;
  const stalled = !complete && now - phaseChangedAt.current > STALLED_AFTER_MS ? phase : null;
  return { progress, phase, stalled, now };
}
