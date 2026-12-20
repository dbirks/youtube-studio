/**
 * The capture screen's saved-through line (small-ui-left item 3): for one
 * tick after recording starts, before any chunk is acknowledged, the line
 * used to claim "Saved on the server through 0:00". It says "Saving…"
 * until the first chunk lands, then the real saved-through time.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { CaptureController, CaptureSnapshot } from '../../capture/controller';

const holder = vi.hoisted(() => ({ snapshot: null as CaptureSnapshot | null }));

/* The screen reads the shared controller through useCaptureController; the
   test swaps in a frozen snapshot instead of a live recording. */
vi.mock('./useCaptureController', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./useCaptureController')>();
  return {
    ...actual,
    useCaptureController: () => ({
      controller: {
        getSnapshot: () => holder.snapshot,
        subscribe: () => () => undefined,
      } as unknown as CaptureController,
      snapshot: holder.snapshot as CaptureSnapshot,
    }),
  };
});

import CaptureScreen from './index';

function recordingSnapshot(overrides: Partial<CaptureSnapshot> = {}): CaptureSnapshot {
  return {
    state: 'recording',
    kind: 'note',
    elapsedMs: 1_200,
    savedThroughMs: 0,
    pendingMs: 0,
    pendingChunks: 0,
    level: 0.3,
    micOk: true,
    silentForMs: 0,
    silencePhase: 'listening',
    totalSpeechMs: 1_000,
    deviceLabel: 'Microphone',
    currentDeviceId: null,
    devices: [],
    mimeType: 'audio/webm',
    offline: false,
    error: null,
    notice: null,
    storageWarning: null,
    recovery: [],
    gap: null,
    suspendedNotice: false,
    sent: null,
    serverStatus: null,
    busy: false,
    ...overrides,
  };
}

describe('CaptureScreen saved-through line', () => {
  beforeEach(() => {
    holder.snapshot = recordingSnapshot();
  });

  it('says Saving… until the first chunk is acknowledged', () => {
    holder.snapshot = recordingSnapshot({ savedThroughMs: 0, pendingMs: 0 });
    render(<CaptureScreen />);
    const line = screen.getByTestId('capture-saved-through');
    expect(line.textContent).toContain('Saving…');
    expect(line.textContent).not.toContain('Saved on the server');
    expect(line.textContent).not.toContain('0:00');
  });

  it('shows the saved-through clock once a chunk is acknowledged', () => {
    holder.snapshot = recordingSnapshot({ savedThroughMs: 5_000 });
    render(<CaptureScreen />);
    const line = screen.getByTestId('capture-saved-through');
    expect(line.textContent).toContain('Saved on the server through 0:05');
    expect(line.textContent).not.toContain('Saving…');
  });

  it('keeps the waiting note beside the clock when chunks are pending', () => {
    holder.snapshot = recordingSnapshot({ savedThroughMs: 5_000, pendingMs: 2_000 });
    render(<CaptureScreen />);
    const line = screen.getByTestId('capture-saved-through');
    expect(line.textContent).toContain('Saved on the server through 0:05');
    expect(line.textContent).toContain('0:02 waiting on this device');
  });
});

describe('captureExpectation', () => {
  it('says research may not start', async () => {
    const { captureExpectation } = await import('./SentFollowUp');
    expect(captureExpectation('Research usually takes about 20 minutes.')).toBe(
      'If this starts research, it usually takes about 20 minutes.',
    );
    expect(captureExpectation('Something else.')).toBe('Something else.');
  });
});
