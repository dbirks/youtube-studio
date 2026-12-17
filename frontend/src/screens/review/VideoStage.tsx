/**
 * The video stage (handoff 02): a real <video> with custom controls
 * (play/pause, scrubber, timecode) and the playhead clock. Captions are
 * part of the video picture (contract: drawn into the MP4), so the player
 * renders no second caption layer and no <track>; SRT/VTT serve YouTube and
 * export only.
 *
 * Rendering candidates are not playable: they show a dashed placeholder with
 * the percentage and no controls — a video that does not exist has no
 * playhead or scene times. Failed revisions show the reason and Retry.
 */

import { type JSX, type RefObject, useEffect, useMemo, useRef, useState } from 'react';
import { useRevisionRetry, useRevisionStop } from '../../api/queries';
import type { Revision } from '../../api/types';
import { formatTimecodeRange, stripRenderFailedPrefix } from '../home/format';
import { MissingVideo } from './MissingVideo';
import { Scrubber } from './Scrubber';
import { isStoppableRevision, isStoppedRevision, STOPPED_DETAIL } from './stop';
import { usePlayheadClock } from './usePlayheadClock';

export interface VideoStageProps {
  revision: Revision;
  durationMs: number;
  timeMs: number;
  playing: boolean;
  /**
   * A review session is recording: the video plays on, ducked, while the
   * owner speaks (handoff 02). Volume is restored when it stops.
   */
  ducking?: boolean;
  videoRef: RefObject<HTMLVideoElement | null>;
  /** reason: frame = playhead clock, seek = user moved the playhead. */
  onTimeChange: (timeMs: number, reason: 'frame' | 'seek') => void;
  onPlayStateChange: (playing: boolean) => void;
  /** Phone renders a smaller, centred stage. */
  phone?: boolean;
}

function PlayIcon({ playing }: { playing: boolean }) {
  if (playing) {
    return (
      <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
        <rect x="3" y="2" width="3.5" height="12" fill="var(--bg)" />
        <rect x="9.5" y="2" width="3.5" height="12" fill="var(--bg)" />
      </svg>
    );
  }
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M4 2v12l10-6z" fill="var(--bg)" />
    </svg>
  );
}

