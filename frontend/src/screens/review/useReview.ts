/**
 * Review screen model: which candidate and revision are shown, playback
 * state, and the context events the director needs to anchor remarks
 * (handoff "Context while reviewing").
 *
 * Default revision: the project's suggested revision, else the candidate's
 * latest ready one; while a candidate has nothing ready, its newest revision
 * is shown so rendering progress and failures stay visible.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router';
import { useProject, useRevision } from '../../api/queries';
import type {
  Candidate,
  Project,
  Revision,
  RevisionState,
  Scene,
  ScriptLine,
} from '../../api/types';
import { recordContext } from './captureBridge';

export type PanelSection = 'now' | 'model' | 'claims' | 'script' | 'director';

/**
 * Short reason a revision that is not ready cannot be published, compared
 * or narrated (visual review 7); it rides as the disabled button's title.
 */
export function notReadyReason(state: RevisionState | null): string {
  switch (state) {
    case null:
      return 'No revision yet.';
    case 'ready':
      return '';
    case 'failed':
      return 'The render failed; nothing ready to use yet.';
    case 'queued':
      return 'Queued; not ready yet.';
    default:
      return `Still ${state}; not ready yet.`;
  }
}

export const PANEL_SECTIONS: { id: PanelSection; label: string }[] = [
  { id: 'now', label: 'Now' },
  { id: 'model', label: 'Model' },
  { id: 'claims', label: 'Claims' },
  { id: 'script', label: 'Script' },
  { id: 'director', label: 'Director' },
];

function sortCandidates(candidates: Candidate[]): Candidate[] {
  return [...candidates].sort((a, b) => a.position - b.position);
}

function pickDefaultCandidateId(
  candidates: Candidate[],
  suggestedRevisionId: string | null,
): string | null {
  if (suggestedRevisionId !== null) {
    const owner = candidates.find((candidate) =>
      candidate.revisions.some((revision) => revision.id === suggestedRevisionId),
    );
    if (owner) return owner.id;
  }
  // "The default is the latest completed candidate, even while others
  // render" (handoff 02).
  let best: { readyAt: string; candidateId: string } | null = null;
  for (const candidate of candidates) {
    const id = candidate.latest_ready_revision_id;
    if (id === null) continue;
    const revision = candidate.revisions.find((item) => item.id === id);
    const readyAt = revision?.ready_at ?? '';
    if (best === null || readyAt > best.readyAt) best = { readyAt, candidateId: candidate.id };
  }
  return best?.candidateId ?? candidates[0]?.id ?? null;
}

function pickRevisionId(
  candidate: Candidate | null,
  suggestedRevisionId: string | null,
  revisionParam?: string | null,
): string | null {
  if (candidate === null) return null;
  if (
    revisionParam != null &&
    candidate.revisions.some((revision) => revision.id === revisionParam)
  ) {
    return revisionParam;
  }
  if (
    suggestedRevisionId !== null &&
    candidate.revisions.some((revision) => revision.id === suggestedRevisionId)
  ) {
    return suggestedRevisionId;
  }
  if (candidate.latest_ready_revision_id !== null) return candidate.latest_ready_revision_id;
  const newest = [...candidate.revisions].sort((a, b) => b.number - a.number)[0];
  return newest?.id ?? null;
}

export function findScene(scenes: Scene[], timeMs: number): Scene | null {
  let candidate: Scene | null = null;
  for (const scene of scenes) {
    if (timeMs >= scene.start_ms && timeMs < scene.end_ms) return scene;
    if (timeMs >= scene.start_ms) candidate = scene;
  }
  return candidate;
}

export function findScriptLine(script: ScriptLine[], timeMs: number): ScriptLine | null {
  /* The sentence being spoken is the last one that has started: narration is
     continuous, and the short pause between two sentences (the gap between
     their timed spans) belongs to the sentence just spoken until the next
     one starts. A gap therefore never shows "—" mid-video (seen live: 0:40
     of "Why a Lookup Beats a Calculation" fell between two lines and the
     panel showed "—" while the narration moved on). */
  let active: ScriptLine | null = null;
  for (const line of script) {
    if (line.start_ms > timeMs) continue;
    if (active === null || line.start_ms > active.start_ms) active = line;
  }
  if (active !== null) return active;
  // When the first spoken line starts within the first second, keep it active
  // from 0:00 so SAYING doesn't show "—" during the opening breath.
  const first = script[0];
  if (first !== undefined && timeMs >= 0 && timeMs < first.start_ms && first.start_ms <= 1000) {
    return first;
  }
  return null;
}

export interface ReviewModel {
  projectQuery: ReturnType<typeof useProject>;
  project: Project | null;
  candidates: Candidate[];
  candidate: Candidate | null;
  candidateId: string | null;
  selectCandidate: (id: string) => void;
  selectNeighbor: (delta: number) => void;
  revisionId: string | null;
  revisionQuery: ReturnType<typeof useRevision>;
  revision: Revision | null;
  durationMs: number;
  timeMs: number;
  setTimeMs: (ms: number) => void;
  playing: boolean;
  setPlaying: (playing: boolean) => void;
  panelSection: PanelSection;
  setPanelSection: (section: PanelSection) => void;
  sheetExpanded: boolean;
  setSheetExpanded: (expanded: boolean) => void;
  openRemarkId: string | null;
  setOpenRemarkId: (id: string | null) => void;
  activeScene: Scene | null;
  activeLine: ScriptLine | null;
}

