/**
 * Compare screen (handoff 03, canvas R2-compare.dc.html).
 *
 * Two pickers over every ready revision of the project; both videos play,
 * pause and seek together (useCompareSync). "Sync by scene" lines up scene
 * starts by order, otherwise playback syncs by time. Exactly one video has
 * sound and it is clear which. One line with each mental model. Combine
 * (visuals from, explanation and script from) posts /combine and shows the
 * new revision as a working row; the two originals are never changed.
 * Fewer than two ready revisions: say so and link to Review.
 */

import { useQueryClient } from '@tanstack/react-query';
import {
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { Link, useParams, useSearchParams } from 'react-router';
import { ApiError, isNetworkFailure, isNotFound } from '../../api/client';
import { useProject, useRevision, useRevisionRetry, useRevisionStop } from '../../api/queries';
import type { Candidate, Revision, RevisionSummary } from '../../api/types';
import { CaptureStateBanners, isLiveState } from '../../capture/states';
import { useIsPhone } from '../../shell/Header';
import { Button, Card, ProgressBar, ProjectNotFound, SectionLabel } from '../../ui';
import { formatClock, useCaptureController } from '../capture/useCaptureController';
import { MissingVideo } from '../review/MissingVideo';
import { isStoppableRevision, isStoppedRevision, STOPPED_DETAIL } from '../review/stop';
import { mentalModelOf } from './mental';
import { fitPickerLabel } from './pickerLabel';
import { useCombine } from './queries';
import { useCompareSync } from './useCompareSync';
import './compare.css';

interface ReadyRevision {
  revision: RevisionSummary;
  candidate: Candidate;
}

/** 0:14 / 0:52 — same scale as the review timecodes. */
function formatTimecode(ms: number): string {
  const totalSeconds = Math.max(0, Math.round(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = String(totalSeconds % 60).padStart(2, '0');
  return `${minutes}:${seconds}`;
}

function flattenReadyRevisions(candidates: Candidate[]): ReadyRevision[] {
  const ready: ReadyRevision[] = [];
  for (const candidate of candidates) {
    for (const revision of candidate.revisions) {
      if (revision.state === 'ready') ready.push({ revision, candidate });
    }
  }
  return ready.sort((a, b) => (b.revision.ready_at ?? '').localeCompare(a.revision.ready_at ?? ''));
}

/** "rev 3"; branches get a letter inside their number (as on Versions). */
function revLabel(revision: RevisionSummary, all: RevisionSummary[]): string {
  if (!revision.branch) return `rev ${String(revision.number)}`;
  const siblings = all
    .filter((item) => item.number === revision.number && item.branch)
    .sort((a, b) => (a.ready_at ?? '').localeCompare(b.ready_at ?? ''));
  const index = siblings.findIndex((item) => item.id === revision.id);
  return `rev ${String(revision.number)}${String.fromCharCode(97 + Math.max(0, index))}`;
}

/* A select whose value is wider than the control is clipped mid-token by the
   browser (ui-walk item 10: "Why a Lookup Beats a Calculation · r"). The
   control's own width is measured and the title part gives way to an
   ellipsis (pickerLabel.ts), so " · rev N" always stays whole; the full
   label of the selected option rides on the control's title attribute. */
const PICKER_ARROW_PX = 18;

/** The candidate picker over every ready revision, fitted to its column. */
function CandidatePicker({
  side,
  value,
  readyRevisions,
  allSummaries,
  onChange,
}: {
  side: 'a' | 'b';
  value: string;
  readyRevisions: ReadyRevision[];
  allSummaries: RevisionSummary[];
  onChange: (id: string) => void;
}) {
  const selectRef = useRef<HTMLSelectElement>(null);
  const [availablePx, setAvailablePx] = useState<number | null>(null);

  useLayoutEffect(() => {
    const el = selectRef.current;
    if (el === null) return;
    const measure = (): void => {
      const style = window.getComputedStyle(el);
      const width =
        el.clientWidth -
        parseFloat(style.paddingLeft) -
        parseFloat(style.paddingRight) -
        PICKER_ARROW_PX;
      if (width > 0) setAvailablePx(width);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const labels = useMemo(
    () =>
      readyRevisions.map((item) => {
        const rev = revLabel(item.revision, allSummaries);
        return {
          id: item.revision.id,
          full: `${item.candidate.title} · ${rev}`,
          text: fitPickerLabel(item.candidate.title, rev, availablePx),
        };
      }),
    [readyRevisions, allSummaries, availablePx],
  );
  const selectedFull = labels.find((label) => label.id === value)?.full ?? '';

  return (
    <select
      ref={selectRef}
      id={side === 'a' ? 'compare-picker-a' : 'compare-picker-b'}
      className="compare__picker"
      data-testid={side === 'a' ? 'compare-picker-a' : 'compare-picker-b'}
      value={value}
      title={selectedFull}
      onChange={(event) => onChange(event.target.value)}
    >
      {labels.map((label) => (
        <option key={label.id} value={label.id}>
          {label.text}
        </option>
      ))}
    </select>
  );
}

function isEndpointDown(error: unknown): boolean {
  return error instanceof ApiError && (isNetworkFailure(error) || error.status >= 500);
}

/**
 * The candidate's own one-line mental model (handoff 03, ui-compare-publish2
 * item 1): the first sentence of the treatment's "Mental model:" paragraph,
 * an ellipsis when more follows, the full paragraph on hover and click. The
 * revision's mental_object summary is the shared research paragraph — the
 * same text sits under every candidate of one project — so it is only the
 * last resort (ui-screens-fit item 2).
 */
function mentalModelOfEntry(entry: ReadyRevision | null, loaded: Revision | null) {
  return mentalModelOf(entry?.candidate.idea ?? '', loaded?.mental_object.summary ?? '');
}

/**
 * The one-line mental model under a video: concise by default (first
 * sentence, ellipsis when the paragraph continues), the full paragraph on
 * hover (title) and on click (expand). A short model stays a plain line.
 */
function MentalLine({
  side,
  entry,
  loaded,
}: {
  side: 'a' | 'b';
  entry: ReadyRevision | null;
  loaded: Revision | null;
}) {
  const [expanded, setExpanded] = useState(false);
  const mental = mentalModelOfEntry(entry, loaded);
  const testId = side === 'a' ? 'compare-mental-a' : 'compare-mental-b';
  if (mental.full === '') {
    return <p className="compare__mental" data-testid={testId} />;
  }
  if (!mental.expandable) {
    return (
      <p className="compare__mental" data-testid={testId}>
        {mental.line}
      </p>
    );
  }
  return (
    <button
      type="button"
      className="compare__mental compare__mental--expandable"
      data-testid={testId}
      aria-expanded={expanded}
      title={expanded ? undefined : mental.full}
      onClick={() => setExpanded((previous) => !previous)}
    >
      {expanded ? mental.full : mental.line}
    </button>
  );
}

/**
 * Name the videos in the director's note (same rule as Home's ready card):
 * older picks stored the revision id the pick-first model was told to name;
 * the card reads the video's title instead. Matches the full uuid and its
 * 8-character prefix against the project's revisions, longest first. Only
 * prefixes of at least 8 characters are swapped: a shorter fragment would
 * match inside ordinary words ("first", "word").
 */
function namedSuggestion(suggestion: string, candidates: Candidate[]): string {
  const pairs: [string, string][] = [];
  for (const candidate of candidates) {
    for (const revision of candidate.revisions) {
      pairs.push([revision.id, candidate.title]);
      const short = revision.id.split('-')[0];
      if (short !== undefined && short.length >= 8) pairs.push([short, candidate.title]);
    }
  }
  pairs.sort((a, b) => b[0].length - a[0].length);
  let text = suggestion;
  for (const [token, title] of pairs) {
    text = text.split(token).join(title);
  }
  return text;
}

/**
 * A video without a poster shows as an empty black box until the first
 * frame decodes (handoff review item: show its first frame). With
 * preload="metadata" the browser may decode no frame at all, so nudge the
 * playhead by a few centiseconds, draw the frame to a canvas and show it
 * as an overlay until playback starts. The playhead goes back to 0.
 */
function FirstFrame({
  videoRef,
  playing,
}: {
  videoRef: RefObject<HTMLVideoElement | null>;
  playing: boolean;
}): ReactNode {
  const [frame, setFrame] = useState<string | null>(null);
  useEffect(() => {
    const video = videoRef.current;
    if (video === null || playing) return;
    let cancelled = false;
    const draw = (): void => {
      if (cancelled || video.videoWidth === 0) return;
      const canvas = document.createElement('canvas');
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      const ctx = canvas.getContext('2d');
      if (ctx === null) return;
      ctx.drawImage(video, 0, 0);
      setFrame(canvas.toDataURL('image/jpeg', 0.7));
      if (!video.paused) return;
      video.currentTime = 0;
    };
    if (video.readyState >= 2) {
      draw();
      return;
    }
    const onReady = (): void => {
      video.addEventListener('seeked', draw, { once: true });
      video.currentTime = Math.min(0.05, (video.duration || 0.1) / 2);
    };
    video.addEventListener('loadedmetadata', onReady, { once: true });
    return () => {
      cancelled = true;
      video.removeEventListener('loadedmetadata', onReady);
    };
  }, [videoRef, playing]);
  if (frame === null) return null;
  return (
    <img
      className="compare__first-frame"
      src={frame}
      alt=""
      aria-hidden="true"
      data-testid="compare-first-frame"
    />
  );
}

/** Marks the active screen so this stylesheet can adapt the shell panel. */
function useBodyScreen(name: string): void {
  useEffect(() => {
    document.body.dataset.screen = name;
    return () => {
      delete document.body.dataset.screen;
    };
  }, [name]);
}

export default function CompareScreen() {
  useBodyScreen('compare');
  const isPhone = useIsPhone();
  const { projectId = '' } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const projectQuery = useProject(projectId);
  /* The shared capture controller: the Compare dock records a review session
     pinned to BOTH revisions and both playheads (handoff 03). One instance
     per page load, so leaving mid-recording never loses audio. */
  const { controller, snapshot } = useCaptureController();
  const recording = isLiveState(snapshot.state);
  const readyRevisions = useMemo(
    () => flattenReadyRevisions(projectQuery.data?.candidates ?? []),
    [projectQuery.data],
  );
  const allSummaries = useMemo(
    () => (projectQuery.data?.candidates ?? []).flatMap((candidate) => candidate.revisions),
    [projectQuery.data],
  );

  const pick = (param: string | null, fallback: ReadyRevision | undefined): string | null => {
    if (param !== null && readyRevisions.some((item) => item.revision.id === param)) {
      return param;
    }
    return fallback?.revision.id ?? null;
  };
  /* Open on the newest ready revision and the newest ready revision of a
     different candidate (visual review: comparing one candidate with itself
     says nothing). Explicit ?a=&b= still win. */
  const defaultA = readyRevisions[0];
  const defaultB =
    readyRevisions.find(
      (item) => defaultA !== undefined && item.candidate.id !== defaultA.candidate.id,
    ) ?? readyRevisions[1];
  const aId = pick(searchParams.get('a'), defaultA);
  const bId = pick(searchParams.get('b'), defaultB);
  const entryA = readyRevisions.find((item) => item.revision.id === aId) ?? null;
  const entryB = readyRevisions.find((item) => item.revision.id === bId) ?? null;

  const revisionA = useRevision(aId);
  const revisionB = useRevision(bId);
  const loadedA = revisionA.data ?? null;
  const loadedB = revisionB.data ?? null;
  /* A ready revision can have no video file, and a file can fail to load:
     each side then shows the "video file is missing" notice instead of an
     empty black player (usage review 2026-12). */
  const [erroredA, setErroredA] = useState(false);
  const [erroredB, setErroredB] = useState(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: aId/bId reset the load errors when a side switches revisions
  useEffect(() => {
    setErroredA(false);
    setErroredB(false);
  }, [aId, bId]);
  const sideErrored = (side: 'a' | 'b'): boolean => (side === 'a' ? erroredA : erroredB);
  const markErrored = (side: 'a' | 'b'): void => {
    if (side === 'a') setErroredA(true);
    else setErroredB(true);
  };
  const bothReady = loadedA !== null && loadedB !== null;
  const durationMs = loadedA?.duration_ms ?? 0;
  const sync = useCompareSync(
    loadedA?.scenes ?? null,
    loadedB?.scenes ?? null,
    durationMs,
    bothReady,
  );
  const combine = useCombine(projectId);
  const [combineResult, setCombineResult] = useState<RevisionSummary | null>(null);
  const [combineError, setCombineError] = useState<string | null>(null);
  /* The combined revision is a video being made like any other: the working
     row follows its live record and offers the same quiet Stop. */
  const combinedQuery = useRevision(combineResult?.id ?? null);
  const combinedStop = useRevisionStop();
  const combinedRetry = useRevisionRetry();
  const [combineStopRequested, setCombineStopRequested] = useState(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: combineResult.id resets the stop press for another revision
  useEffect(() => {
    setCombineStopRequested(false);
  }, [combineResult?.id]);
  const working: RevisionSummary | null =
    combineResult === null ? null : (combinedQuery.data ?? combineResult);
  const workingStopping = combinedStop.isPending || combineStopRequested;
  const [visualsId, setVisualsId] = useState<string | null>(null);
  const [scriptId, setScriptId] = useState<string | null>(null);

  /* Context events for the dock session: both revision ids and both
     playheads ride on every event (capture-api "Context events"; the
     director resolves remarks to a revision and time from these). */
  const aIdRef = useRef<string | null>(null);
  const bIdRef = useRef<string | null>(null);
  aIdRef.current = aId;
  bIdRef.current = bId;
  const recordIfLive = useCallback(
    (type: string, payload: Record<string, unknown>): void => {
      if (!isLiveState(controller.getSnapshot().state)) return;
      void controller.recordContext(type as never, payload);
    },
    [controller],
  );
  const bothPlayheads = useCallback((): Record<string, unknown> => {
    const a = sync.aRef.current;
    const b = sync.bRef.current;
    return {
      at_ms: a !== null ? Math.round(a.currentTime * 1000) : sync.timeMs,
      at_ms_b: b !== null ? Math.round(b.currentTime * 1000) : sync.timeMs,
    };
  }, [sync.aRef, sync.bRef, sync.timeMs]);

  useEffect(() => {
    if (!recording || aId === null || bId === null) return;
    recordIfLive('revision', {
      revision_id: aId,
      revision_id_b: bId,
      ...bothPlayheads(),
    });
  }, [recording, aId, bId, recordIfLive, bothPlayheads]);

  useEffect(() => {
    if (!recording) return;
    recordIfLive(sync.playing ? 'play' : 'pause', {
      revision_id: aIdRef.current ?? '',
      revision_id_b: bIdRef.current ?? '',
      ...bothPlayheads(),
    });
  }, [recording, sync.playing, recordIfLive, bothPlayheads]);

  /* A playhead anchor once a second while recording. */
  useEffect(() => {
    if (!recording) return;
    const timer = setInterval(() => {
      recordIfLive('playhead', {
        revision_id: aIdRef.current ?? '',
        revision_id_b: bIdRef.current ?? '',
        ...bothPlayheads(),
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [recording, recordIfLive, bothPlayheads]);

  const toggleTalk = useCallback((): void => {
    const state = controller.getSnapshot().state;
    if (isLiveState(state) || state === 'stopping') {
      void controller.stop();
    } else {
      void controller.start(undefined, 'review');
    }
  }, [controller]);

  /* Duck both videos while recording (the sounding side gets quieter).
     sync.playing re-runs it when playback starts so the duck lands on a
     mounted, playing element. */
  // biome-ignore lint/correctness/useExhaustiveDependencies: sync.playing is a deliberate re-run trigger
  useEffect(() => {
    for (const video of [sync.aRef.current, sync.bRef.current]) {
      if (video !== null) video.volume = recording ? 0.25 : 1;
    }
  }, [recording, sync.aRef, sync.bRef, sync.playing]);

  /* Once the server has a sent recording, refetch so new remarks show. */
  const serverStatus = snapshot.serverStatus;
  const queryClient = useQueryClient();
  useEffect(() => {
    if (serverStatus === null) return;
    void queryClient.invalidateQueries({ queryKey: ['project', projectId] });
    if (aId !== null) void queryClient.invalidateQueries({ queryKey: ['revision', aId] });
    if (bId !== null) void queryClient.invalidateQueries({ queryKey: ['revision', bId] });
  }, [serverStatus, queryClient, projectId, aId, bId]);

  if (projectQuery.isPending) {
    return (
      <div className="compare" data-testid="compare-loading">
        <p className="muted">Loading…</p>
      </div>
    );
  }
  if (projectQuery.isError) {
    if (isNotFound(projectQuery.error)) {
      return (
        <div className="compare" data-testid="compare-not-found">
          <ProjectNotFound />
        </div>
      );
    }
    const down = isEndpointDown(projectQuery.error);
    return (
      <div className="compare" data-testid={down ? 'compare-down' : 'compare-error'}>
        {!isPhone ? <h1>Compare</h1> : null}
        <p className="muted compare__state-text">
          {down
            ? "Can't reach the studio server. Your revisions are safe; this page loads again when the server is back."
            : 'This page failed to load. Try again.'}
        </p>
        <Button onClick={() => void projectQuery.refetch()}>Retry</Button>
      </div>
    );
  }

  if (readyRevisions.length < 2) {
    return (
      <div className="compare" data-testid="compare-few">
        {!isPhone ? <h1>Compare</h1> : null}
        <p className="muted">
          This project has fewer than two finished revisions. Compare needs two.
        </p>
        <Link className="btn btn--md btn--secondary" to={`/projects/${projectId}/review`}>
          Open Review
        </Link>
      </div>
    );
  }

  const setParam = (key: 'a' | 'b', id: string): void => {
    setSearchParams(
      (previous) => {
        const next = new URLSearchParams(previous);
        next.set(key, id);
        return next;
      },
      { replace: true },
    );
  };

  const sceneLabel = (revision: Revision | null): string | null => {
    if (revision === null) return null;
    const shown = revision.scenes.filter((scene) => scene.start_ms <= sync.timeMs);
    if (shown.length === 0) return null;
    const current = shown[shown.length - 1];
    if (current === undefined) return null;
    return `Scene ${String(shown.length)} of ${String(revision.scenes.length)} · ${current.title}`;
  };

  /* The director's comparison note: the pick-first sentence the API carries
     on the project (Home's ready card shows the same one). With no note yet,
     say so plainly instead of hiding the card (ui-compare-publish2). */
  const candidates = projectQuery.data?.candidates ?? [];
  const suggestion = projectQuery.data?.project.suggestion ?? '';
  const directorNote =
    suggestion === ''
      ? 'The director has not written a comparison note for this project yet.'
      : namedSuggestion(suggestion, candidates);

  const submitCombine = (): void => {
    if (aId === null || bId === null) return;
    const visuals = visualsId ?? aId;
    const script = scriptId ?? bId;
    setCombineError(null);
    combine.mutate(
      { visuals_revision_id: visuals, script_revision_id: script },
      {
        onSuccess: (summary) => setCombineResult(summary),
        onError: () =>
          setCombineError("Couldn't start the combined revision. Both originals are unchanged."),
      },
    );
  };

  const column = (
    side: 'a' | 'b',
    entry: ReadyRevision | null,
    loaded: Revision | null,
    videoRef: typeof sync.aRef,
  ) => (
    <div className="compare__column">
      <label
        className="compare__picker-label"
        htmlFor={side === 'a' ? 'compare-picker-a' : 'compare-picker-b'}
      >
        Candidate
        <CandidatePicker
          side={side}
          value={side === 'a' ? (aId ?? '') : (bId ?? '')}
          readyRevisions={readyRevisions}
          allSummaries={allSummaries}
          onChange={(id) => setParam(side, id)}
        />
      </label>
      <div className="compare__video-frame">
        {loaded === null ? (
          <span className="muted compare__video-loading">Loading…</span>
        ) : loaded.video_url === null || loaded.video_url === '' || sideErrored(side) ? (
          <MissingVideo revision={loaded} />
        ) : (
          <>
            <video
              ref={videoRef}
              data-testid={side === 'a' ? 'compare-video-a' : 'compare-video-b'}
              src={loaded.video_url}
              poster={loaded.poster_url || undefined}
              muted={sync.sound !== side}
              playsInline
              preload="metadata"
              onClick={sync.toggle}
              onError={() => markErrored(side)}
            />
            {loaded.poster_url ? null : <FirstFrame videoRef={videoRef} playing={sync.playing} />}
          </>
        )}
      </div>
      <button
        type="button"
        className="btn btn--sm btn--secondary compare__sound"
        data-testid={side === 'a' ? 'compare-sound-a' : 'compare-sound-b'}
        aria-pressed={sync.sound === side}
        onClick={() => sync.setSound(side)}
      >
        {sync.sound === side ? 'Sound on' : 'Muted'}
      </button>
      <MentalLine side={side} entry={entry} loaded={loaded} />
    </div>
  );

  return (
    <div className="compare" data-testid="compare">
      <div className="compare__title-row">
        {!isPhone ? <h1>Compare</h1> : null}
        <span className="mono compare__sync-meta" data-testid="compare-sync-meta">
          playback synced · {formatTimecode(sync.timeMs)}
        </span>
        <span className="compare__spacer" />
        <Button variant="primary" data-testid="compare-toggle" onClick={sync.toggle}>
          {sync.playing ? 'Pause both' : 'Play both'}
        </Button>
        <Button
          aria-pressed={sync.mode === 'scene'}
          data-testid="compare-sync-by-scene"
          onClick={() => sync.setMode(sync.mode === 'scene' ? 'time' : 'scene')}
        >
          Sync by scene
        </Button>
      </div>

      <div className="compare__row">
        {column('a', entryA, loadedA, sync.aRef)}
        {column('b', entryB, loadedB, sync.bRef)}
        <div className="compare__side">
          <Card className="compare__combine">
            <SectionLabel>Combine</SectionLabel>
            <p className="compare__combine-text">
              Take one thing from each and ask for a new revision. Both originals stay as they are.
            </p>
            <label className="compare__picker-label">
              Visuals from
              <select
                className="compare__combine-select"
                data-testid="compare-combine-visuals"
                value={visualsId ?? aId ?? ''}
                onChange={(event) => setVisualsId(event.target.value)}
              >
                {readyRevisions.map((item) => (
                  <option key={item.revision.id} value={item.revision.id}>
                    {item.candidate.title}
                  </option>
                ))}
              </select>
            </label>
            <label className="compare__picker-label">
              Explanation and script from
              <select
                className="compare__combine-select"
                data-testid="compare-combine-script"
                value={scriptId ?? bId ?? ''}
                onChange={(event) => setScriptId(event.target.value)}
              >
                {readyRevisions.map((item) => (
                  <option key={item.revision.id} value={item.revision.id}>
                    {item.candidate.title}
                  </option>
                ))}
              </select>
            </label>
            <Button
              variant="primary"
              data-testid="compare-combine-submit"
              disabled={combine.isPending}
              onClick={submitCombine}
            >
              {combine.isPending ? 'Asking…' : 'Ask for a combined revision'}
            </Button>
            {combineError !== null ? (
              <div className="compare__combine-error" data-testid="compare-combine-error">
                <p>{combineError}</p>
                <Button size="sm" onClick={submitCombine}>
                  Try again
                </Button>
              </div>
            ) : null}
          </Card>
          {/* The director's comparison note (handoff 03): the pick-first
              sentence the API already carries on the project (the same one
              Home's ready card shows as "Watch this first because …"). */}
          <Card className="compare__director" data-testid="compare-director">
            <SectionLabel>Director</SectionLabel>
            <p className="compare__director-text" data-testid="compare-director-text">
              {directorNote}
            </p>
          </Card>
          {working !== null ? (
            <Card className="compare__working" data-testid="compare-combine-working">
              <div className="compare__working-line">
                <span className="compare__working-title">Combined revision</span>
                <span className="compare__working-state">
                  {isStoppedRevision(working)
                    ? 'Stopped'
                    : working.detail === ''
                      ? working.state
                      : working.detail}
                  {working.progress !== null
                    ? ` · ${String(Math.round(working.progress * 100))}%`
                    : ''}
                </span>
              </div>
              <ProgressBar
                value={working.progress === null ? 0 : working.progress * 100}
                label="Combined revision progress"
                indeterminate={working.progress === null}
              />
              {isStoppedRevision(working) ? (
                <p className="compare__working-note" data-testid="compare-combine-stopped">
                  {working.detail !== '' ? working.detail : STOPPED_DETAIL}
                </p>
              ) : (
                <p className="compare__working-note">
                  The two originals are unchanged. This revision appears here when it is ready.
                </p>
              )}
              {isStoppedRevision(working) ? (
                <Button
                  size="sm"
                  data-testid="compare-combine-continue"
                  disabled={combinedRetry.isPending}
                  onClick={() => combinedRetry.mutate(working.id)}
                >
                  {combinedRetry.isPending ? 'Retrying…' : 'Continue'}
                </Button>
              ) : isStoppableRevision(working) ? (
                <Button
                  size="sm"
                  variant="quiet"
                  className="compare__working-stop"
                  data-testid="compare-combine-stop"
                  disabled={workingStopping}
                  onClick={() =>
                    combinedStop.mutate(working.id, {
                      onSuccess: () => setCombineStopRequested(true),
                    })
                  }
                >
                  {workingStopping ? 'Stopping…' : 'Stop'}
                </Button>
              ) : null}
            </Card>
          ) : null}
        </div>
      </div>

      <div className="compare__transport">
        <input
          type="range"
          className="compare__scrubber"
          data-testid="compare-scrubber"
          aria-label="Seek both videos"
          min={0}
          max={Math.max(1, durationMs)}
          step={50}
          value={Math.min(sync.timeMs, durationMs)}
          onChange={(event) => {
            const ms = Number(event.target.value);
            sync.seek(ms);
            recordIfLive('seek', {
              revision_id: aId ?? '',
              revision_id_b: bId ?? '',
              at_ms: ms,
              at_ms_b: ms,
            });
          }}
        />
        <span className="mono compare__timecode" data-testid="compare-timecode">
          {formatTimecode(sync.timeMs)} / {formatTimecode(durationMs)}
        </span>
        {sceneLabel(loadedA) !== null ? (
          <span className="mono compare__scene" data-testid="compare-scene">
            {sceneLabel(loadedA)}
          </span>
        ) : null}
      </div>

      <div className="compare__dock dock" data-testid="compare-dock" data-state={snapshot.state}>
        <button
          type="button"
          className={`mic dock__mic${recording ? ' mic--recording' : ''}`}
          aria-label={recording ? 'Stop the review session' : 'Start a review session'}
          data-testid="compare-dock-mic"
          onClick={toggleTalk}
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
        <div className="dock__copy">
          <div className="dock__title-row">
            <span className="dock__title">
              {recording ? 'Recording your remarks' : 'Talk while you watch'}
            </span>
            {recording ? (
              <span className="dock__recording-time mono" data-testid="compare-dock-elapsed">
                {formatClock(snapshot.elapsedMs)}
              </span>
            ) : null}
            {recording && snapshot.micOk ? (
              <span className="dock__mic-ok" data-testid="compare-mic-ok">
                mic OK
              </span>
            ) : null}
          </div>
          <div className="dock__chips mono" data-testid="compare-dock-chips">
            {entryA !== null && entryB !== null ? (
              <span className="dock__chip">
                {entryA.candidate.title} {revLabel(entryA.revision, allSummaries)} vs{' '}
                {entryB.candidate.title} {revLabel(entryB.revision, allSummaries)}
              </span>
            ) : null}
            <span className="dock__chip">{formatTimecode(sync.timeMs)}</span>
            {sceneLabel(loadedA) !== null ? (
              <span className="dock__chip">{sceneLabel(loadedA)}</span>
            ) : null}
            {recording ? (
              <span className="dock__chip" data-testid="compare-dock-saved">
                saved through {formatClock(snapshot.savedThroughMs)}
              </span>
            ) : null}
          </div>
          {snapshot.state === 'nothing_heard' ? (
            <p className="dock__status muted" data-testid="compare-dock-status">
              Nothing was heard, so nothing was sent.
            </p>
          ) : null}
          {snapshot.state === 'error' && snapshot.error !== null ? (
            <p className="dock__status muted" data-testid="compare-dock-status">
              {snapshot.error}
            </p>
          ) : null}
          {snapshot.state === 'sent' ? (
            <p className="dock__status muted" data-testid="compare-dock-status">
              Sent to the director; remarks appear on the revisions when the server has them.
            </p>
          ) : null}
          <CaptureStateBanners controller={controller} snapshot={snapshot} />
        </div>
      </div>
    </div>
  );
}