export function VideoStage({
  revision,
  durationMs,
  timeMs,
  playing,
  ducking = false,
  videoRef,
  onTimeChange,
  onPlayStateChange,
  phone = false,
}: VideoStageProps) {
  const retry = useRevisionRetry();
  const stop = useRevisionStop();
  const state = revision.state;
  const failed = state === 'failed';
  /* "Stopping…" from the press until the server settles the cancel (the
     revision.updated event then swaps this placeholder for "Stopped"). */
  const [stopRequested, setStopRequested] = useState(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: revision.id resets the stop press when another revision is shown
  useEffect(() => {
    setStopRequested(false);
  }, [revision.id]);
  const stopping = stop.isPending || stopRequested;
  const playable = state === 'ready';
  /* A ready revision can still have no video file (the file went missing,
     or the seed wrote the state directly): never an empty black player —
     the notice names the problem and offers "Make it again" (usage
     review 2026-12). The same notice covers a file that fails to
     load. */
  const hasVideo = revision.video_url !== null && revision.video_url !== '';
  const [videoErrored, setVideoErrored] = useState(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: revision.id resets the load error when another revision is shown
  useEffect(() => {
    setVideoErrored(false);
  }, [revision.id]);
  const showPlayer = playable && hasVideo && !videoErrored;

  /* Duck while a review session records: the picture and sound play on,
     quieter, so remarks land over what David is watching. playable
     re-runs it when the video element appears or goes away. */
  // biome-ignore lint/correctness/useExhaustiveDependencies: playable is a deliberate re-run trigger
  useEffect(() => {
    const video = videoRef.current;
    if (video === null) return;
    video.volume = ducking ? 0.25 : 1;
  }, [ducking, videoRef, playable]);

  /* Playhead clock: rVFC while playing, plus play/pause/seeked events. */
  const clockHandlers = useMemo(
    () => ({ onTimeChange, onPlayStateChange }),
    [onTimeChange, onPlayStateChange],
  );
  usePlayheadClock(videoRef, clockHandlers, playable, revision.id);

  /* Deep link (?t=ms from a Library script hit): move the video to the
     requested time once the file is loadable, so picture and playhead
     agree. It runs at most once per revision. */
  const deepLinkSeekDone = useRef(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: the ref resets whenever another revision is shown
  useEffect(() => {
    deepLinkSeekDone.current = false;
  }, [revision.id]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: revision.id re-arms the seek; the body reads it only through the ref
  useEffect(() => {
    if (!playable || deepLinkSeekDone.current || timeMs <= 0) return;
    const video = videoRef.current;
    if (video === null) return;
    const apply = (): void => {
      if (deepLinkSeekDone.current) return;
      deepLinkSeekDone.current = true;
      video.currentTime = Math.min(timeMs / 1000, Math.max(0, durationMs) / 1000);
    };
    if (video.readyState >= 1) {
      apply();
      return;
    }
    video.addEventListener('loadedmetadata', apply, { once: true });
    return () => video.removeEventListener('loadedmetadata', apply);
  }, [playable, timeMs, durationMs, revision.id, videoRef]);

  const togglePlay = (): void => {
    const video = videoRef.current;
    if (video === null) return;
    if (video.paused) {
      void video.play().catch(() => {});
    } else {
      video.pause();
    }
  };

  const seekTo = (ms: number): void => {
    const clamped = Math.min(Math.max(0, ms), Math.max(0, durationMs));
    const video = videoRef.current;
    if (video !== null) video.currentTime = clamped / 1000;
    onTimeChange(clamped, 'seek');
  };

  const stageClasses = ['video-stage', phone ? 'video-stage--phone' : ''].filter(Boolean).join(' ');

  let stage: JSX.Element;
  if (playable && !showPlayer) {
    stage = <MissingVideo revision={revision} />;
  } else if (showPlayer) {
    stage = (
      <div className="video-stage__frame">
        {/* biome-ignore lint/a11y/useMediaCaption: captions are drawn into the MP4 (contract rule); a <track> here would add the second caption layer the contract forbids. SRT/VTT serve YouTube and export. */}
        <video
          ref={videoRef}
          src={revision.video_url ?? undefined}
          poster={revision.poster_url || undefined}
          playsInline
          preload="metadata"
          data-testid="video"
          onClick={togglePlay}
          onError={() => setVideoErrored(true)}
        />
      </div>
    );
  } else if (failed) {
    const stopped = isStoppedRevision(revision);
    stage = (
      <div
        className={`video-stage__placeholder${
          stopped ? ' video-stage__placeholder--stopped' : ' video-stage__placeholder--failed'
        }`}
        data-testid="video-failed"
      >
        <span className="video-stage__placeholder-title">
          {stopped ? 'Stopped' : 'Render failed'}
        </span>
        <span className="video-stage__placeholder-reason">
          {stopped
            ? revision.detail !== ''
              ? revision.detail
              : (revision.error ?? STOPPED_DETAIL)
            : stripRenderFailedPrefix(revision.error)}
        </span>
        <button
          type="button"
          className="btn btn--sm btn--secondary"
          disabled={retry.isPending}
          onClick={() => retry.mutate(revision.id)}
        >
          {retry.isPending ? 'Retrying…' : stopped ? 'Continue' : 'Retry'}
        </button>
        {retry.isError ? (
          <span className="video-stage__placeholder-reason">
            Retry could not be posted; the director will keep the partial work.
          </span>
        ) : null}
      </div>
    );
  } else {
    const percent = Math.round((revision.progress ?? 0) * 100);
    stage = (
      <div className="video-stage__placeholder" data-testid="video-rendering">
        <span className="video-stage__percent mono">{percent}%</span>
        <span className="video-stage__placeholder-title">{state}</span>
        {revision.detail === '' ? null : (
          <span className="video-stage__placeholder-reason">{revision.detail}</span>
        )}
        {isStoppableRevision(revision) ? (
          <button
            type="button"
            className="btn btn--sm btn--secondary video-stage__stop"
            data-testid="revision-stop"
            disabled={stopping}
            onClick={() => stop.mutate(revision.id, { onSuccess: () => setStopRequested(true) })}
          >
            {stopping ? 'Stopping…' : 'Stop'}
          </button>
        ) : null}
        {stop.isError ? (
          <span className="video-stage__placeholder-reason">
            Stop could not be posted; press it again.
          </span>
        ) : null}
      </div>
    );
  }

  return (
    <div className={stageClasses} data-testid="video-stage">
      {stage}
      {showPlayer ? (
        <div className="video-stage__controls">
          <button
            type="button"
            className="video-stage__play"
            aria-label={playing ? 'Pause' : 'Play'}
            data-testid="play-button"
            data-playing={playing ? 'true' : 'false'}
            onClick={togglePlay}
          >
            <PlayIcon playing={playing} />
          </button>
          <Scrubber
            timeMs={timeMs}
            durationMs={durationMs}
            onSeek={seekTo}
            ariaLabel="Video position"
            className="video-stage__scrubber"
          />
          <span className="video-stage__timecode mono" data-testid="timecode">
            {formatTimecodeRange(timeMs, durationMs)}
          </span>
        </div>
      ) : null}
    </div>
  );
}
