/**
 * Phone review sheet (handoff 20–23, canvas R3-review-peek, -expanded,
 * -talking): one sheet with exactly two snap positions.
 *
 * Small (the default, about 240 px): drag handle, the project's videos as
 * thumbnails (the playing one ringed, rendering ones dashed with %), the
 * playing video's title and "rev N · i of n ready", the scrubber with
 * scene ticks, the scene/time row, and the transport (−5 s, play/pause,
 * +5 s, mic).
 *
 * Tall (about 60 % of the screen): the mini player keeps playing above
 * with its scrubber; the sheet shows the title + "Scene X · time", the
 * chips Now · Model · Claims · Script · Director, the section's content
 * (scrolls inside the sheet), and the same transport pinned at the bottom.
 *
 * The drag is real: pointer events on the handle and the sheet header, a
 * quick flick moves one position in its direction, a slow drag snaps to
 * the nearer position, a tap on the handle toggles, and
 * prefers-reduced-motion snaps without animation.
 */

import { type PointerEvent as ReactPointerEvent, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';
import type { Candidate } from '../../api/types';
import type { CaptureController, CaptureSnapshot } from '../../capture/controller';
import { CaptureStateBanners } from '../../capture/states';
import { formatClock } from '../capture/useCaptureController';
import { formatTimecode, formatTimecodeRange } from '../home/format';
import { serverLine } from './FeedbackDock';
import { NewerRevision } from './NewerRevision';
import { Scrubber } from './Scrubber';
import {
  PanelClaimsBody,
  PanelDirectorBody,
  PanelModelBody,
  PanelScriptBody,
  sceneFactText,
} from './SidePanel';
import { PANEL_SECTIONS, type ReviewModel } from './useReview';

/** The tall position is ~60 % of the viewport (handoff screen 21). */
export const SHEET_TALL_RATIO = 0.6;
/** The small position never shrinks below this, even if content is tiny. */
export const SHEET_SMALL_MIN_PX = 220;
/** A drag faster than this (px/ms, positive = growing) flicks to tall. */
export const FLICK_VELOCITY_PX_MS = 0.4;
/** Pointer travel below this (px) counts as a tap, not a drag. */
export const TAP_SLOP_PX = 8;

export type SheetSnap = 'small' | 'tall';

export function clampSheetHeight(heightPx: number, smallPx: number, tallPx: number): number {
  return Math.min(Math.max(heightPx, smallPx), tallPx);
}

/**
 * Where the sheet lands when the finger lifts. A quick flick moves one
 * position in its direction; a slow drag snaps to the nearer of the two
 * (a tie stays small). velocityPxMs is the smoothed drag velocity:
 * positive while the sheet grows (the finger moves up).
 */
export function resolveSheetSnap(
  currentPx: number,
  smallPx: number,
  tallPx: number,
  velocityPxMs: number,
): SheetSnap {
  if (velocityPxMs >= FLICK_VELOCITY_PX_MS) return 'tall';
  if (velocityPxMs <= -FLICK_VELOCITY_PX_MS) return 'small';
  return currentPx - smallPx <= tallPx - currentPx ? 'small' : 'tall';
}

/* ---------------------------------------------------------------- drag --- */

interface DragState {
  pointerId: number;
  startY: number;
  startPx: number;
  moved: boolean;
  lastT: number;
  lastPx: number;
  velocity: number;
}

/* ------------------------------------------------------- level meter --- */

/** The talking level bars (canvas R3-review-talking): deterministic bar
 * heights modulated by the live level; text only under reduced motion
 * (handoff "Accessibility"). */
const LEVEL_BARS: { id: string; base: number; dim: boolean }[] = [
  { id: 'a', base: 6, dim: false },
  { id: 'b', base: 12, dim: false },
  { id: 'c', base: 16, dim: false },
  { id: 'd', base: 8, dim: false },
  { id: 'e', base: 13, dim: false },
  { id: 'f', base: 17, dim: false },
  { id: 'g', base: 9, dim: false },
  { id: 'h', base: 14, dim: false },
  { id: 'i', base: 10, dim: true },
  { id: 'j', base: 15, dim: true },
  { id: 'k', base: 12, dim: true },
  { id: 'l', base: 17, dim: true },
];

function PhoneLevelMeter({
  level,
  micOk,
  reducedMotion,
}: {
  level: number;
  micOk: boolean;
  reducedMotion: boolean;
}) {
  if (reducedMotion) {
    return (
      <span className="phone-level__text" data-testid="phone-level-text">
        {micOk ? 'Mic hearing you' : 'Mic too quiet'}
      </span>
    );
  }
  return (
    <span className="phone-level" data-testid="phone-level" aria-hidden="true">
      {LEVEL_BARS.map((bar) => {
        const boost = 0.55 + Math.min(1, Math.max(0, level) * 2);
        const height = Math.max(3, Math.min(18, Math.round(bar.base * boost)));
        return (
          <span
            key={bar.id}
            className={`phone-level__bar${bar.dim ? ' phone-level__bar--dim' : ''}`}
            style={{ height: `${height}px` }}
          />
        );
      })}
    </span>
  );
}

/* ----------------------------------------------------------- thumbs --- */

interface ThumbInfo {
  candidate: Candidate;
  playing: boolean;
  posterUrl: string | null;
  /** Dashed placeholder text: the rendering % or a short state word. */
  pending: string | null;
}

function thumbInfos(model: ReviewModel): ThumbInfo[] {
  return model.candidates.map((candidate) => {
    const playing = candidate.id === model.candidateId;
    const readyId = candidate.latest_ready_revision_id;
    let posterUrl: string | null = null;
    let pending: string | null = null;
    if (readyId !== null) {
      posterUrl =
        candidate.revisions.find((revision) => revision.id === readyId)?.poster_url ?? null;
    } else {
      const newest = [...candidate.revisions].sort((a, b) => b.number - a.number)[0];
      if (newest !== undefined) {
        pending =
          newest.progress !== null
            ? `${Math.round(newest.progress * 100)}%`
            : newest.state === 'queued'
              ? 'queued'
              : newest.state;
      }
    }
    return { candidate, playing, posterUrl, pending };
  });
}

/**
 * How far the thumbnail row must scroll to centre the playing thumb:
 * positive scrolls right (walk-fixes2). The browser clamps the result to
 * the scrollable range when it is applied.
 */
export function centeredScrollDelta(
  rowLeftPx: number,
  thumbLeftPx: number,
  rowClientWidthPx: number,
  thumbWidthPx: number,
): number {
  return thumbLeftPx - rowLeftPx - (rowClientWidthPx - thumbWidthPx) / 2;
}

/**
 * With more videos than fit beside the title the thumb row scrolls
 * sideways; the playing one is always scrolled into view (walk-fixes2).
 */
export function scrollPlayingThumbIntoView(row: HTMLDivElement | null, candidateId: string): void {
  if (row === null) return;
  const playing = [...row.querySelectorAll<HTMLElement>('[data-playing="true"]')].find(
    (thumb) => thumb.dataset.candidateId === candidateId,
  );
  if (playing === undefined) return;
  const thumbBox = playing.getBoundingClientRect();
  const delta = centeredScrollDelta(
    row.getBoundingClientRect().left,
    thumbBox.left,
    row.clientWidth,
    thumbBox.width,
  );
  if (Math.abs(delta) > 1) row.scrollLeft += delta;
}

function VideoThumbs({
  model,
  onPickVideo,
}: {
  model: ReviewModel;
  onPickVideo: (candidateId: string) => void;
}) {
  const rowRef = useRef<HTMLDivElement | null>(null);
  const candidateId = model.candidateId ?? '';
  /* The playing thumb follows the scroll position, whenever the picked
     video changes (a tap on a thumb further along the row). */
  useEffect(() => {
    scrollPlayingThumbIntoView(rowRef.current, candidateId);
  }, [candidateId]);
  const infos = thumbInfos(model);
  const readyCount = model.candidates.filter(
    (candidate) => candidate.latest_ready_revision_id !== null,
  ).length;
  return (
    <div className="phone-thumbs" data-testid="phone-thumbs">
      {/* The row scrolls sideways when the videos do not fit next to the
          title; the title and rev line keep their own minimum width. */}
      <div className="phone-thumbs__row" data-testid="phone-thumbs-row" ref={rowRef}>
        {infos.map(({ candidate, playing, posterUrl, pending }) => (
          <button
            key={candidate.id}
            type="button"
            className={`phone-thumb${playing ? ' phone-thumb--playing' : ''}${
              pending !== null ? ' phone-thumb--pending' : ''
            }`}
            data-testid="phone-video-thumb"
            data-candidate-id={candidate.id}
            data-playing={playing ? 'true' : 'false'}
            aria-label={playing ? `${candidate.title}, playing` : candidate.title}
            aria-current={playing ? 'true' : undefined}
            onClick={() => onPickVideo(candidate.id)}
          >
            {pending !== null ? (
              <span className="phone-thumb__pending mono">{pending}</span>
            ) : posterUrl !== null ? (
              <img src={posterUrl} alt="" width={30} height={53} />
            ) : (
              <span className="phone-thumb__blank" aria-hidden="true" />
            )}
          </button>
        ))}
      </div>
      <div className="phone-thumbs__meta">
        <span className="phone-thumbs__title" data-testid="phone-video-title">
          {model.candidate?.title ?? ''}
        </span>
        <span className="phone-thumbs__rev mono" data-testid="phone-rev-line">
          rev {model.revision?.number ?? '–'} · {readyCount} of {model.candidates.length} ready
        </span>
      </div>
    </div>
  );
}

/* ---------------------------------------------------------- scrubber --- */

/** The scrubber with scene ticks and the scene/time row (handoff 14 and
 * round 5 screens 20/21): inside the small sheet, and above the sheet in
 * the tall position where it belongs to the mini player. */
function ScrubBlock({ model, onSeek }: { model: ReviewModel; onSeek: (ms: number) => void }) {
  const { revision, durationMs, timeMs, activeScene } = model;
  if (revision === null) return null;
  const sceneIndex =
    activeScene !== null ? revision.scenes.findIndex((scene) => scene.id === activeScene.id) : -1;
  return (
    <div className="phone-sheet__scrub">
      <Scrubber
        timeMs={timeMs}
        durationMs={durationMs}
        onSeek={onSeek}
        ariaLabel="Video position"
        ticks={revision.scenes.map((scene) => ({ ms: scene.start_ms }))}
        className="phone-review__scrubber"
      />
      <div className="phone-review__scene-row">
        <span className="phone-review__scene" data-testid="phone-scene-label">
          {/* Before the first scene there is nothing to say: the row stays
              empty instead of claiming "No scene yet". */}
          {sceneIndex >= 0
            ? `Scene ${sceneIndex + 1} of ${revision.scenes.length} · ${activeScene?.title ?? ''}`
            : null}
        </span>
        <span className="phone-review__time mono" data-testid="phone-timecode">
          {formatTimecodeRange(timeMs, durationMs)}
        </span>
      </div>
    </div>
  );
}

/* ---------------------------------------------------------- transport --- */

interface TransportProps {
  model: ReviewModel;
  recording: boolean;
  snapshot: CaptureSnapshot;
  showPlayer: boolean;
  reducedMotion: boolean;
  onTogglePlay: () => void;
  onSeek: (ms: number) => void;
  onTalkToggle: () => void;
}

/** −5 s, play/pause, +5 s and the mic (handoff screens 20–22). While
 * talking, the level, elapsed time and "saved through" sit beside the mic,
 * which becomes Stop. */
function Transport({
  model,
  recording,
  snapshot,
  showPlayer,
  reducedMotion,
  onTogglePlay,
  onSeek,
  onTalkToggle,
}: TransportProps) {
  const disabled = !showPlayer;
  return (
    <div className="phone-transport" data-testid="phone-transport">
      <button
        type="button"
        className="phone-transport__seek mono"
        data-testid="phone-seek-back"
        aria-label="Back 5 seconds"
        disabled={disabled}
        onClick={() => onSeek(model.timeMs - 5_000)}
      >
        −5
      </button>
      <button
        type="button"
        className="phone-transport__play"
        data-testid="phone-play-toggle"
        aria-label={model.playing ? 'Pause' : 'Play'}
        disabled={disabled}
        onClick={onTogglePlay}
      >
        {model.playing ? (
          <svg width="18" height="18" viewBox="0 0 16 16" aria-hidden="true">
            <rect x="3" y="2" width="3.5" height="12" fill="currentColor" />
            <rect x="9.5" y="2" width="3.5" height="12" fill="currentColor" />
          </svg>
        ) : (
          <svg width="20" height="20" viewBox="0 0 16 16" aria-hidden="true">
            <path d="M4 2l10 6-10 6z" fill="currentColor" />
          </svg>
        )}
      </button>
      <button
        type="button"
        className="phone-transport__seek mono"
        data-testid="phone-seek-forward"
        aria-label="Forward 5 seconds"
        disabled={disabled}
        onClick={() => onSeek(model.timeMs + 5_000)}
      >
        +5
      </button>
      {recording ? (
        <div className="phone-transport__talk">
          <div className="phone-transport__talk-row">
            <PhoneLevelMeter
              level={snapshot.level}
              micOk={snapshot.micOk}
              reducedMotion={reducedMotion}
            />
            <span className="phone-transport__elapsed mono" data-testid="phone-elapsed">
              {formatClock(snapshot.elapsedMs)}
            </span>
          </div>
          <span className="phone-transport__saved" data-testid="phone-saved-through">
            saved through {formatClock(snapshot.savedThroughMs)}
          </span>
        </div>
      ) : (
        <span className="phone-transport__spacer" aria-hidden="true" />
      )}
      <button
        type="button"
        className={`mic mic--56${recording ? ' mic--recording' : ''}`}
        aria-label={recording ? 'Stop talking and send' : 'Talk about this'}
        data-testid="phone-dock-mic"
        onClick={onTalkToggle}
      >
        {recording ? (
          <span className="phone-dock-mic__stop" aria-hidden="true" />
        ) : (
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
        )}
      </button>
    </div>
  );
}

/* -------------------------------------------------------------- sheet --- */

export interface PhoneSheetProps {
  model: ReviewModel;
  recording: boolean;
  snapshot: CaptureSnapshot;
  controller: CaptureController;
  /** True when the player is shown (ready revision with a video file). */
  showPlayer: boolean;
  onTogglePlay: () => void;
  onSeek: (ms: number) => void;
  onTalkToggle: () => void;
  /** The thumbnail row: switch video and start at 0:00 (handoff 20). */
  onPickVideo: (candidateId: string) => void;
}

export function PhoneSheet({
  model,
  recording,
  snapshot,
  controller,
  showPlayer,
  onTogglePlay,
  onSeek,
  onTalkToggle,
  onPickVideo,
}: PhoneSheetProps) {
  const { revision, timeMs, activeScene, sheetExpanded: expanded } = model;
  const sheetRef = useRef<HTMLElement | null>(null);
  const innerRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<DragState | null>(null);
  const suppressClickRef = useRef(false);
  const [dragPx, setDragPx] = useState<number | null>(null);
  const [smallPx, setSmallPx] = useState(SHEET_SMALL_MIN_PX);
  const [tallPx, setTallPx] = useState(() =>
    typeof window === 'undefined' ? 506 : Math.round(window.innerHeight * SHEET_TALL_RATIO),
  );
  const [reducedMotion, setReducedMotion] = useState(false);

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const query = window.matchMedia('(prefers-reduced-motion: reduce)');
    const update = (): void => setReducedMotion(query.matches);
    update();
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);

  /* The tall position follows the viewport (phone rotation, resize). */
  useEffect(() => {
    const onResize = (): void => setTallPx(Math.round(window.innerHeight * SHEET_TALL_RATIO));
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  /* The small snap position is the content's natural height (the design's
     "about 240px" is a target, not a cage: the talking row and status
     lines must stay visible without scrolling, handoff acceptance). */
  useEffect(() => {
    const inner = innerRef.current;
    const sheet = sheetRef.current;
    if (inner === null || sheet === null || typeof ResizeObserver === 'undefined') return;
    if (expanded) return;
    const observer = new ResizeObserver(() => {
      if (dragRef.current !== null) return;
      const style = getComputedStyle(sheet);
      const padding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
      const natural = inner.offsetHeight + padding;
      const cap = Math.round(window.innerHeight * 0.45);
      setSmallPx((previous) => {
        const next = Math.min(Math.max(Math.round(natural), SHEET_SMALL_MIN_PX), cap);
        return Math.abs(next - previous) > 1 ? next : previous;
      });
    });
    observer.observe(inner);
    return () => observer.disconnect();
  }, [expanded]);

  const currentPx = dragPx ?? (expanded ? tallPx : smallPx);

  const beginDrag = (event: ReactPointerEvent<HTMLElement>): void => {
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    const element = event.currentTarget;
    if (typeof element.setPointerCapture === 'function') {
      try {
        element.setPointerCapture(event.pointerId);
      } catch {
        /* jsdom and some engines refuse capture; the drag still works. */
      }
    }
    const start = dragPx ?? (expanded ? tallPx : smallPx);
    dragRef.current = {
      pointerId: event.pointerId,
      startY: event.clientY,
      startPx: start,
      moved: false,
      lastT: event.timeStamp,
      lastPx: start,
      velocity: 0,
    };
    setDragPx(start);
  };

  const moveDrag = (event: ReactPointerEvent<HTMLElement>): void => {
    const drag = dragRef.current;
    if (drag === null || event.pointerId !== drag.pointerId) return;
    const dy = event.clientY - drag.startY;
    if (Math.abs(dy) > TAP_SLOP_PX) drag.moved = true;
    const next = clampSheetHeight(drag.startPx - dy, smallPx, tallPx);
    const dt = event.timeStamp - drag.lastT;
    if (dt > 0) {
      drag.velocity = drag.velocity * 0.6 + ((next - drag.lastPx) / dt) * 0.4;
    }
    drag.lastT = event.timeStamp;
    drag.lastPx = next;
    setDragPx(next);
  };

  const endDrag = (event: ReactPointerEvent<HTMLElement>): void => {
    const drag = dragRef.current;
    if (drag === null || event.pointerId !== drag.pointerId) return;
    dragRef.current = null;
    setDragPx(null);
    if (!drag.moved) return; /* the click handler toggles on a tap */
    suppressClickRef.current = true;
    const snap = resolveSheetSnap(drag.lastPx, smallPx, tallPx, drag.velocity);
    model.setSheetExpanded(snap === 'tall');
  };

  const handleTap = (): void => {
    if (suppressClickRef.current) {
      suppressClickRef.current = false;
      return;
    }
    model.setSheetExpanded(!expanded);
  };

  /* The talking row (handoff 22): what remarks pin to, with Pause; the
     provisional transcript has no live source yet (transcription runs
     server-side after stop), so nothing fakes one here. */
  const captureState = controller.getSnapshot().state;
  const talkingPaused = captureState === 'paused';
  const toggleCapturePause = (): void => {
    if (talkingPaused) controller.resume();
    else controller.pause();
  };

  const sentLine = snapshot.state === 'sent' ? serverLine(snapshot) : null;
  const hasReply =
    snapshot.serverStatus?.reply !== null && snapshot.serverStatus?.reply !== undefined;

  const sceneIndex =
    revision !== null && activeScene !== null
      ? revision.scenes.findIndex((scene) => scene.id === activeScene.id)
      : -1;

  return (
    <>
      {expanded && showPlayer ? (
        <div className="phone-review__mini" data-testid="phone-mini-controls">
          <ScrubBlock model={model} onSeek={onSeek} />
        </div>
      ) : null}
      <section
        ref={sheetRef}
        className={`phone-sheet${
          dragPx !== null ? ' phone-sheet--dragging' : reducedMotion ? '' : ' phone-sheet--snap'
        }`}
        style={{ height: `${currentPx}px` }}
        aria-label="Controls and context"
        data-sheet={expanded ? 'tall' : 'small'}
      >
        <div className="phone-sheet__inner" ref={innerRef}>
          <button
            type="button"
            className="phone-sheet__handle"
            aria-expanded={expanded}
            aria-label={expanded ? 'Collapse sheet' : 'Pull up sheet'}
            onPointerDown={beginDrag}
            onPointerMove={moveDrag}
            onPointerUp={endDrag}
            onPointerCancel={endDrag}
            onClick={handleTap}
          />
          {expanded ? (
            <div
              className="phone-sheet__header"
              data-testid="phone-sheet-header"
              onPointerDown={beginDrag}
              onPointerMove={moveDrag}
              onPointerUp={endDrag}
              onPointerCancel={endDrag}
            >
              <span className="phone-sheet__title">{model.candidate?.title ?? ''}</span>
              <span className="phone-sheet__scene mono" data-testid="phone-sheet-scene">
                {sceneIndex >= 0 ? `Scene ${sceneIndex + 1} · ` : ''}
                {formatTimecode(timeMs)}
              </span>
            </div>
          ) : null}
          <NewerRevision candidate={model.candidate} watchingNumber={revision?.number ?? null} />
          {recording ? (
            <div className="phone-talking" data-testid="phone-talking">
              <span className="phone-talking__dot" aria-hidden="true" />
              <span className="phone-talking__text" data-testid="phone-talking-note">
                Talking about{' '}
                <strong>
                  {model.candidate?.title ?? ''} rev {revision?.number ?? '–'}
                </strong>{' '}
                · pinned to {formatTimecode(timeMs)}
              </span>
              <button
                type="button"
                className="phone-talking__pause"
                data-testid="phone-talking-pause"
                onClick={toggleCapturePause}
              >
                {talkingPaused ? 'Resume' : 'Pause'}
              </button>
            </div>
          ) : null}
          {!expanded && model.candidates.length > 0 ? (
            <VideoThumbs model={model} onPickVideo={onPickVideo} />
          ) : null}
          {!expanded && showPlayer ? <ScrubBlock model={model} onSeek={onSeek} /> : null}
          {expanded ? (
            <>
              <div className="phone-sheet__chips" role="tablist" aria-label="Panel sections">
                {PANEL_SECTIONS.map((section) => (
                  <button
                    key={section.id}
                    type="button"
                    role="tab"
                    aria-selected={model.panelSection === section.id}
                    className={`panel-chip${
                      model.panelSection === section.id ? ' panel-chip--active' : ''
                    }`}
                    onClick={() => {
                      model.setPanelSection(section.id);
                      if (!expanded) model.setSheetExpanded(true);
                    }}
                  >
                    {section.label}
                  </button>
                ))}
              </div>
              <div className="phone-sheet__body">
                <div
                  className="phone-sheet__content"
                  data-testid={`phone-panel-${model.panelSection}`}
                >
                  {model.panelSection === 'now' ? (
                    <>
                      <div className="panel-block">
                        <span className="section-label">SAYING</span>
                        <p className="phone-sheet__saying">
                          {model.activeLine !== null
                            ? `“${(model.activeLine.written || model.activeLine.spoken).trim()}”`
                            : '—'}
                        </p>
                      </div>
                      {model.activeScene !== null &&
                      sceneFactText(model.activeScene.simplifies) !== '' ? (
                        <div className="panel-block">
                          <span className="section-label">WHERE THE PICTURE SIMPLIFIES</span>
                          <p className="phone-sheet__simplifies text-2">
                            {sceneFactText(model.activeScene.simplifies)}
                          </p>
                        </div>
                      ) : null}
                    </>
                  ) : model.panelSection === 'model' ? (
                    revision !== null ? (
                      <PanelModelBody revision={revision} />
                    ) : null
                  ) : model.panelSection === 'claims' ? (
                    revision !== null ? (
                      <PanelClaimsBody claims={revision.claims} />
                    ) : null
                  ) : model.panelSection === 'script' ? (
                    revision !== null ? (
                      <PanelScriptBody
                        script={revision.script}
                        activeLineId={model.activeLine?.id ?? null}
                      />
                    ) : null
                  ) : (
                    <PanelDirectorBody
                      cards={model.projectQuery.data?.cards ?? []}
                      messages={model.projectQuery.data?.messages ?? []}
                    />
                  )}
                </div>
              </div>
            </>
          ) : null}
          <Transport
            model={model}
            recording={recording}
            snapshot={snapshot}
            showPlayer={showPlayer}
            reducedMotion={reducedMotion}
            onTogglePlay={onTogglePlay}
            onSeek={onSeek}
            onTalkToggle={onTalkToggle}
          />
          {/* The small sheet (screen 20) has no room for this line: it was cut off at 390x844. */}
          {!recording && expanded ? (
            <p className="phone-pin-note muted" data-testid="phone-pin-note">
              Remarks pin to {formatTimecode(timeMs)} and this panel
            </p>
          ) : null}
          {snapshot.state === 'error' && snapshot.error !== null ? (
            <p className="dock__status muted" data-testid="phone-dock-status">
              {snapshot.error}
            </p>
          ) : null}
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
      </section>
    </>
  );
}
