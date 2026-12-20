/**
 * Phone review (handoff 14, canvas R2-phone-panel.dc.html): video at the top
 * letterboxed on the grey, back button on the video area (the shell header
 * is gone on this screen), scrubber with scene ticks and "Scene 2 of 4 ·
 * name" plus timecode under it — nothing between the ticks and the scene
 * row — swipe left/right between candidates, and a pull-up sheet with the
 * same chips and the Now content plus the mic.
 */

import { type RefObject, type TouchEvent, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useParams } from 'react-router';
import { useRevisionRetry, useRevisionStop } from '../../api/queries';
import type { CaptureController, CaptureSnapshot } from '../../capture/controller';
import { CaptureStateBanners } from '../../capture/states';
import { RevisionFailure } from '../../ui';
import { formatClock } from '../capture/useCaptureController';
import { formatTimecode, formatTimecodeRange } from '../home/format';
import { serverLine } from './FeedbackDock';
import { MissingVideo } from './MissingVideo';
import { Scrubber } from './Scrubber';
import {
  PanelClaimsBody,
  PanelDirectorBody,
  PanelModelBody,
  PanelScriptBody,
  sceneFactText,
} from './SidePanel';
import { isStoppableRevision, isStoppedRevision, STOPPED_DETAIL } from './stop';
import { usePlayheadClock } from './usePlayheadClock';
import { PANEL_SECTIONS, type ReviewModel } from './useReview';

const SWIPE_THRESHOLD_PX = 50;

export interface PhoneReviewProps {
  model: ReviewModel;
  videoRef: RefObject<HTMLVideoElement | null>;
  onTimeChange: (timeMs: number, reason: 'frame' | 'seek') => void;
  onPlayStateChange: (playing: boolean) => void;
  onTogglePlay: () => void;
  controller: CaptureController;
  snapshot: CaptureSnapshot;
  /** True while a review session is live (handoff 14: the mic in the sheet). */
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
  const { revision, durationMs, timeMs, activeScene, activeLine } = model;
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

  const startTouchX = useRef<number | null>(null);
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

  const sceneIndex =
    revision !== null && activeScene !== null
      ? revision.scenes.findIndex((scene) => scene.id === activeScene.id)
      : -1;

  /* The sent/reply line for the sheet (small-ui-left item 4): the same
     wording the desktop FeedbackDock shows — "Sent to the director." until
     the director's reply arrives, then the reply itself. */
  const sentLine = snapshot.state === 'sent' ? serverLine(snapshot) : null;
  const hasReply =
    snapshot.serverStatus?.reply !== null && snapshot.serverStatus?.reply !== undefined;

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
    if (dx <= -SWIPE_THRESHOLD_PX) model.selectNeighbor(1);
    if (dx >= SWIPE_THRESHOLD_PX) model.selectNeighbor(-1);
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

