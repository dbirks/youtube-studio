/**
 * Phone review (handoff 20–23, round 5): the video fills everything above
 * a small sheet; the sheet (PhoneSheet.tsx) carries the video thumbnails,
 * the scrubber with scene ticks and the transport. Back button on the
 * video area (the shell header is gone on this screen), swipe left/right
 * between candidates (kept from handoff 14), and a first-visit hint
 * ("Swipe sideways or tap a thumbnail", screen 23) shown once and
 * remembered in localStorage.
 */

import {
  type RefObject,
  type TouchEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { Link, useParams } from 'react-router';
import { useRevisionRetry, useRevisionStop } from '../../api/queries';
import type { CaptureController, CaptureSnapshot } from '../../capture/controller';
import { RevisionFailure } from '../../ui';
import { MissingVideo } from './MissingVideo';
import { PhoneSheet } from './PhoneSheet';
import { isStoppableRevision, isStoppedRevision, STOPPED_DETAIL } from './stop';
import { usePlayheadClock } from './usePlayheadClock';
import type { ReviewModel } from './useReview';

const SWIPE_THRESHOLD_PX = 50;

/** Screen 23: the switch hint shows once, then is remembered. */
const HINT_KEY = 'studio:phone-review-hint:seen';

function hintSeenInitially(): boolean {
  try {
    return window.localStorage.getItem(HINT_KEY) === '1';
  } catch {
    /* Storage blocked (private mode): do not nag, just skip the hint. */
    return true;
  }
}

export interface PhoneReviewProps {
  model: ReviewModel;
  videoRef: RefObject<HTMLVideoElement | null>;
  onTimeChange: (timeMs: number, reason: 'frame' | 'seek') => void;
  onPlayStateChange: (playing: boolean) => void;
  onTogglePlay: () => void;
  controller: CaptureController;
  snapshot: CaptureSnapshot;
  /** True while a review session is live (handoff 22: the mic in the sheet). */
  recording: boolean;
  onTalkToggle: () => void;
}

export function PhoneReview({
  model,
  videoRef,
  onTimeChange,
  onPlayStateChange,
  onTogglePlay,
  controller,
  snapshot,
  recording,
  onTalkToggle,
}: PhoneReviewProps) {
  const { revision, durationMs } = model;
  /* Only used by the no-video state: the research link needs the project id. */
  const { projectId = '' } = useParams<{ projectId: string }>();

  /* Duck while recording, like the desktop stage. revision?.state
     re-runs it when the video element is replaced by another revision. */
  // biome-ignore lint/correctness/useExhaustiveDependencies: revision.state is a deliberate re-run trigger
  useEffect(() => {
    const video = videoRef.current;
    if (video === null) return;
    video.volume = recording ? 0.25 : 1;
  }, [recording, videoRef, revision?.state]);

  /* A ready revision can still have no video file: the notice replaces the
     black player, and a file that fails to load gets the same notice
     (usage review 2026-12). The hooks sit above the no-video early
     return so the hook order stays stable. */
  const [videoErrored, setVideoErrored] = useState(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: revision.id resets the load error when another revision is shown
  useEffect(() => {
    setVideoErrored(false);
  }, [revision?.id]);
  /* Stop for a video still being made; "Stopping…" until the server settles
     the cancel, then the box turns into "Stopped" with "Continue". */
  const stop = useRevisionStop();
  const retry = useRevisionRetry();
  const [stopRequested, setStopRequested] = useState(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: revision.id resets the stop press when another revision is shown
  useEffect(() => {
    setStopRequested(false);
  }, [revision?.id]);
  const stopping = stop.isPending || stopRequested;
  const lastTouchX = useRef<number | null>(null);
  const clockHandlers = useMemo(
    () => ({ onTimeChange, onPlayStateChange }),
    [onTimeChange, onPlayStateChange],
  );
  usePlayheadClock(videoRef, clockHandlers, revision?.state === 'ready', revision?.id ?? '');

  /* Screen 23: the first-visit hint. Marked seen on the first video
     switch (thumbnail tap or swipe) or sheet interaction. */
  const [hintSeen, setHintSeen] = useState(hintSeenInitially);
  const markHintSeen = useCallback((): void => {
    setHintSeen((seen) => {
      if (!seen) {
        try {
          window.localStorage.setItem(HINT_KEY, '1');
        } catch {
          /* Storage blocked: the hint stays unremembered for this visit. */
        }
      }
      return true;
    });
  }, []);

  /* A thumbnail tap (or a same-video restart) starts the new video at
     0:00 and plays it (handoff 20 + acceptance: "tapping the second
     thumbnail plays the second video"). The ref bridges the click and
     the re-render that swaps the video source. Switching candidates
     re-fetches the revision, so the start waits for a playable revision:
     consuming the ref while the revision query is still empty (the brief
     no-video flash) would lose the start. */
  const pendingStartRef = useRef(false);
  useEffect(() => {
    if (!pendingStartRef.current) return;
    if (revision === null || revision.state !== 'ready') return;
    const video = videoRef.current;
    if (video === null) return;
    pendingStartRef.current = false;
    video.currentTime = 0;
    void video.play().catch(() => {});
  }, [revision, videoRef]);

  const pickVideo = useCallback(
    (candidateId: string): void => {
      markHintSeen();
      if (candidateId === model.candidateId) {
        const video = videoRef.current;
        if (video !== null) {
          video.currentTime = 0;
          void video.play().catch(() => {});
        }
        onTimeChange(0, 'seek');
        return;
      }
      pendingStartRef.current = true;
      model.selectCandidate(candidateId);
    },
    [markHintSeen, model, onTimeChange, videoRef],
  );

  const startTouchX = useRef<number | null>(null);
  const handleTouchStart = (event: TouchEvent<HTMLDivElement>): void => {
    const x = event.touches[0]?.clientX ?? event.changedTouches[0]?.clientX ?? null;
    startTouchX.current = x;
    lastTouchX.current = x;
  };
  const handleTouchMove = (event: TouchEvent<HTMLDivElement>): void => {
    lastTouchX.current = event.touches[0]?.clientX ?? lastTouchX.current;
  };
  const handleTouchEnd = (event: TouchEvent<HTMLDivElement>): void => {
    const start = startTouchX.current;
    startTouchX.current = null;
    lastTouchX.current = null;
    if (start === null) return;
    const endX = event.changedTouches[0]?.clientX ?? lastTouchX.current ?? start;
    const dx = endX - start;
    if (dx <= -SWIPE_THRESHOLD_PX) {
      markHintSeen();
      model.selectNeighbor(1);
    }
    if (dx >= SWIPE_THRESHOLD_PX) {
      markHintSeen();
      model.selectNeighbor(-1);
    }
  };

  const seekTo = (ms: number): void => {
    const clamped = Math.min(Math.max(0, ms), Math.max(0, durationMs));
    const video = videoRef.current;
    if (video !== null) video.currentTime = clamped / 1000;
    onTimeChange(clamped, 'seek');
  };

  if (revision === null) {
    /* No finished video yet: one sentence about what is happening and the
       link to the research page (same state as the desktop review). */
    const statusLine = model.project?.status_line ?? '';
    return (
      <div className="phone-review" data-testid="phone-review" data-candidate="">
        <Link to="/" className="phone-review__back" aria-label="Back">
          ←
        </Link>
        <div className="phone-review__empty-col">
          <p className="muted phone-review__empty" data-testid="phone-review-no-video">
            {statusLine !== '' ? statusLine : 'The director is working on this project.'}
          </p>
          <Link
            to={`/projects/${projectId}/research`}
            className="btn btn--md btn--secondary"
            data-testid="phone-review-research-link"
          >
            See what the director found
          </Link>
        </div>
      </div>
    );
  }

  const playable = revision.state === 'ready';
  const hasVideo = revision.video_url !== null && revision.video_url !== '';
  const showPlayer = playable && hasVideo && !videoErrored;
  const showHint = !hintSeen && model.candidates.length > 1;

  return (
    <div
      className="phone-review"
      data-testid="phone-review"
      data-candidate={model.candidate?.id ?? ''}
      data-revision-state={revision.state}
      data-sheet={model.sheetExpanded ? 'tall' : 'small'}
    >
      <div
        className="phone-review__stage-wrap"
        onTouchStart={handleTouchStart}
        onTouchMove={handleTouchMove}
        onTouchEnd={handleTouchEnd}
      >
        <Link to="/" className="phone-review__back" aria-label="Back">
          ←
        </Link>
        {showPlayer ? (
          <div className="phone-review__video-box">
            {/* biome-ignore lint/a11y/useMediaCaption: captions are drawn into the MP4 (contract rule); no second caption layer on the player. */}
            <video
              ref={videoRef}
              src={revision.video_url ?? undefined}
              poster={revision.poster_url || undefined}
              playsInline
              preload="metadata"
              data-testid="video"
              onClick={onTogglePlay}
              onError={() => setVideoErrored(true)}
            />
          </div>
        ) : playable ? (
          <div className="phone-review__video-box phone-review__video-box--missing">
            <MissingVideo revision={revision} phone />
          </div>
        ) : (
          <div className="phone-review__video-box phone-review__video-box--static">
            {revision.state === 'failed' ? (
              isStoppedRevision(revision) ? (
                <span className="phone-review__static-fail" data-testid="phone-revision-stopped">
                  <span className="phone-review__static-title">Stopped</span>
                  <span className="phone-review__static-reason">
                    {revision.detail !== '' ? revision.detail : (revision.error ?? STOPPED_DETAIL)}
                  </span>
                  <button
                    type="button"
                    className="btn btn--md btn--secondary phone-review__stop"
                    data-testid="revision-continue"
                    disabled={retry.isPending}
                    onClick={() => retry.mutate(revision.id)}
                  >
                    {retry.isPending ? 'Retrying…' : 'Continue'}
                  </button>
                </span>
              ) : (
                <span className="phone-review__static-fail">
                  <span className="phone-review__static-title">Render failed</span>
                  {/* One plain sentence first; the raw server text stays
                      behind "Show details". */}
                  <RevisionFailure error={revision.error} />
                </span>
              )
            ) : isStoppableRevision(revision) ? (
              <span className="phone-review__static-fail">
                <span className="mono">
                  {revision.progress !== null
                    ? `${Math.round(revision.progress * 100)}%`
                    : revision.state === 'queued'
                      ? 'queued'
                      : revision.state}
                </span>
                {revision.state === 'queued' && revision.stuck_queued === true ? (
                  /* Queued with no workflow progress for over ten minutes:
                     the same Retry a failed revision gets. */
                  <button
                    type="button"
                    className="btn btn--md btn--secondary phone-review__stop"
                    data-testid="revision-retry"
                    disabled={retry.isPending}
                    onClick={() => retry.mutate(revision.id)}
                  >
                    {retry.isPending ? 'Retrying…' : 'Retry'}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn btn--md btn--secondary phone-review__stop"
                    data-testid="revision-stop"
                    disabled={stopping}
                    onClick={() =>
                      stop.mutate(revision.id, { onSuccess: () => setStopRequested(true) })
                    }
                  >
                    {stopping ? 'Stopping…' : 'Stop'}
                  </button>
                )}
                {stop.isError ? (
                  <span className="phone-review__static-reason">
                    Stop could not be posted; press it again.
                  </span>
                ) : null}
              </span>
            ) : (
              <span className="mono">
                {revision.progress !== null
                  ? `${Math.round(revision.progress * 100)}%`
                  : revision.state === 'queued'
                    ? 'queued'
                    : revision.state}
              </span>
            )}
          </div>
        )}
        {showHint ? (
          <div className="phone-review__hint-layer" data-testid="phone-review-hint">
            <span className="phone-review__hint-text">Swipe sideways or tap a thumbnail</span>
            <span className="phone-review__hint-tab" aria-hidden="true" />
          </div>
        ) : null}
      </div>

      <PhoneSheet
        model={model}
        recording={recording}
        snapshot={snapshot}
        controller={controller}
        showPlayer={showPlayer}
        onTogglePlay={onTogglePlay}
        onSeek={seekTo}
        onTalkToggle={onTalkToggle}
        onPickVideo={pickVideo}
      />
    </div>
  );
}
