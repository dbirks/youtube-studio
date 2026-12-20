/**
 * The review dock's transcription states (note-retry task): a failed
 * transcript names its reason and offers the "Try again" press; the pending
 * text shows while the job is still working; and once the transcript is
 * done the dock stops claiming the server is "still finishing" it (the
 * dock used to freeze on that line forever).
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';
import type {
  CaptureController,
  CaptureServerStatus,
  CaptureSnapshot,
} from '../../capture/controller';
import { FeedbackDock } from './FeedbackDock';

function snapshot(overrides: Partial<CaptureSnapshot> = {}): CaptureSnapshot {
  return {
    state: 'sent',
    kind: 'review',
    elapsedMs: 0,
    savedThroughMs: 0,
    pendingMs: 0,
    pendingChunks: 0,
    level: 0,
    micOk: false,
    silentForMs: 0,
    silencePhase: 'listening',
    totalSpeechMs: 0,
    deviceLabel: null,
    currentDeviceId: null,
    devices: [],
    mimeType: '',
    offline: false,
    error: null,
    notice: null,
    storageWarning: null,
    recovery: [],
    gap: null,
    suspendedNotice: false,
    sent: { durationMs: 5_000, savedThroughMs: 5_000 },
    serverStatus: null,
    busy: false,
    ...overrides,
  };
}

function renderDock(serverStatus: Partial<CaptureServerStatus> | null) {
  const retryTranscription = vi.fn();
  const controller = { retryTranscription } as unknown as CaptureController;
  const status: CaptureServerStatus | null =
    serverStatus === null
      ? null
      : {
          state: 'finalized',
          audioProblem: null,
          transcription: null,
          transcriptionFailure: null,
          reply: null,
          ...serverStatus,
        };
  render(
    <MemoryRouter>
      <FeedbackDock
        candidateTitle="Shelf one"
        revisionNumber={1}
        timeMs={5_000}
        sceneTitle="Shelf scene"
        panelLabel="model"
        controller={controller}
        snapshot={snapshot({ serverStatus: status })}
        recording={false}
        onTalkToggle={() => undefined}
      />
    </MemoryRouter>,
  );
  return { retryTranscription };
}

describe('FeedbackDock transcription states', () => {
  it('names the failure and offers Try again', () => {
    const { retryTranscription } = renderDock({
      state: 'finalized',
      audioProblem: null,
      transcription: 'failed',
      transcriptionFailure: '404 page not found',
    });
    const status = screen.getByTestId('dock-status');
    expect(status.textContent).toContain(
      'This voice note could not be processed: 404 page not found',
    );
    fireEvent.click(screen.getByTestId('dock-retry-transcription'));
    expect(retryTranscription).toHaveBeenCalledTimes(1);
  });

  it('shows the pending text while the transcript is still being finished', () => {
    renderDock({
      state: 'finalized',
      audioProblem: null,
      transcription: 'pending',
      transcriptionFailure: null,
    });
    expect(screen.getByTestId('dock-status').textContent).toContain(
      'still finishing the transcript',
    );
    expect(screen.queryByTestId('dock-retry-transcription')).toBeNull();
  });

  it('drops the pending line once the transcript is done', () => {
    renderDock({
      state: 'finalized',
      audioProblem: null,
      transcription: 'done',
      transcriptionFailure: null,
    });
    const status = screen.getByTestId('dock-status');
    expect(status.textContent).toContain('Sent to the director.');
    expect(status.textContent).not.toContain('still finishing the transcript');
    expect(screen.queryByTestId('dock-retry-transcription')).toBeNull();
  });

  it('shows the director reply with a link once it arrives', () => {
    renderDock({
      state: 'finalized',
      transcription: 'done',
      reply: {
        message_id: 'm-reply-1',
        text: 'Recorded your review notes: two changes queued.',
        project_id: null,
      },
    });
    const status = screen.getByTestId('dock-status');
    expect(screen.getByTestId('dock-reply').textContent).toContain(
      'Recorded your review notes: two changes queued.',
    );
    // The bare acknowledgement is replaced by the answer itself.
    expect(status.textContent).not.toContain('Sent to the director.');
    const link = screen.getByTestId('dock-reply-link');
    expect(link.getAttribute('href')).toBe('/conversation');
    expect(link.textContent).toContain('conversation');
  });

  it('keeps the acknowledgement until the reply arrives', () => {
    renderDock({ state: 'finalized', transcription: 'done', reply: null });
    expect(screen.getByTestId('dock-status').textContent).toContain('Sent to the director.');
    expect(screen.queryByTestId('dock-reply')).toBeNull();
    expect(screen.queryByTestId('dock-reply-link')).toBeNull();
  });
});
