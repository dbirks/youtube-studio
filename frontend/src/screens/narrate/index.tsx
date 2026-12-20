/**
 * Record narration (handoff 05, docs/contracts/app.md "Narration in the
 * owner's voice"). Three columns on desktop: the muted video that follows
 * the voice, the teleprompter (spoken lines dim, the current line large,
 * upcoming lines readable) with Record/Stop, Redo this line and Pause under
 * it, and the takes column with the synthetic voice. Phone: teleprompter
 * first, record controls fixed at the bottom, takes below.
 *
 * Recording reuses the shared capture engine (src/capture) with kind
 * "narration": chunks are stored in IndexedDB as they are spoken, so
 * leaving the page, going offline or reloading never loses a recording.
 * When a recording is sent, the screen posts it as a take for the line it
 * was recorded for (POST .../narration/takes); the server word-checks it
 * and the state appears in plain words. No take is ever overwritten.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router';
import { ApiError, isNetworkFailure, isNotFound } from '../../api/client';
import {
  useBuildNarration,
  useChooseNarrationTake,
  useNarration,
  usePostNarrationTake,
  useProject,
  useRevision,
} from '../../api/queries';
import type { NarrationSegment, RevisionSummary } from '../../api/types';
import { CaptureLiveBanners, CaptureSessionBanners } from '../../capture/states';
import type { CaptureKind } from '../../capture/types';
import { useIsPhone } from '../../shell/Header';
import { ProjectNotFound } from '../../ui';
import {
  formatClock,
  formatWallClock,
  useCaptureController,
} from '../capture/useCaptureController';
import { formatTimecode } from '../home/format';
import { TakesColumn } from './takes';
import { lineStatus } from './words';
import './narrate.css';

/* The server accepts kind "narration" (docs/contracts/capture-api.md,
   backend CAPTURE_KINDS). The capture engine's CaptureKind union predates
   it and this slice may not edit src/capture, so widen through unknown. */
const NARRATION_KIND = 'narration' as unknown as CaptureKind;

/** Which line a recording in flight (or awaiting recovery) is bound to. */
interface TakeIntent {
  revisionId: string;
  segmentId: string;
  /** The capture client this recording belongs to, once known. */
  clientId: string | null;
}

const INTENT_KEY = 'studio.narration.intent';

function readIntent(): TakeIntent | null {
  try {
    const raw = window.sessionStorage.getItem(INTENT_KEY);
    if (raw === null) return null;
    const parsed = JSON.parse(raw) as Partial<TakeIntent>;
    if (typeof parsed.revisionId !== 'string' || typeof parsed.segmentId !== 'string') {
      return null;
    }
    return {
      revisionId: parsed.revisionId,
      segmentId: parsed.segmentId,
      clientId: typeof parsed.clientId === 'string' ? parsed.clientId : null,
    };
  } catch {
    return null;
  }
}

function writeIntent(intent: TakeIntent | null): void {
  try {
    if (intent === null) window.sessionStorage.removeItem(INTENT_KEY);
    else window.sessionStorage.setItem(INTENT_KEY, JSON.stringify(intent));
  } catch {
    // Private mode: the in-memory intent still works for this page.
  }
}

function pickRevisionId(
  candidates: {
    latest_ready_revision_id: string | null;
    revisions: { id: string; number: number }[];
  }[],
  suggestedRevisionId: string | null,
): string | null {
  if (suggestedRevisionId !== null) {
    const owner = candidates.find((candidate) =>
      candidate.revisions.some((revision) => revision.id === suggestedRevisionId),
    );
    if (owner) return suggestedRevisionId;
  }
  for (const candidate of candidates) {
    if (candidate.latest_ready_revision_id !== null) {
      return candidate.latest_ready_revision_id;
    }
  }
  return candidates[0]?.revisions[0]?.id ?? null;
}

function errorText(error: unknown): string {
  return error instanceof Error && error.message !== '' ? error.message : 'The request failed.';
}

function isEndpointDown(error: unknown): boolean {
  return error instanceof ApiError && (isNetworkFailure(error) || error.status >= 500);
}

