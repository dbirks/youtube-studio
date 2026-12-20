/**
 * What a review session anchors on the moment it becomes live.
 *
 * Seen live 2026-12-19: the owner picked "Why a Lookup Beats a
 * Calculation", seeked to 0:40, then pressed the mic — and the client
 * sent only playhead events. The change-only context effects in
 * useReview had already fired while nothing was recording (the capture
 * bridge drops events when no session is live), so the server never
 * learned which video the remarks belonged to.
 *
 * The fix: when a session becomes live — and again after a reconnect —
 * the current candidate, revision, scene and panel are recorded once,
 * immediately. The events carry the same payloads the change effects
 * use, so the director reads one consistent shape.
 */

import { useCallback, useEffect, useRef } from 'react';
import { type ReviewContextType, recordContext } from './captureBridge';
import type { PanelSection } from './useReview';

export interface SessionAnchorInput {
  candidateId: string | null;
  revisionId: string | null;
  /** The scene under the playhead when the session started, if any. */
  sceneId: string | null;
  panelSection: PanelSection;
}

export interface SessionAnchorEvent {
  type: ReviewContextType;
  payload: Record<string, unknown>;
}

/**
 * The events for one anchor pass, in the order the director reads them.
 * Missing pieces are skipped the same way the change effects skip them;
 * the panel always rides (it names where the owner's attention is).
 */
export function buildSessionAnchorEvents(input: SessionAnchorInput): SessionAnchorEvent[] {
  const events: SessionAnchorEvent[] = [];
  if (input.candidateId !== null && input.revisionId !== null) {
    events.push({
      type: 'candidate',
      payload: { candidate_id: input.candidateId, revision_id: input.revisionId },
    });
    events.push({
      type: 'revision',
      payload: { revision_id: input.revisionId, candidate_id: input.candidateId },
    });
  }
  if (input.sceneId !== null && input.revisionId !== null) {
    events.push({
      type: 'scene',
      payload: { scene_id: input.sceneId, revision_id: input.revisionId },
    });
  }
  events.push({
    type: 'panel',
    payload: {
      section: input.panelSection,
      ...(input.revisionId !== null ? { revision_id: input.revisionId } : {}),
    },
  });
  return events;
}

/**
 * Anchor a session's context the moment it becomes live.
 *
 * - false → true (the mic press): record once, immediately, even when the
 *   video was picked before the session and nothing has changed since.
 * - Mount while already live (the screen remounts; the shared controller
 *   keeps recording across navigation): the same anchor runs again.
 * - A reconnect mid-session ('online' after 'offline'): anchor again, so
 *   the director gets a fresh "what I am watching" when the stream returns.
 *
 * Changes during the session stay with the useReview effects; this hook
 * only covers the session boundaries.
 */
export function useSessionAnchor(recording: boolean, input: SessionAnchorInput): void {
  const inputRef = useRef(input);
  inputRef.current = input;
  const anchored = useRef(false);

  const anchor = useCallback(() => {
    for (const event of buildSessionAnchorEvents(inputRef.current)) {
      recordContext(event.type, event.payload);
    }
  }, []);

  useEffect(() => {
    if (!recording) {
      anchored.current = false;
      return;
    }
    if (anchored.current) return;
    anchored.current = true;
    anchor();
  }, [recording, anchor]);

  useEffect(() => {
    if (!recording) return;
    const onOnline = (): void => {
      anchor();
    };
    window.addEventListener('online', onOnline);
    return () => window.removeEventListener('online', onOnline);
  }, [recording, anchor]);
}
