/**
 * The sent view, rebuilt around what really happens (usage review 1).
 *
 * The old view froze on "the transcript appears when the server finishes
 * it" while the pipeline moved on in seconds. This one shows each step as
 * it happens — Saved, Transcribed (with the text), The director answered
 * (with its text and "Open the project" when there is a project) — driven
 * by useSentProgress. Amber is reserved for problems; a normal wait is a
 * plain status. After ~2 minutes without a step changing, the view says
 * what is waiting and that nothing is lost. The recording length is said
 * once.
 */

import { useNavigate } from 'react-router';
import { useCaptureRetry, useShell } from '../../api/queries';
import type { CaptureController } from '../../capture/controller';
import type { AudioProblem, ServerCapture } from '../../capture/types';
import { Button } from '../../ui';
import { formatClock } from './useCaptureController';
import { useSentFollowUp, WAITING_PHASE_LABELS } from './useSentProgress';
import './followup.css';

type ServerStatus = {
  state: ServerCapture['state'];
  audioProblem: AudioProblem | null;
  transcription: ServerCapture['transcription'];
  transcriptionFailure: string | null;
};

/** Amber-worthy problems only (usage review 1: amber is for problems). */
function describeProblem(status: ServerStatus | null): { title: string; body: string } | null {
  if (status === null) return null;
  if (status.audioProblem !== null) {
    const problem = status.audioProblem;
    if (problem.code === 'undecodable') {
      return {
        title: 'None of the recording could be decoded',
        body: 'The raw audio is still kept, but no transcript can be made from it.',
      };
    }
    if (problem.code === 'partial_decode') {
      return {
        title: 'Part of the recording could not be decoded',
        body: 'The server kept everything it could read; some words may be missing from the transcript.',
      };
    }
    if (problem.code === 'duration_mismatch') {
      return {
        title: 'The saved audio is shorter than the recording',
        body: 'Some sound at the edges or in a gap could not be decoded; the rest is kept.',
      };
    }
    return {
      title: 'The server reported a problem with the recording',
      body: problem.message || 'The raw audio is still kept on the server.',
    };
  }
  if (status.state === 'no_speech') {
    return {
      title: 'No speech was heard',
      body: 'The server heard no speech in the recording, so no transcript was made. The raw audio is still kept.',
    };
  }
  if (status.state === 'discarded') {
    return {
      title: 'The recording was discarded',
      body: 'The server discarded this recording, so no transcript will be made.',
    };
  }
  return null;
}

/** Neutral, non-amber status for a normal wait (null when steps cover it). */
function describeNormalStatus(status: ServerStatus | null): string | null {
  if (status === null) return null;
  if (status.state === 'processing') {
    return 'The server is still processing the recording. The transcript appears when it finishes.';
  }
  return null;
}

const STEP_LABELS = {
  waiting: 'Waiting for the server to pick the recording up.',
  queued: 'Queued for transcription.',
  transcribing: 'Transcribing…',
  transcribed: 'Transcribed',
  failed: 'Transcription failed; the note is kept.',
  directorReading: 'The director is reading it.',
  directorAnswered: 'The director answered',
} as const;

function transcriptionStepState(
  progress: ReturnType<typeof useSentFollowUp>['progress'],
  problem: { title: string; body: string } | null,
): 'waiting' | 'queued' | 'running' | 'done' | 'failed' {
  if (problem !== null) return 'failed';
  const owner = progress.owner;
  if (owner === null) return 'waiting';
  const state = owner.transcription?.state;
  if (state === 'done') return 'done';
  if (state === 'failed') return 'failed';
  if (state === 'running') return 'running';
  return 'queued';
}

/** A note may start no research at all (seen live: "No new work is needed"), so the
 * estimate is conditional here: "If this starts research, it usually takes about N minutes." */
export function captureExpectation(text: string): string {
  return text.replace(/^Research usually takes/, 'If this starts research, it usually takes');
}