export default function NarrateScreen() {
  const isPhone = useIsPhone();
  const { projectId = '' } = useParams<{ projectId: string }>();
  const [searchParams] = useSearchParams();
  const projectQuery = useProject(projectId);
  const project = projectQuery.data?.project ?? null;

  /* The narration revision: an explicit ?revision= wins, else the project's
     suggested revision, else the newest ready one. */
  const revisionParam = searchParams.get('revision');
  const suggested =
    revisionParam !== null
      ? revisionParam
      : pickRevisionId(projectQuery.data?.candidates ?? [], project?.suggested_revision_id ?? null);
  const revisionQuery = useRevision(suggested);
  const revision = revisionQuery.data ?? null;

  const narrationQuery = useNarration(revision?.id ?? null);
  const narration = narrationQuery.data ?? null;

  const { controller, snapshot } = useCaptureController();
  const postTake = usePostNarrationTake();
  const chooseTake = useChooseNarrationTake();
  const buildNarration = useBuildNarration();

  const [targetIndex, setTargetIndex] = useState<number | null>(null);
  const [intent, setIntentState] = useState<TakeIntent | null>(readIntent);
  const [takeError, setTakeError] = useState<string | null>(null);
  const [chooseError, setChooseError] = useState<string | null>(null);
  const [videoCurrentMs, setVideoCurrentMs] = useState(0);
  const postedServerIds = useRef<Set<string>>(new Set());
  const videoRef = useRef<HTMLVideoElement | null>(null);
  /* The teleprompter scroller, via a callback ref: the screen renders a
     loading state first, so a plain ref would still be null when the
     centring effects run on mount. */
  const [prompterEl, setPrompterElState] = useState<HTMLDivElement | null>(null);
  const setPrompterEl = useCallback((element: HTMLDivElement | null): void => {
    setPrompterElState(element);
  }, []);

  /* The screen fills the page: the shell's empty right panel is hidden. */
  useEffect(() => {
    document.body.dataset.screen = 'narrate';
    return () => {
      delete document.body.dataset.screen;
    };
  }, []);

  const setIntent = useCallback((next: TakeIntent | null): void => {
    setIntentState(next);
    writeIntent(next);
  }, []);

  /* The lines: narration segments when loaded (they carry the takes and the
     chosen take), else the revision script with no takes. */
  const lines: NarrationSegment[] =
    narration?.segments ??
    (revision?.script ?? []).map((line) => ({
      segment_id: line.id,
      text: line.written || line.spoken,
      start_ms: line.start_ms,
      end_ms: line.end_ms,
      takes: [],
      chosen_take_id: null,
    }));

  const firstUngotten = lines.findIndex((line) => line.chosen_take_id === null);
  const derivedTarget = Math.max(0, firstUngotten);
  const isLive =
    snapshot.state === 'recording' ||
    snapshot.state === 'silent_warning' ||
    snapshot.state === 'auto_paused' ||
    snapshot.state === 'paused';
  const recordingSegmentId = isLive ? (intent?.segmentId ?? null) : null;
  const recordingIndex =
    recordingSegmentId !== null
      ? lines.findIndex((line) => line.segment_id === recordingSegmentId)
      : -1;
  const target = recordingIndex >= 0 ? recordingIndex : (targetIndex ?? derivedTarget);
  const targetSegment = lines[target] ?? null;

  /* Keep the current line centred in the teleprompter window (handoff 05): a
     long script must not pack every line and clip the bottom — the line being
     recorded sits in the middle with its neighbours above and below. Runs on
     mount (once the lines load), whenever the target line changes, and on a
     resize of the scroller (window resize, rotation, panel change): without
     the resize pass the line drifts off centre once the window changes size
     (small-ui-left). The target is read through a ref so the observer keeps
     centring the current line. */
  const targetRef = useRef(target);
  targetRef.current = target;

  const centerTargetLine = useCallback(
    (index: number): void => {
      const prompter = prompterEl;
      if (prompter === null) return;
      const current = prompter.querySelectorAll<HTMLElement>('[data-testid="narrate-line"]')[index];
      if (current === undefined) return;
      const prompterRect = prompter.getBoundingClientRect();
      const currentRect = current.getBoundingClientRect();
      const desired =
        prompter.scrollTop +
        (currentRect.top - prompterRect.top) -
        (prompter.clientHeight / 2 - currentRect.height / 2);
      const maxScroll = prompter.scrollHeight - prompter.clientHeight;
      /* Never smooth-scroll: the re-centre (especially the resize pass) must
         land on the line at once, whatever the stylesheet says. */
      const previousBehavior = prompter.style.scrollBehavior;
      prompter.style.scrollBehavior = 'auto';
      prompter.scrollTop = Math.max(0, Math.min(desired, maxScroll));
      prompter.style.scrollBehavior = previousBehavior;
    },
    [prompterEl],
  );

  useEffect(() => {
    if (lines.length === 0) return;
    centerTargetLine(target);
  }, [target, lines.length, centerTargetLine]);

  /* Re-centre after the scroller changes size (small-ui-left item 1). The
     observer fires once when it starts observing — that first call simply
     re-centres on the same position. Environments without ResizeObserver
     (some unit-test runtimes) keep the mount/target centring only. */
  useEffect(() => {
    if (prompterEl === null || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(() => centerTargetLine(targetRef.current));
    observer.observe(prompterEl);
    return () => observer.disconnect();
  }, [prompterEl, centerTargetLine]);

  /* A finished recording posts itself as the take for its line. The intent
     lives in sessionStorage, so a reload (or an offline stop whose upload
     finishes after a recovery send) still binds the take to the line. */
  useEffect(() => {
    if (intent === null || revision === null || intent.revisionId !== revision.id) return;
    if (snapshot.state === 'nothing_heard') {
      setIntent(null);
      return;
    }
    if (snapshot.state !== 'sent') return;
    const serverId = controller.currentServerId();
    if (serverId === null || postedServerIds.current.has(serverId)) return;
    postedServerIds.current.add(serverId);
    const segmentId = intent.segmentId;
    postTake.mutate(
      { revisionId: intent.revisionId, captureId: serverId, segmentId },
      {
        onSuccess: () => {
          setIntent(null);
          setTakeError(null);
        },
        onError: (error) => {
          postedServerIds.current.delete(serverId);
          setTakeError(
            `The recording is safe on the server, but the take could not be attached to the line: ${errorText(error)}`,
          );
        },
      },
    );
  }, [snapshot.state, intent, revision, controller, setIntent, postTake]);

  const startRecording = useCallback((): void => {
    if (revision === null || targetSegment === null) return;
    setTakeError(null);
    setIntent({ revisionId: revision.id, segmentId: targetSegment.segment_id, clientId: null });
    /* The video follows the voice: show the line being recorded. */
    const video = videoRef.current;
    if (video !== null) {
      try {
        video.currentTime = targetSegment.start_ms / 1000;
      } catch {
        // Metadata not loaded yet; the seek is cosmetic.
      }
    }
    void controller
      .start(undefined, NARRATION_KIND)
      .catch(() => undefined)
      .then(() => {
        const current = controller.getSnapshot();
        if (current.state === 'error' && controller.currentClientId() === null) {
          // The microphone itself failed; nothing was recorded.
          setIntent(null);
          return;
        }
        const clientId = controller.currentClientId();
        if (clientId !== null) {
          setIntentState((existing) => {
            const next = existing === null ? null : { ...existing, clientId };
            writeIntent(next);
            return next;
          });
        }
      });
  }, [revision, targetSegment, controller, setIntent]);

  const stopRecording = useCallback((): void => {
    void controller.stop().catch(() => undefined);
  }, [controller]);

  const togglePause = useCallback((): void => {
    if (snapshot.state === 'paused') controller.resume();
    else controller.pause();
  }, [controller, snapshot.state]);

  const chooseForTarget = useCallback(
    (takeId: string | null): void => {
      if (revision === null || targetSegment === null) return;
      setChooseError(null);
      chooseTake.mutate(
        { revisionId: revision.id, segmentId: targetSegment.segment_id, takeId },
        { onError: (error) => setChooseError(errorText(error)) },
      );
    },
    [revision, targetSegment, chooseTake],
  );

  if (projectQuery.isPending || (suggested !== null && revisionQuery.isPending)) {
    return (
      <div className="narrate" data-testid="narrate-loading">
        <p className="muted">Loading…</p>
      </div>
    );
  }
  const revisionNotFound = isNotFound(revisionQuery.error);
  if (projectQuery.isError && isNotFound(projectQuery.error)) {
    // The server answered 404: the project does not exist (ui-screens-fit
    // item 5). Only network failures say the server is unreachable.
    return (
      <div className="narrate" data-testid="narrate-not-found">
        <ProjectNotFound />
      </div>
    );
  }
  if (projectQuery.isError || (revisionQuery.isError && !revisionNotFound)) {
    const retryTarget = projectQuery.isError ? projectQuery : revisionQuery;
    const down = projectQuery.isError
      ? isEndpointDown(projectQuery.error)
      : isEndpointDown(revisionQuery.error);
    return (
      <div className="narrate" data-testid="narrate-error">
        {!isPhone ? <h1>Record narration</h1> : null}
        <p className="muted">
          {down
            ? "Can't reach the studio server. Your script and takes are safe; this page loads again when the server is back."
            : 'This page failed to load. Try again.'}
        </p>
        <div className="narrate__controls">
          <button
            type="button"
            className="btn btn--md btn--secondary"
            onClick={() => void retryTarget.refetch()}
          >
            Try again
          </button>
          {!isPhone ? (
            <Link className="btn btn--md btn--quiet" to={`/projects/${projectId}/review`}>
              Back to Review
            </Link>
          ) : null}
        </div>
      </div>
    );
  }
  if (revision === null) {
    return (
      <div className="narrate" data-testid="narrate-empty">
        {!isPhone ? <h1>Record narration</h1> : null}
        <p className="muted">
          No revision to narrate yet. The director writes the script first; then the teleprompter
          and the takes live here.
        </p>
        {!isPhone ? (
          <Link className="btn btn--md btn--secondary" to="/">
            Back to Home
          </Link>
        ) : null}
      </div>
    );
  }

  const totalLines = lines.length;
  const missingLines = narration?.missing ?? totalLines;
  const nothingChosen = narration === null || missingLines === totalLines;
  const builtRevision: RevisionSummary | null = buildNarration.data ?? null;
  const durationMs = revision.duration_ms ?? 0;
  /* The subtitle names the video (its candidate), not the project: older
     revision rows carry the project title as their own (ui-screens-fit
     item 4). A revision title that is just the project's title yields to
     the candidate's, as on the publish page. */
  const candidate =
    projectQuery.data?.candidates.find((item) => item.id === revision.candidate_id) ?? null;
  const projectTitle = projectQuery.data?.project.title ?? '';
  const videoTitle =
    revision.title !== '' && revision.title !== projectTitle
      ? revision.title
      : (candidate?.title ?? revision.title);

  return (
    <div className="narrate" data-testid="narrate">
      <div className="narrate__head">
        {!isPhone ? (
          <Link to={`/projects/${projectId}/review`} className="narrate__back">
            ← Review
          </Link>
        ) : null}
        {!isPhone ? <h1>Record narration</h1> : null}
        <span className="mono narrate__meta">
          {videoTitle} · rev {revision.number}
          {durationMs > 0 ? ` · ${formatTimecode(durationMs)}` : ''}
        </span>
      </div>

      <div className="narrate__grid">
        <div className="narrate__video-col">
          <div className="narrate__video-box">
            {revision.state === 'ready' ? (
              <video
                ref={videoRef}
                src={revision.video_url ?? undefined}
                poster={revision.poster_url || undefined}
                muted
                playsInline
                preload="metadata"
                data-testid="narrate-video"
                onTimeUpdate={(event) =>
                  setVideoCurrentMs(Math.round(event.currentTarget.currentTime * 1000))
                }
              />
            ) : (
              <span className="mono">{revision.state}</span>
            )}
            <span className="narrate__muted-chip">video muted</span>
          </div>
          <span className="narrate__video-time mono" data-testid="narrate-video-time">
            {formatTimecode(videoCurrentMs)} / {formatTimecode(durationMs)} · follows your voice
          </span>
        </div>

        <div className="narrate__prompter-col">
          <span className="section-label">TELEPROMPTER</span>
          <div className="narrate__prompter" data-testid="narrate-prompter" ref={setPrompterEl}>
            {lines.map((line, index) => {
              const isTarget = index === target;
              const spoken = line.chosen_take_id !== null || line.takes.length > 0;
              const state = isTarget ? 'current' : spoken ? 'done' : 'upcoming';
              return (
                <button
                  key={line.segment_id}
                  type="button"
                  className="narrate__line"
                  data-testid="narrate-line"
                  data-state={state}
                  data-chosen={line.chosen_take_id !== null ? 'true' : 'false'}
                  disabled={isLive}
                  onClick={() => setTargetIndex(index)}
                >
                  <span className="narrate__line-time mono">{formatTimecode(line.start_ms)}</span>
                  <span className="narrate__line-text">{line.text}</span>
                  <span className="narrate__line-status" data-testid="narrate-line-status">
                    {lineStatus(line, line.segment_id === recordingSegmentId)}
                  </span>
                </button>
              );
            })}
          </div>
          <p className="narrate__explain muted" data-testid="narrate-explain">
            When you stop, I compare what you said with the script, then re-time the visuals and
            captions to your voice. No take is overwritten.
          </p>
          <div className="narrate__controls" data-testid="narrate-controls">
            {isLive || snapshot.state === 'stopping' ? (
              <button
                type="button"
                className="btn btn--md narrate__stop"
                data-testid="narrate-stop"
                disabled={snapshot.state === 'stopping' || snapshot.busy}
                onClick={stopRecording}
              >
                {snapshot.state === 'stopping' ? 'Stopping…' : 'Stop'}
              </button>
            ) : (
              <button
                type="button"
                className="btn btn--md btn--primary"
                data-testid="narrate-record"
                disabled={totalLines === 0 || snapshot.busy}
                onClick={startRecording}
              >
                Record this line
              </button>
            )}
            {isLive ? (
              <span className="narrate__elapsed mono" data-testid="narrate-elapsed">
                {formatClock(snapshot.elapsedMs)}
              </span>
            ) : null}
            <button
              type="button"
              className="btn btn--md btn--secondary"
              data-testid="narrate-redo"
              disabled={
                isLive || snapshot.state === 'stopping' || (targetSegment?.takes.length ?? 0) === 0
              }
              title={
                (targetSegment?.takes.length ?? 0) === 0 && !isLive
                  ? 'This line has no take yet — press Record this line.'
                  : undefined
              }
              onClick={startRecording}
            >
              Redo this line
            </button>
            <button
              type="button"
              className="btn btn--md btn--secondary"
              data-testid="narrate-pause"
              disabled={!isLive}
              onClick={togglePause}
            >
              {snapshot.state === 'paused' ? 'Resume' : 'Pause'}
            </button>
          </div>

          <CaptureSessionBanners controller={controller} snapshot={snapshot} />
          <CaptureLiveBanners controller={controller} snapshot={snapshot} />
          {snapshot.state === 'nothing_heard' ? (
            <p className="narrate__note" data-testid="narrate-nothing-heard">
              Nothing was heard in that recording, so there is no take. Record the line again, a
              little closer to the mic.
            </p>
          ) : null}
          {takeError !== null ? (
            <div className="banner banner--warn" role="alert" data-testid="narrate-take-error">
              <div className="banner__title">The take could not be attached</div>
              <div className="banner__body">{takeError}</div>
            </div>
          ) : null}
          {snapshot.recovery.length > 0 ? (
            <div className="narrate__recovery" data-testid="narrate-recovery">
              <span className="banner__title">A recording that never reached the server</span>
              {snapshot.recovery.map((offer) => (
                <div key={offer.clientId} className="narrate__recovery-row">
                  <span className="muted">
                    Started {formatWallClock(offer.startedAt)} · {formatClock(offer.savedThroughMs)}{' '}
                    saved
                  </span>
                  <button
                    type="button"
                    className="btn btn--sm btn--primary"
                    data-testid="narrate-recovery-send"
                    disabled={snapshot.busy}
                    onClick={() => void controller.sendRecovery(offer)}
                  >
                    Send it
                  </button>
                  <button
                    type="button"
                    className="btn btn--sm btn--secondary"
                    data-testid="narrate-recovery-discard"
                    disabled={snapshot.busy}
                    onClick={() => void controller.discardRecovery(offer)}
                  >
                    Discard
                  </button>
                </div>
              ))}
            </div>
          ) : null}
        </div>

        <aside className="narrate__takes-col">
          <span className="section-label">TAKES</span>
          <TakesColumn
            segment={targetSegment}
            linePosition={target + 1}
            totalLines={totalLines}
            recordingHere={
              isLive && targetSegment !== null && targetSegment.segment_id === recordingSegmentId
            }
            voice={revision.voice}
            revisionNumber={revision.number}
            syntheticSrc={revision.video_url ?? ''}
            syntheticEnabled={revision.state === 'ready'}
            onChoose={chooseForTarget}
            choosing={chooseTake.isPending}
            chooseError={chooseError}
          />
          <div className="narrate__build">
            <p className="narrate__build-count muted" data-testid="narrate-build-count">
              {totalLines === 0
                ? 'No script lines yet.'
                : nothingChosen
                  ? `All ${totalLines} lines stay synthetic.`
                  : `${missingLines} of ${totalLines} lines stay synthetic.`}
            </p>
            <button
              type="button"
              className="btn btn--md btn--primary"
              data-testid="narrate-build"
              disabled={nothingChosen || buildNarration.isPending}
              onClick={() => buildNarration.mutate(revision.id)}
            >
              {buildNarration.isPending ? 'Queueing…' : 'Make a version with my voice'}
            </button>
            {nothingChosen ? (
              <span className="narrate__build-reason" data-testid="narrate-build-reason">
                Nothing is chosen yet — choose a take for at least one line first; every line would
                stay synthetic.
              </span>
            ) : null}
            {builtRevision !== null ? (
              <span className="narrate__build-done" data-testid="narrate-build-done">
                A new version (rev {builtRevision.number}) is being made with your voice.{' '}
                <Link to={`/projects/${projectId}/review?revision=${builtRevision.id}`}>
                  Open rev {builtRevision.number}
                </Link>
              </span>
            ) : null}
            {buildNarration.isError ? (
              <span role="alert" data-testid="narrate-build-error">
                {errorText(buildNarration.error)}
              </span>
            ) : null}
          </div>
        </aside>
      </div>
    </div>
  );
}