export function useReviewModel(projectId: string): ReviewModel {
  const [searchParams, setSearchParams] = useSearchParams();
  const projectQuery = useProject(projectId);
  const projectData = projectQuery.data;
  const project = projectData?.project ?? null;

  const candidates = useMemo(() => sortCandidates(projectData?.candidates ?? []), [projectData]);

  const defaultCandidateId = useMemo(
    () =>
      candidates.length > 0
        ? pickDefaultCandidateId(candidates, project?.suggested_revision_id ?? null)
        : null,
    [candidates, project],
  );

  const candidateParam = searchParams.get('candidate');
  /* ?revision=<id> opens a specific revision (the guidance evidence chips
     link with it, and a revision whose video file went missing can then be
     opened directly); it wins over the candidate param and the defaults. */
  const revisionParam = searchParams.get('revision');
  const revisionOwner =
    revisionParam !== null
      ? (candidates.find((candidate) =>
          candidate.revisions.some((revision) => revision.id === revisionParam),
        ) ?? null)
      : null;
  const candidateId =
    candidateParam !== null && candidates.some((candidate) => candidate.id === candidateParam)
      ? candidateParam
      : (revisionOwner?.id ?? defaultCandidateId);

  /* Deep link from a Library script hit: ?t=ms opens Review at the match
     time (contract: library hits navigate with ?t=ms). */
  const tParam = searchParams.get('t');
  const seekMs =
    tParam !== null && Number.isFinite(Number.parseInt(tParam, 10))
      ? Math.max(0, Number.parseInt(tParam, 10))
      : null;

  const selectCandidate = useCallback(
    (id: string) => {
      setSearchParams(
        (previous) => {
          const next = new URLSearchParams(previous);
          next.set('candidate', id);
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  const candidate = candidates.find((item) => item.id === candidateId) ?? null;

  const revisionId = useMemo(
    () => pickRevisionId(candidate, project?.suggested_revision_id ?? null, revisionParam),
    [candidate, project, revisionParam],
  );
  const revisionQuery = useRevision(revisionId);
  const revision = revisionQuery.data ?? null;

  const [timeMs, setTimeMs] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [panelSection, setPanelSection] = useState<PanelSection>('now');
  /* The phone sheet starts small (handoff 20, round 5): David expected the
     small sheet with play/pause and the mic by default; it used to start
     expanded and got stuck open. The boolean is the sheet's one bit —
     small (collapsed) vs tall (expanded), exactly two snap positions. */
  const [sheetExpanded, setSheetExpanded] = useState(false);
  const [openRemarkId, setOpenRemarkId] = useState<string | null>(null);

  // biome-ignore lint/correctness/useExhaustiveDependencies: the playhead resets whenever the shown revision changes
  useEffect(() => {
    setTimeMs(0);
    setPlaying(false);
    setOpenRemarkId(null);
  }, [revisionId]);

  /* A ?t=ms deep link wins over the reset above: it runs after it.
     revision.id re-runs it when another revision (with the same ?t) opens. */
  // biome-ignore lint/correctness/useExhaustiveDependencies: revision.id re-applies the deep link on revision change
  useEffect(() => {
    if (seekMs !== null && seekMs > 0) setTimeMs(seekMs);
  }, [seekMs, revisionId]);

  const durationMs = useMemo(() => {
    if (revision === null) return 0;
    if (revision.duration_ms !== null && revision.duration_ms > 0) return revision.duration_ms;
    const ends = [
      ...revision.scenes.map((scene) => scene.end_ms),
      ...revision.script.map((line) => line.end_ms),
      ...revision.cues.map((cue) => cue.end_ms),
    ];
    return ends.length > 0 ? Math.max(...ends) : 0;
  }, [revision]);

  const activeScene = useMemo(
    () => (revision === null ? null : findScene(revision.scenes, timeMs)),
    [revision, timeMs],
  );
  const activeLine = useMemo(() => {
    if (revision === null) return null;
    const match = findScriptLine(revision.script, timeMs);
    if (match !== null) return match;
    if (!playing && timeMs === 0 && revision.script.length > 0) {
      return revision.script[0] ?? null;
    }
    return null;
  }, [revision, timeMs, playing]);

  const selectNeighbor = useCallback(
    (delta: number) => {
      if (candidates.length === 0 || candidateId === null) return;
      const index = candidates.findIndex((item) => item.id === candidateId);
      if (index < 0) return;
      const next = candidates[Math.min(candidates.length - 1, Math.max(0, index + delta))];
      if (next) selectCandidate(next.id);
    },
    [candidates, candidateId, selectCandidate],
  );

  /* Context events: the director anchors remarks to these (capture-api). */
  useEffect(() => {
    if (candidateId !== null && revisionId !== null) {
      recordContext('candidate', { candidate_id: candidateId, revision_id: revisionId });
    }
  }, [candidateId, revisionId]);

  useEffect(() => {
    if (revisionId !== null && candidateId !== null) {
      recordContext('revision', { revision_id: revisionId, candidate_id: candidateId });
    }
  }, [revisionId, candidateId]);

  const sceneId = activeScene?.id ?? null;
  const revisionIdForScene = revision?.id ?? null;
  useEffect(() => {
    if (sceneId !== null && revisionIdForScene !== null) {
      recordContext('scene', { scene_id: sceneId, revision_id: revisionIdForScene });
    }
  }, [sceneId, revisionIdForScene]);

  useEffect(() => {
    recordContext('panel', {
      section: panelSection,
      ...(revisionId ? { revision_id: revisionId } : {}),
    });
  }, [panelSection, revisionId]);

  return {
    projectQuery,
    project,
    candidates,
    candidate,
    candidateId,
    selectCandidate,
    selectNeighbor,
    revisionId,
    revisionQuery,
    revision,
    durationMs,
    timeMs,
    setTimeMs,
    playing,
    setPlaying,
    panelSection,
    setPanelSection,
    sheetExpanded,
    setSheetExpanded,
    openRemarkId,
    setOpenRemarkId,
    activeScene,
    activeLine,
  };
}
