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

import { useEffect, useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router';
import { ApiError } from '../../api/client';
import { useProject, useRevision } from '../../api/queries';
import type { Candidate, Revision, RevisionSummary } from '../../api/types';
import { Button, Card, ProgressBar, SectionLabel } from '../../ui';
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

function isEndpointDown(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === 'network_error' || error.status === 0 || error.status >= 500)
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
  const { projectId = '' } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const projectQuery = useProject(projectId);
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
  const [visualsId, setVisualsId] = useState<string | null>(null);
  const [scriptId, setScriptId] = useState<string | null>(null);

  if (projectQuery.isPending) {
    return (
      <div className="compare" data-testid="compare-loading">
        <p className="muted">Loading…</p>
      </div>
    );
  }
  if (projectQuery.isError) {
    const down = isEndpointDown(projectQuery.error);
    return (
      <div className="compare" data-testid={down ? 'compare-down' : 'compare-error'}>
        <h1>Compare</h1>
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
        <h1>Compare</h1>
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
      <label className="compare__picker-label">
        Candidate
        <select
          className="compare__picker"
          data-testid={side === 'a' ? 'compare-picker-a' : 'compare-picker-b'}
          value={side === 'a' ? (aId ?? '') : (bId ?? '')}
          onChange={(event) => setParam(side, event.target.value)}
        >
          {readyRevisions.map((item) => (
            <option key={item.revision.id} value={item.revision.id}>
              {item.candidate.title} · {revLabel(item.revision, allSummaries)}
            </option>
          ))}
        </select>
      </label>
      <div className="compare__video-frame">
        {loaded === null ? (
          <span className="muted compare__video-loading">Loading…</span>
        ) : (
          <video
            ref={videoRef}
            data-testid={side === 'a' ? 'compare-video-a' : 'compare-video-b'}
            src={loaded.video_url}
            poster={loaded.poster_url === '' ? undefined : loaded.poster_url}
            muted={sync.sound !== side}
            playsInline
            preload="metadata"
            onClick={sync.toggle}
          />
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
      <p
        className="compare__mental"
        data-testid={side === 'a' ? 'compare-mental-a' : 'compare-mental-b'}
      >
        {loaded?.mental_object.summary ?? entry?.candidate.idea ?? ''}
      </p>
    </div>
  );

  return (
    <div className="compare" data-testid="compare">
      <div className="compare__title-row">
        <h1>Compare</h1>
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
          {combineResult !== null ? (
            <Card className="compare__working" data-testid="compare-combine-working">
              <div className="compare__working-line">
                <span className="compare__working-title">Combined revision</span>
                <span className="compare__working-state">
                  {combineResult.detail === '' ? combineResult.state : combineResult.detail}
                  {combineResult.progress !== null
                    ? ` · ${String(Math.round(combineResult.progress * 100))}%`
                    : ''}
                </span>
              </div>
              <ProgressBar
                value={combineResult.progress === null ? 0 : combineResult.progress * 100}
                label="Combined revision progress"
                indeterminate={combineResult.progress === null}
              />
              <p className="compare__working-note">
                The two originals are unchanged. This revision appears here when it is ready.
              </p>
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
          onChange={(event) => sync.seek(Number(event.target.value))}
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

      <div className="compare__dock" data-testid="compare-dock">
        {entryA !== null && entryB !== null ? (
          <span className="chip compare__dock-chip">
            {entryA.candidate.title} {revLabel(entryA.revision, allSummaries)} vs{' '}
            {entryB.candidate.title} {revLabel(entryB.revision, allSummaries)}
          </span>
        ) : null}
        <span className="chip compare__dock-chip mono">{formatTimecode(sync.timeMs)}</span>
        <span className="compare__dock-note muted">
          Remarks are made in Review. <Link to={`/projects/${projectId}/review`}>Open Review</Link>
        </span>
      </div>
    </div>
  );
}
