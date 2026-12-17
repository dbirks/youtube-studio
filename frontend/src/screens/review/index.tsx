/**
 * Review screen (handoff 02, canvas R2-review.dc.html): title row, the video
 * stage with candidate list, the timeline strip on the shared time scale,
 * the feedback dock, and the side panel (Now · Model · Claims · Script ·
 * Director) portalled into the shell's panel slot. On the phone it becomes
 * the full-screen layout of handoff 14.
 *
 * Default revision: the project's suggested revision, else the latest ready
 * one. Keyboard: ← → candidates, Space play/pause, J/L seek ±5 s, M talk,
 * Esc closes the sheet/remark.
 */

import { type JSX, useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, useNavigate, useParams } from 'react-router';
import { formatAgo, formatTimecode } from '../home/format';
import { useBodyScreen, useIsPhone, useShellPanelSlot } from '../home/screenHooks';
import { CandidateList } from './CandidateList';
import { getCaptureSession, recordContext } from './captureBridge';
import { FeedbackDock } from './FeedbackDock';
import { PhoneReview } from './PhoneReview';
import { SidePanel } from './SidePanel';
import { Timeline } from './Timeline';
import { notReadyReason, PANEL_SECTIONS, useReviewModel } from './useReview';
import { useReviewShortcuts } from './useReviewShortcuts';
import { VideoStage } from './VideoStage';
import './review.css';