export function SentFollowUp({
  controller,
  serverStatus,
  durationMs,
}: {
  controller: CaptureController;
  serverStatus: ServerStatus | null;
  durationMs: number;
}) {
  const navigate = useNavigate();
  const serverId = controller.currentServerId();
  const { progress, stalled } = useSentFollowUp(serverId);
  const shell = useShell();
  const retry = useCaptureRetry();
  const expectation = shell.data?.expectation ?? null;
  const problem = describeProblem(serverStatus);
  const normalStatus = problem === null ? describeNormalStatus(serverStatus) : null;
  const transcribedState = transcriptionStepState(progress, problem);
  const transcribeProgress = progress.owner?.transcription?.progress ?? null;
  // A transcription failure (not an audio problem) names its reason and
  // offers the Retry press; the queued step returns while it runs.
  const ownerFailure = progress.owner?.transcription?.failure?.trim() ?? '';
  const showTranscriptionRetry =
    problem === null && transcribedState === 'failed' && serverId !== null;
  const director = progress.director;

  return (
    <div className="capture__result" data-testid="capture-sent">
      <h1>Sent</h1>
      <p className="muted">{formatClock(durationMs)} recorded · saved on the server.</p>

      <ol className="capture__steps" data-testid="capture-steps">
        <li className="capture__step capture__step--done" data-testid="capture-step-saved">
          <span className="capture__step-mark" aria-hidden="true">
            ✓
          </span>
          Saved on the server
        </li>

        <li
          className={`capture__step capture__step--${transcribedState === 'done' ? 'done' : transcribedState === 'failed' ? 'failed' : 'active'}`}
          data-testid="capture-step-transcribed"
          data-state={transcribedState}
        >
          <span className="capture__step-mark" aria-hidden="true">
            {transcribedState === 'done' ? '✓' : transcribedState === 'failed' ? '!' : '·'}
          </span>
          {transcribedState === 'failed' ? (
            <span className="capture__step-failed">
              {problem === null && ownerFailure !== ''
                ? `This voice note could not be processed: ${ownerFailure}`
                : STEP_LABELS.failed}
              {showTranscriptionRetry ? (
                <Button
                  size="sm"
                  variant="secondary"
                  style={{ marginLeft: 8 }}
                  data-testid="capture-retry-transcription"
                  onClick={() => retry.mutate(serverId as string)}
                >
                  Try again
                </Button>
              ) : null}
            </span>
          ) : transcribedState === 'done' ? (
            STEP_LABELS.transcribed
          ) : transcribedState === 'running' ? (
            `${STEP_LABELS.transcribing}${
              transcribeProgress === null ? '' : ` ${Math.round(transcribeProgress * 100)}%`
            }`
          ) : transcribedState === 'queued' ? (
            STEP_LABELS.queued
          ) : (
            STEP_LABELS.waiting
          )}
          {transcribedState === 'done' && progress.transcript !== null ? (
            <span className="capture__step-text" data-testid="capture-transcript-text">
              {progress.transcript}
            </span>
          ) : null}
        </li>

        <li
          className={`capture__step capture__step--${director !== null ? 'done' : 'active'}`}
          data-testid="capture-step-director"
          data-state={director !== null ? 'done' : 'waiting'}
        >
          <span className="capture__step-mark" aria-hidden="true">
            {director !== null ? '✓' : '·'}
          </span>
          {director === null ? (
            <>
              {STEP_LABELS.directorReading}
              {expectation !== null ? (
                <span className="muted" data-testid="capture-expectation">
                  {captureExpectation(expectation)}
                </span>
              ) : null}
            </>
          ) : (
            <>
              {STEP_LABELS.directorAnswered}
              <span className="capture__step-text" data-testid="capture-director-text">
                {director.text}
              </span>
              {director.project_id !== null ? (
                <button
                  type="button"
                  className="btn btn--md btn--primary"
                  data-testid="capture-open-project"
                  onClick={() => navigate(`/projects/${director.project_id}/review`)}
                >
                  Open the project
                </button>
              ) : null}
            </>
          )}
        </li>
      </ol>

      {stalled !== null ? (
        <p className="capture__waiting" data-testid="capture-waiting">
          Still waiting for {WAITING_PHASE_LABELS[stalled]}. Nothing is lost: the recording is saved
          on the server, and this page can be closed.
        </p>
      ) : null}

      {problem !== null ? (
        <div
          className="banner banner--warn capture__server-status"
          role="alert"
          data-testid="capture-server-status"
        >
          <div className="banner__title">{problem.title}</div>
          <div className="banner__body">{problem.body}</div>
        </div>
      ) : normalStatus !== null ? (
        <div className="capture__status" role="status" data-testid="capture-server-status">
          {normalStatus}
        </div>
      ) : null}

      <div className="capture__sent-actions">
        <button
          type="button"
          className="btn btn--md btn--secondary"
          data-testid="capture-see-conversation"
          onClick={() => navigate('/conversation')}
        >
          See the conversation
        </button>
        <button
          type="button"
          className="btn btn--lg btn--primary"
          onClick={() => void controller.start()}
        >
          New recording
        </button>
      </div>
    </div>
  );
}
