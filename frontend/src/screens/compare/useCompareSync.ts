/**
 * Synced playback for the two Compare videos (handoff 03).
 *
 * Video A is the leader: its clock drives the shared timecode. "Sync by
 * scene" lines up scene starts by order — when A is in scene k, B shows its
 * own scene k, keeping the elapsed time inside the scene; otherwise (and
 * whenever B has fewer scenes) playback syncs by time. Seeks apply to both
 * videos immediately; while playing, B is corrected when it drifts (time
 * mode: > 100 ms; scene mode: on scene changes and large drift).
 */

import { type RefObject, useCallback, useEffect, useRef, useState } from 'react';
import type { Scene } from '../../api/types';

export type SyncMode = 'time' | 'scene';
export type SoundSide = 'a' | 'b';

const TIME_DRIFT_CORRECTION_MS = 100;
const SCENE_DRIFT_CORRECTION_MS = 500;

export interface CompareSync {
  aRef: RefObject<HTMLVideoElement | null>;
  bRef: RefObject<HTMLVideoElement | null>;
  playing: boolean;
  /** Leader (video A) time in ms; drives the scrubber and timecode. */
  timeMs: number;
  mode: SyncMode;
  sound: SoundSide;
  durationMs: number;
  toggle: () => void;
  seek: (ms: number) => void;
  setMode: (mode: SyncMode) => void;
  setSound: (side: SoundSide) => void;
}

/** Index of the scene containing t (last scene whose start <= t), or -1. */
function sceneIndexAt(scenes: Scene[], tMs: number): number {
  let index = -1;
  for (let i = 0; i < scenes.length; i += 1) {
    const scene = scenes[i];
    if (scene === undefined) continue;
    if (scene.start_ms <= tMs) index = i;
  }
  return index;
}

export function useCompareSync(
  aScenes: Scene[] | null,
  bScenes: Scene[] | null,
  durationMs: number,
  ready: boolean,
): CompareSync {
  const aRef = useRef<HTMLVideoElement | null>(null);
  const bRef = useRef<HTMLVideoElement | null>(null);
  const [playing, setPlaying] = useState(false);
  const [timeMs, setTimeMs] = useState(0);
  const [mode, setModeState] = useState<SyncMode>('time');
  const [sound, setSoundState] = useState<SoundSide>('a');

  /* Latest values for the event handlers without re-attaching listeners. */
  const stateRef = useRef({ aScenes, bScenes, mode, durationMs });
  stateRef.current = { aScenes, bScenes, mode, durationMs };
  const lastSceneIndexRef = useRef(-1);

  /** Map a leader time to the follower time for the current mode. */
  const mapTime = useCallback((tMs: number): number => {
    const {
      aScenes: scenesA,
      bScenes: scenesB,
      mode: current,
      durationMs: duration,
    } = stateRef.current;
    if (current !== 'scene' || scenesA === null || scenesB === null) return tMs;
    const index = sceneIndexAt(scenesA, tMs);
    if (index < 0 || index >= scenesB.length) return tMs;
    const startA = scenesA[index];
    const startB = scenesB[index];
    if (startA === undefined || startB === undefined) return tMs;
    const mapped = startB.start_ms + (tMs - startA.start_ms);
    return Math.min(Math.max(0, mapped), Math.max(0, duration));
  }, []);

  /** Push the leader time to both videos (seeks happen here). */
  const applyToPair = (tMs: number): void => {
    const a = aRef.current;
    const b = bRef.current;
    if (a !== null) a.currentTime = tMs / 1000;
    if (b !== null) b.currentTime = mapTime(tMs) / 1000;
    lastSceneIndexRef.current =
      stateRef.current.aScenes === null ? -1 : sceneIndexAt(stateRef.current.aScenes, tMs);
  };

  const seek = (ms: number): void => {
    const clamped = Math.min(Math.max(0, ms), Math.max(0, stateRef.current.durationMs));
    setTimeMs(clamped);
    applyToPair(clamped);
  };

  const toggle = (): void => {
    const a = aRef.current;
    const b = bRef.current;
    if (a === null || b === null) return;
    if (a.paused) {
      void a.play().catch(() => {});
      void b.play().catch(() => {});
    } else {
      a.pause();
      b.pause();
    }
  };

  const setMode = (next: SyncMode): void => {
    setModeState(next);
    stateRef.current = { ...stateRef.current, mode: next };
    // Re-apply the current time so the new alignment takes effect at once.
    applyToPair(timeMs);
  };

  const setSound = (side: SoundSide): void => setSoundState(side);

  /* The leader clock on video A. */
  useEffect(() => {
    const a = aRef.current;
    const b = bRef.current;
    if (a === null || b === null || !ready) return;
    let stopped = false;
    let frameHandle = 0;

    const correctFollower = (tMs: number): void => {
      const { mode: current } = stateRef.current;
      const target = mapTime(tMs);
      const drift = Math.abs(b.currentTime * 1000 - target);
      const threshold = current === 'scene' ? SCENE_DRIFT_CORRECTION_MS : TIME_DRIFT_CORRECTION_MS;
      if (current === 'scene') {
        const index =
          stateRef.current.aScenes === null ? -1 : sceneIndexAt(stateRef.current.aScenes, tMs);
        if (index !== lastSceneIndexRef.current) {
          lastSceneIndexRef.current = index;
          b.currentTime = target / 1000;
          return;
        }
      }
      if (drift > threshold) b.currentTime = target / 1000;
    };

    const onTimeUpdate = (): void => {
      const t = Math.round(a.currentTime * 1000);
      setTimeMs(t);
      if (!a.paused) correctFollower(t);
    };
    const onPlay = (): void => setPlaying(true);
    const onPause = (): void => setPlaying(false);
    const onEnded = (): void => setPlaying(false);
    const step = (): void => {
      if (stopped || a.paused) return;
      if (a.requestVideoFrameCallback === undefined) return;
      frameHandle = a.requestVideoFrameCallback((_now, metadata) => {
        if (stopped) return;
        const t = Math.round(metadata.mediaTime * 1000);
        setTimeMs(t);
        correctFollower(t);
        step();
      });
    };

    a.addEventListener('timeupdate', onTimeUpdate);
    a.addEventListener('play', onPlay);
    a.addEventListener('pause', onPause);
    a.addEventListener('ended', onEnded);
    a.addEventListener('seeked', onTimeUpdate);
    if (!a.paused) step();

    return () => {
      stopped = true;
      if (frameHandle !== 0 && a.cancelVideoFrameCallback !== undefined) {
        a.cancelVideoFrameCallback(frameHandle);
      }
      a.removeEventListener('timeupdate', onTimeUpdate);
      a.removeEventListener('play', onPlay);
      a.removeEventListener('pause', onPause);
      a.removeEventListener('ended', onEnded);
      a.removeEventListener('seeked', onTimeUpdate);
    };
    // mapTime is stable (it reads stateRef), so this effect only restarts
    // when the videos become ready.
  }, [ready, mapTime]);

  return { aRef, bRef, playing, timeMs, mode, sound, durationMs, toggle, seek, setMode, setSound };
}
