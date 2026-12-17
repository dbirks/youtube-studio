/**
 * Playhead clock: reports the video's current time in ms. Uses
 * requestVideoFrameCallback while a frame callback is available and playing,
 * with timeupdate/seeked/play/pause events as the floor. Shared by the
 * desktop stage and the phone review.
 */

import { type RefObject, useEffect } from 'react';

export interface PlayheadClockHandlers {
  onTimeChange: (timeMs: number, reason: 'frame') => void;
  onPlayStateChange: (playing: boolean) => void;
}

// biome-ignore-start lint/correctness/useExhaustiveDependencies: the effect
// below re-attaches the clock when resetKey (the revision id) changes.
export function usePlayheadClock(
  videoRef: RefObject<HTMLVideoElement | null>,
  handlers: PlayheadClockHandlers,
  active: boolean,
  resetKey: string,
): void {
  useEffect(() => {
    const video = videoRef.current;
    if (video === null || !active) return;
    let stopped = false;
    let frameHandle = 0;

    const reportFrame = (): void => {
      if (stopped) return;
      handlers.onTimeChange(Math.round(video.currentTime * 1000), 'frame');
    };

    const step = (): void => {
      if (video.requestVideoFrameCallback === undefined) return;
      frameHandle = video.requestVideoFrameCallback((_now, metadata) => {
        if (stopped) return;
        handlers.onTimeChange(Math.round(metadata.mediaTime * 1000), 'frame');
        if (!video.paused) step();
      });
    };

    const onPlay = (): void => {
      handlers.onPlayStateChange(true);
      step();
    };
    const onPause = (): void => {
      handlers.onPlayStateChange(false);
      reportFrame();
    };
    const onSeeked = (): void => reportFrame();

    video.addEventListener('play', onPlay);
    video.addEventListener('pause', onPause);
    video.addEventListener('seeked', onSeeked);
    video.addEventListener('timeupdate', reportFrame);
    if (video.requestVideoFrameCallback !== undefined && !video.paused) step();

    return () => {
      stopped = true;
      if (frameHandle !== 0 && video.cancelVideoFrameCallback !== undefined) {
        video.cancelVideoFrameCallback(frameHandle);
      }
      video.removeEventListener('play', onPlay);
      video.removeEventListener('pause', onPause);
      video.removeEventListener('seeked', onSeeked);
      video.removeEventListener('timeupdate', reportFrame);
    };
    // The screen passes stable callbacks; resetKey restarts the clock when
    // the revision changes.
  }, [videoRef, handlers, active, resetKey]);
  // biome-ignore-end lint/correctness/useExhaustiveDependencies: intentional restart key
}
