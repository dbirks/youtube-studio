/**
 * Review keyboard map (handoff "Keyboard (desktop)"): ← → switch candidates,
 * Space play/pause, J/L seek ±5 s, M start/stop talking about what's on
 * screen, Esc closes the sheet. Typed into inputs is ignored; elements under
 * [data-no-shortcuts] (the scrubber) handle their own arrows.
 */

import { useEffect, useRef } from 'react';
import { isTypingTarget } from '../../shell/shortcuts';

export interface ReviewShortcutHandlers {
  onNeighbor: (delta: number) => void;
  onTogglePlay: () => void;
  onSeek: (deltaMs: number) => void;
  onToggleTalk: () => void;
  onEscape: () => void;
}

const SEEK_STEP_MS = 5000;

export function useReviewShortcuts(handlers: ReviewShortcutHandlers): void {
  const ref = useRef(handlers);
  ref.current = handlers;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (isTypingTarget(event.target)) return;
      if (event.target instanceof Element && event.target.closest('[data-no-shortcuts]')) return;

      switch (event.key) {
        case 'ArrowLeft':
          event.preventDefault();
          ref.current.onNeighbor(-1);
          return;
        case 'ArrowRight':
          event.preventDefault();
          ref.current.onNeighbor(1);
          return;
        case ' ':
          event.preventDefault();
          ref.current.onTogglePlay();
          return;
        case 'j':
        case 'J':
          event.preventDefault();
          ref.current.onSeek(-SEEK_STEP_MS);
          return;
        case 'l':
        case 'L':
          event.preventDefault();
          ref.current.onSeek(SEEK_STEP_MS);
          return;
        case 'm':
        case 'M':
          event.preventDefault();
          ref.current.onToggleTalk();
          return;
        case 'Escape':
          ref.current.onEscape();
          return;
        default:
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);
}