  return (
    <div
      className="phone-review"
      data-testid="phone-review"
      data-candidate={model.candidate?.id ?? ''}
      data-revision-state={revision.state}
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
      </div>

      {/* Only the parts that exist: no scrubber, ticks or scene times for a
          video that does not exist (visual review 7). */}
      {showPlayer ? (
        <div className="phone-review__controls">
          <Scrubber
            timeMs={timeMs}
            durationMs={durationMs}
            onSeek={seekTo}
            ariaLabel="Video position"
            ticks={revision.scenes.map((scene) => ({ ms: scene.start_ms }))}
            className="phone-review__scrubber"
          />
          <div className="phone-review__scene-row">
            <span className="phone-review__scene" data-testid="phone-scene-label">
              {/* Before the first scene there is nothing to say (usage
                  review 2026-12): the row stays empty instead of
                  claiming "No scene yet" while scenes exist later. */}
              {sceneIndex >= 0
                ? `Scene ${sceneIndex + 1} of ${revision.scenes.length} · ${activeScene?.title ?? ''}`
                : null}
            </span>
            <span className="phone-review__time mono" data-testid="phone-timecode">
              {formatTimecodeRange(timeMs, durationMs)}
            </span>
          </div>
        </div>
      ) : (
        <div className="phone-review__controls phone-review__controls--static">
          <span className="phone-review__state mono" data-testid="phone-revision-state">
            rev {revision.number} ·{' '}
            {revision.state === 'failed'
              ? 'failed'
              : revision.progress !== null
                ? `${revision.state} ${Math.round(revision.progress * 100)}%`
                : revision.state}
          </span>
        </div>
      )}

      <section className={`phone-sheet${model.sheetExpanded ? '' : ' phone-sheet--collapsed'}`}>
        <button
          type="button"
          className="phone-sheet__handle"
          aria-expanded={model.sheetExpanded}
          aria-label={model.sheetExpanded ? 'Collapse sheet' : 'Pull up sheet'}
          onClick={() => model.setSheetExpanded(!model.sheetExpanded)}
        />
        <div className="phone-sheet__chips" role="tablist" aria-label="Panel sections">
          {PANEL_SECTIONS.map((section) => (
            <button
              key={section.id}
              type="button"
              role="tab"
              aria-selected={model.panelSection === section.id}
              className={`panel-chip${model.panelSection === section.id ? ' panel-chip--active' : ''}`}
              onClick={() => {
                model.setPanelSection(section.id);
                if (!model.sheetExpanded) model.setSheetExpanded(true);
              }}
            >
              {section.label}
            </button>
          ))}
        </div>
        {model.sheetExpanded ? (
          <div className="phone-sheet__body">
            <div className="phone-sheet__content" data-testid={`phone-panel-${model.panelSection}`}>
              {model.panelSection === 'now' ? (
                <>
                  <div className="panel-block">
                    <span className="section-label">SAYING</span>
                    <p className="phone-sheet__saying">
                      {activeLine !== null
                        ? `“${(activeLine.written || activeLine.spoken).trim()}”`
                        : '—'}
                    </p>
                  </div>
                  {activeScene !== null && sceneFactText(activeScene.simplifies) !== '' ? (
                    <div className="panel-block">
                      <span className="section-label">WHERE THE PICTURE SIMPLIFIES</span>
                      <p className="phone-sheet__simplifies text-2">
                        {sceneFactText(activeScene.simplifies)}
                      </p>
                    </div>
                  ) : null}
                </>
              ) : model.panelSection === 'model' ? (
                <PanelModelBody revision={revision} />
              ) : model.panelSection === 'claims' ? (
                <PanelClaimsBody claims={revision.claims} />
              ) : model.panelSection === 'script' ? (
                <PanelScriptBody script={revision.script} activeLineId={activeLine?.id ?? null} />
              ) : (
                <PanelDirectorBody
                  cards={model.projectQuery.data?.cards ?? []}
                  messages={model.projectQuery.data?.messages ?? []}
                />
              )}
            </div>
            <div className="phone-sheet__mic-row">
              <span className="muted" data-testid="phone-pin-note">
                {recording
                  ? `Recording · ${formatClock(snapshot.elapsedMs)} · saved through ${formatClock(snapshot.savedThroughMs)}`
                  : `Remarks pin to ${formatTimecode(timeMs)} and this panel`}
              </span>
              <button
                type="button"
                className={`mic${recording ? ' mic--recording' : ''}`}
                aria-label={recording ? 'Stop the review session' : 'Talk about this'}
                data-testid="phone-dock-mic"
                onClick={onTalkToggle}
              >
                <svg
                  width="22"
                  height="22"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="var(--on-record)"
                  strokeWidth="2"
                  strokeLinecap="round"
                  aria-hidden="true"
                >
                  <rect x="9" y="3" width="6" height="11" rx="3" />
                  <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
                </svg>
              </button>
            </div>
            {snapshot.state === 'error' && snapshot.error !== null ? (
              <p className="dock__status muted" data-testid="phone-dock-status">
                {snapshot.error}
              </p>
            ) : null}
            {/* The sent/reply line the desktop dock shows (small-ui-left
                item 4): phone used to show nothing after a remark was sent. */}
            {sentLine !== null ? (
              <p className="dock__status muted" data-testid="phone-dock-status">
                {hasReply ? (
                  <span className="dock__reply" data-testid="phone-dock-reply">
                    {sentLine}
                  </span>
                ) : (
                  sentLine
                )}
                {hasReply ? (
                  <Link
                    className="dock__reply-link"
                    to="/conversation"
                    data-testid="phone-dock-reply-link"
                  >
                    Open the conversation →
                  </Link>
                ) : null}
              </p>
            ) : null}
            <CaptureStateBanners controller={controller} snapshot={snapshot} />
          </div>
        ) : null}
      </section>
    </div>
  );
}
