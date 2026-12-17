/**
 * React glue for the capture controller: one shared controller instance per
 * page load (so navigating away mid-recording never stops it) exposed to
 * components through useSyncExternalStore.
 */

import { useEffect, useMemo, useSyncExternalStore } from 'react';
import { CaptureController, type CaptureSnapshot } from '../../capture/controller';

let sharedController: CaptureController | null = null;

/**
 * The one controller for this page load. Every screen that records (capture,
 * review dock, compare dock) uses this instance, so navigating away
 * mid-recording never stops it and two screens never fight over the mic.
 */
export function getSharedController(): CaptureController {
  sharedController ??= new CaptureController();
  return sharedController;
}

export function useCaptureController(): {
  controller: CaptureController;
  snapshot: CaptureSnapshot;
} {
  const controller = useMemo(() => getSharedController(), []);
  const snapshot = useSyncExternalStore(
    controller.subscribe,
    controller.getSnapshot,
    controller.getSnapshot,
  );
  useEffect(() => {
    void controller.checkRecovery();
  }, [controller]);
  return { controller, snapshot };
}

/** True when the user asked for reduced motion (handoff accessibility rule). */
export function useReducedMotion(): boolean {
  return useSyncExternalStore(
    (callback) => {
      const query = window.matchMedia('(prefers-reduced-motion: reduce)');
      query.addEventListener('change', callback);
      return () => query.removeEventListener('change', callback);
    },
    () => window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    () => false,
  );
}

/** m:ss clock (handoff timer: "12:41", "0:09"). */
export function formatClock(ms: number): string {
  const totalSeconds = Math.max(0, Math.round(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${String(seconds).padStart(2, '0')}`;
}

/** "5:18 PM" for the interrupted-recording offer. */
export function formatWallClock(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}
