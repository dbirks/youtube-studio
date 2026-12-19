/**
 * The start-talk helpers (home-truth item 3): the mic buttons raise one
 * pending request the Capture screen consumes exactly once at mount, while
 * the N shortcut starts the shared controller immediately in its own task.
 */

import { describe, expect, it, vi } from 'vitest';
import { requestStartTalk, startTalkNow, takeStartTalkRequest } from './startTalk';
import { getSharedController } from './useCaptureController';

vi.mock('./useCaptureController', () => ({
  getSharedController: vi.fn(),
}));

describe('startTalk', () => {
  it('a mic request waits for the mount effect and is consumed once', () => {
    expect(takeStartTalkRequest()).toBe(false);
    requestStartTalk();
    expect(takeStartTalkRequest()).toBe(true);
    /* Consumed exactly once: no stale request starts a later recording. */
    expect(takeStartTalkRequest()).toBe(false);
  });

  it('startTalkNow starts the shared controller immediately', () => {
    const start = vi.fn(() => Promise.resolve());
    vi.mocked(getSharedController).mockReturnValue({ start } as never);
    startTalkNow();
    expect(start).toHaveBeenCalledTimes(1);
  });
});
