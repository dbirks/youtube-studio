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

import { useQueryClient } from '@tanstack/react-query';
import { type JSX, useCallback, useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { Link, useParams } from 'react-router';
import { isNotFound } from '../../api/client';
import { isLiveState } from '../../capture/states';
import { usePhoneHeaderOverride } from '../../shell/HeaderOverride';
import { ProjectNotFound, RevisionFailure } from '../../ui';
import { useCaptureController } from '../capture/useCaptureController';
import { formatAgo, formatTimecode } from '../home/format';
import { useBodyScreen, useIsPhone, useShellPanelSlot } from '../home/screenHooks';
import { CandidateList } from './CandidateList';
import { recordContext, setCaptureContextApi } from './captureBridge';
import { FeedbackDock } from './FeedbackDock';
import { NewerRevision } from './NewerRevision';
import { PhoneReview } from './PhoneReview';
import { SidePanel } from './SidePanel';
import { useSessionAnchor } from './sessionAnchor';
import { Timeline } from './Timeline';
import { notReadyReason, PANEL_SECTIONS, useReviewModel } from './useReview';
import { useReviewShortcuts } from './useReviewShortcuts';
import { VideoStage } from './VideoStage';
import './review.css';

/** `?key=value` when the value is known, else nothing. */
function withParam(key: string, value: string | null | undefined): string {
  return value ? `?${key}=${encodeURIComponent(value)}` : '';
}

export default function ReviewScreen() {
  const { projectId = '' } = useParams<{ projectId: string }>();
  const model = useReviewModel(projectId);
  const isPhone = useIsPhone();
  const panelSlot = useShellPanelSlot();
  /* A 404 is not the full-screen review page (walk-fixes1): the phone keeps
     its normal header — raised through the override channel — and the
     body-screen marker switches so the review CSS that hides the header on
     the phone does not apply. */
  const projectNotFound = model.projectQuery.isError && isNotFound(model.projectQuery.error);
  useBodyScreen(projectNotFound ? 'review-not-found' : 'review');
  usePhoneHeaderOverride(projectNotFound ? 'Project not found' : null);
  const queryClient = useQueryClient();
  /* The shared capture controller: one instance for the whole page load, so
     leaving this page mid-recording never stops the audio (handoff 4). */
  const { controller, snapshot } = useCaptureController();
  const recording = isLiveState(snapshot.state);
  const videoRef = useRef<HTMLVideoElement>(null);
  const timeRef = useRef(0);
  const revisionIdRef = useRef<string | null>(null);

  /* The review model records context events through captureBridge; register
     the real controller here. Events are only recorded while a session is
     live — the controller refuses context when nothing is recording. */
  useEffect(() => {
    setCaptureContextApi({
      recordContext: (type, payload) => {
        const state = controller.getSnapshot().state;
        if (isLiveState(state)) void controller.recordContext(type, payload);
      },
    });
  }, [controller]);

  useEffect(() => {
    timeRef.current = model.timeMs;
  }, [model.timeMs]);
  revisionIdRef.current = model.revisionId;

  /* A session that starts after the video was picked used to send only
     playhead events (seen live 2026-12-19): anchor the current candidate,
     revision, scene and panel the moment the session becomes live, and
     again after a reconnect. */
  useSessionAnchor(recording, {
    candidateId: model.candidateId,
    revisionId: model.revisionId,
    sceneId: model.activeScene?.id ?? null,
    panelSection: model.panelSection,
  });

  /* A playhead anchor once a second while recording (handoff requirement 7:
     the director resolves "this part" to revision and time from the events,
     so every remark lands at the playhead that was on screen when it was
     spoken, even across a long monologue without a seek). */
  useEffect(() => {
    if (!recording) return;
    const timer = setInterval(() => {
      const revisionId = revisionIdRef.current;
      if (revisionId === null) return;
      void controller.recordContext('playhead', {
        at_ms: timeRef.current,
        revision_id: revisionId,
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [recording, controller]);

  /* Once the server has the sent recording (finalized, no_speech, or a
     problem), refetch so a new remark pin appears on the timeline at its
     anchored time. serverStatus is only set after a send. */
  const serverStatus = snapshot.serverStatus;
  useEffect(() => {
    if (serverStatus === null) return;
    void queryClient.invalidateQueries({ queryKey: ['project', projectId] });
    const revisionId = revisionIdRef.current;
    if (revisionId !== null) {
      void queryClient.invalidateQueries({ queryKey: ['revision', revisionId] });
    }
  }, [serverStatus, queryClient, projectId]);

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
    const state = controller.getSnapshot().state;
    if (isLiveState(state) || state === 'stopping') {
      void controller.stop();
    } else {
      // A review session: the capture is stored with kind "review" so the
      // director resolves remarks against the context events (capture-api).
      void controller.start(undefined, 'review');
    }
  }, [controller]);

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
    if (isNotFound(model.projectQuery.error)) {
      /* The server answered 404: the project does not exist. Only network
         failures (and server errors) say the server is unreachable
         (ui-review-fit2 item 3). */
      return (
        <div className="review" data-testid="review-not-found">
          <ProjectNotFound hideHeading={isPhone} />
        </div>
      );
    }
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
        controller={controller}
        snapshot={snapshot}
        recording={recording}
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

  const projectTitle = projectData?.project?.title ?? null;
  const videoTitle =
    candidate?.title ||
    (revision?.title && revision.title !== projectTitle ? revision.title : null) ||
    'Review';

  const titleRow = (
    <div className="review__title-row">
      <div className="review__title-copy">
        <h1>{videoTitle}</h1>
        {metaParts.length > 0 ? (
          <span className="review__meta mono" data-testid="revision-meta">
            {metaParts.join(' · ')}
          </span>
        ) : null}
      </div>
      <div className="review__title-actions">
        {/* Every action carries the video being watched: without it, Publish fell back
            to the project's suggested revision and opened another video (seen live). */}
        {actionButton(
          'Compare',
          `/projects/${projectId}/compare${withParam('a', revision?.id)}`,
          false,
        )}
        <Link
          to={`/projects/${projectId}/versions${withParam('candidate', candidate?.id)}`}
          className="btn btn--md btn--secondary"
        >
          Versions
        </Link>
        {actionButton(
          'Narrate',
          `/projects/${projectId}/narrate${withParam('revision', revision?.id)}`,
          false,
        )}
        {actionButton(
          'Publish…',
          `/projects/${projectId}/publish${withParam('revision', revision?.id)}`,
          true,
        )}
      </div>
    </div>
  );

  if (revision === null) {
    /* No finished video yet: one sentence about what is happening and the
       link to the research page. Compare, Narrate and Publish are not shown
       until there is something to compare, narrate or publish; Versions stays
       (browsing history needs no finished video). The old task list here said
       each task twice; the research page now owns "what each task found". */
    const statusLine = projectData?.project?.status_line ?? '';
    return (
      <div className="review" data-testid="review">
        <div className="review__main">
          <div className="review__title-row">
            <div className="review__title-copy">
              <h1>{candidate?.title || 'Review'}</h1>
            </div>
            <div className="review__title-actions">
              <Link to={`/projects/${projectId}/versions`} className="btn btn--md btn--secondary">
                Versions
              </Link>
            </div>
          </div>
          <p className="muted" data-testid="review-no-video">
            {statusLine !== '' ? statusLine : 'The director is working on this project.'}{' '}
            <Link to={`/projects/${projectId}/research`} data-testid="review-research-link">
              See what the director found →
            </Link>
          </p>
        </div>
      </div>
    );
  }

  /* The dock sits outside the scrolling column (desktop): a session state
     like the silence warning grows the dock upward instead of pushing the
     mic below the fold (seen at 1440x900, work/pass/p06.png). */
  const main = (
    <>
      <div className="review__main">
        {titleRow}
        <NewerRevision candidate={candidate} watchingNumber={revision?.number ?? null} />
        {revision.state === 'failed' ? (
          /* One plain sentence first; the raw server text stays behind
             "Show details" (the candidate row is a button: it shows the
             summary only). */
          <p className="review__failure" data-testid="review-failure">
            <RevisionFailure error={revision.error} />
          </p>
        ) : null}
        <div className="review__stage-row">
          <VideoStage
            revision={revision}
            durationMs={durationMs}
            timeMs={model.timeMs}
            playing={model.playing}
            ducking={recording}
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
      </div>
      <FeedbackDock
        candidateTitle={model.candidate?.title ?? null}
        revisionNumber={revision.number}
        timeMs={readyState ? model.timeMs : null}
        sceneTitle={model.activeScene?.title ?? null}
        panelLabel={panelLabel}
        controller={controller}
        snapshot={snapshot}
        recording={recording}
        onTalkToggle={toggleTalk}
      />
    </>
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