export default function ReviewScreen() {
  const { projectId = '' } = useParams<{ projectId: string }>();
  const model = useReviewModel(projectId);
  const isPhone = useIsPhone();
  const panelSlot = useShellPanelSlot();
  useBodyScreen('review');
  const navigate = useNavigate();
  const videoRef = useRef<HTMLVideoElement>(null);
  const [talking, setTalking] = useState(false);
  const timeRef = useRef(0);
  const revisionIdRef = useRef<string | null>(null);

  useEffect(() => {
    timeRef.current = model.timeMs;
  }, [model.timeMs]);
  revisionIdRef.current = model.revisionId;

  const handleTimeChange = useCallback(
    (ms: number, reason: 'frame' | 'seek'): void => {
      model.setTimeMs(ms);
      if (reason === 'seek') {
        recordContext('seek', {
          at_ms: ms,
          ...(revisionIdRef.current !== null ? { revision_id: revisionIdRef.current } : {}),
        });
      }
    },
    [model.setTimeMs],
  );

  const handlePlayStateChange = useCallback(
    (playing: boolean): void => {
      model.setPlaying(playing);
      recordContext(playing ? 'play' : 'pause', {
        at_ms: timeRef.current,
        ...(revisionIdRef.current !== null ? { revision_id: revisionIdRef.current } : {}),
      });
    },
    [model.setPlaying],
  );

  const togglePlay = useCallback((): void => {
    const video = videoRef.current;
    if (video === null) return;
    if (video.paused) {
      void video.play().catch(() => {});
    } else {
      video.pause();
    }
  }, []);

  const seekToMs = useCallback(
    (ms: number): void => {
      const clamped = Math.min(Math.max(0, ms), Math.max(0, model.durationMs));
      const video = videoRef.current;
      if (video !== null) video.currentTime = clamped / 1000;
      handleTimeChange(clamped, 'seek');
    },
    [handleTimeChange, model.durationMs],
  );

  const toggleTalk = useCallback((): void => {
    const session = getCaptureSession();
    if (session !== null) {
      setTalking((was) => {
        if (was) session.stop();
        else session.start();
        return !was;
      });
    } else {
      // The capture slice is not registered yet: open the capture screen.
      navigate('/capture');
    }
  }, [navigate]);

  useReviewShortcuts({
    onNeighbor: model.selectNeighbor,
    onTogglePlay: togglePlay,
    onSeek: (delta) => seekToMs(timeRef.current + delta),
    onToggleTalk: toggleTalk,
    onEscape: () => {
      model.setOpenRemarkId(null);
      model.setSheetExpanded(false);
    },
  });

  if (model.projectQuery.isPending) {
    return (
      <div className="review" data-testid="review-loading">
        <p className="muted">Loading…</p>
      </div>
    );
  }

  if (model.projectQuery.isError) {
    return (
      <div className="review" data-testid="review-error">
        <h1>Review</h1>
        <p className="muted review__error-text">
          Can't reach the studio server. Your remarks and revisions are safe; this page loads again
          when the server is back.
        </p>
        <button
          type="button"
          className="btn btn--md btn--secondary"
          onClick={() => void model.projectQuery.refetch()}
        >
          Retry
        </button>
      </div>
    );
  }

  const { revision, candidate, durationMs } = model;
  const projectData = model.projectQuery.data;

  /* A revision that is not ready cannot be published, compared or narrated
     (visual review 7); the short reason rides on the disabled button's title.
     Versions stays enabled: browsing history needs no finished video. */
  const readyState = revision?.state === 'ready';
  const notReady = notReadyReason(revision?.state ?? null);
  const actionButton = (label: string, to: string, primary: boolean): JSX.Element =>
    readyState ? (
      <Link
        key={label}
        to={to}
        className={`btn btn--md ${primary ? 'btn--primary' : 'btn--secondary'}`}
      >
        {label}
      </Link>
    ) : (
      <button
        key={label}
        type="button"
        className={`btn btn--md ${primary ? 'btn--primary' : 'btn--secondary'}`}
        disabled
        title={notReady}
      >
        {label}
      </button>
    );

  if (isPhone) {
    return (
      <PhoneReview
        model={model}
        videoRef={videoRef}
        onTimeChange={handleTimeChange}
        onPlayStateChange={handlePlayStateChange}
        onTogglePlay={togglePlay}
        talking={talking}
        onTalkToggle={toggleTalk}
      />
    );
  }

  const isLatest =
    revision !== null && candidate !== null && revision.id === candidate.latest_ready_revision_id;
  const panelLabel =
    PANEL_SECTIONS.find((section) => section.id === model.panelSection)?.label ?? 'Now';
  const sceneIndex =
    revision !== null && model.activeScene !== null
      ? revision.scenes.findIndex((scene) => scene.id === model.activeScene?.id)
      : -1;

  /* Only the parts that exist: a video that does not exist yet has no
     playhead time, and the meta never ends in a separator (visual review 7). */
  const metaParts = revision !== null ? [`rev ${revision.number}`] : [];
  if (revision !== null) {
    if (revision.state === 'ready') {
      metaParts.push(formatTimecode(durationMs));
      const ago = formatAgo(revision.ready_at);
      if (ago !== null) metaParts.push(`ready ${ago}`);
      if (isLatest) metaParts.push('latest');
    } else if (revision.state === 'failed') {
      metaParts.push('failed');
    } else if (revision.progress !== null) {
      metaParts.push(`${revision.state} ${Math.round(revision.progress * 100)}%`);
    } else {
      metaParts.push(revision.state);
    }
  }

  const titleRow = (
    <div className="review__title-row">
      <div className="review__title-copy">
        <h1>{revision?.title ?? candidate?.title ?? 'Review'}</h1>
        {metaParts.length > 0 ? (
          <span className="review__meta mono" data-testid="revision-meta">
            {metaParts.join(' · ')}
          </span>
        ) : null}
      </div>
      <div className="review__title-actions">
        {actionButton('Compare', `/projects/${projectId}/compare`, false)}
        <Link to={`/projects/${projectId}/versions`} className="btn btn--md btn--secondary">
          Versions
        </Link>
        {actionButton('Narrate', `/projects/${projectId}/narrate`, false)}
        {actionButton('Publish…', `/projects/${projectId}/publish`, true)}
      </div>
    </div>
  );

  if (revision === null) {
    return (
      <div className="review" data-testid="review">
        <div className="review__main">
          {titleRow}
          <p className="muted" data-testid="review-empty">
            No candidates yet. The director will show work rows here while the first render runs.
          </p>
          {(projectData?.tasks ?? []).map((task) => (
            <p key={task.id} className="review__task muted">
              {task.title} · {task.detail === '' ? task.state : task.detail}
            </p>
          ))}
        </div>
      </div>
    );
  }

  const main = (
    <div className="review__main">
      {titleRow}
      <div className="review__stage-row">
        <VideoStage
          revision={revision}
          durationMs={durationMs}
          timeMs={model.timeMs}
          playing={model.playing}
          videoRef={videoRef}
          onTimeChange={handleTimeChange}
          onPlayStateChange={handlePlayStateChange}
        />
        <CandidateList
          candidates={model.candidates}
          selectedId={model.candidateId}
          onSelect={model.selectCandidate}
        />
      </div>
      {readyState ? (
        <Timeline
          revision={revision}
          durationMs={durationMs}
          timeMs={model.timeMs}
          activeSceneId={model.activeScene?.id ?? null}
          activeLineId={model.activeLine?.id ?? null}
          openRemarkId={model.openRemarkId}
          onSeek={seekToMs}
          onOpenRemark={model.setOpenRemarkId}
        />
      ) : null}
      <FeedbackDock
        candidateTitle={model.candidate?.title ?? null}
        revisionNumber={revision.number}
        timeMs={readyState ? model.timeMs : null}
        sceneTitle={model.activeScene?.title ?? null}
        panelSection={model.panelSection}
        panelLabel={panelLabel}
        talking={talking}
        onTalkToggle={toggleTalk}
      />
    </div>
  );

  const panel =
    panelSlot !== null
      ? createPortal(
          <SidePanel
            revision={revision}
            messages={projectData?.messages ?? []}
            cards={projectData?.cards ?? []}
            activeScene={model.activeScene}
            activeLine={model.activeLine}
            timeMs={model.timeMs}
            sceneIndex={sceneIndex}
            sceneCount={revision.scenes.length}
            panelSection={model.panelSection}
            onSectionChange={model.setPanelSection}
          />,
          panelSlot,
        )
      : null;

  return (
    <div className="review" data-testid="review">
      {main}
      {panel}
    </div>
  );
}
