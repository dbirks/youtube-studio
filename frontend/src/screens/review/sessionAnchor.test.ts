/**
 * The session anchor: a review session that starts after the video was
 * picked still tells the director what was being watched (seen live
 * 2026-12-19: only playhead events arrived). The anchor records candidate,
 * revision, scene and panel the moment the session becomes live, once per
 * live episode, and again after a reconnect.
 */

import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { setCaptureContextApi } from './captureBridge';
import {
  buildSessionAnchorEvents,
  type SessionAnchorInput,
  useSessionAnchor,
} from './sessionAnchor';

const FULL: SessionAnchorInput = {
  candidateId: 'c1',
  revisionId: 'r3',
  sceneId: 's2',
  panelSection: 'now',
};

describe('buildSessionAnchorEvents', () => {
  it('records candidate, revision, scene and panel in the change-effect shapes', () => {
    const events = buildSessionAnchorEvents(FULL);
    expect(events.map((event) => event.type)).toEqual(['candidate', 'revision', 'scene', 'panel']);
    expect(events[0]?.payload).toEqual({ candidate_id: 'c1', revision_id: 'r3' });
    expect(events[1]?.payload).toEqual({ revision_id: 'r3', candidate_id: 'c1' });
    expect(events[2]?.payload).toEqual({ scene_id: 's2', revision_id: 'r3' });
    expect(events[3]?.payload).toEqual({ section: 'now', revision_id: 'r3' });
  });

  it('skips what does not exist yet', () => {
    // No scene under the playhead; no revision loaded yet.
    const events = buildSessionAnchorEvents({
      candidateId: 'c1',
      revisionId: null,
      sceneId: 's2',
      panelSection: 'model',
    });
    expect(events.map((event) => event.type)).toEqual(['panel']);
    expect(events[0]?.payload).toEqual({ section: 'model' });

    const noRevisionAtAll = buildSessionAnchorEvents({
      candidateId: null,
      revisionId: null,
      sceneId: null,
      panelSection: 'now',
    });
    expect(noRevisionAtAll.map((event) => event.type)).toEqual(['panel']);
  });
});

describe('useSessionAnchor', () => {
  afterEach(() => {
    setCaptureContextApi({ recordContext: () => undefined });
  });

  function spyApi(): { types: string[] } {
    const types: string[] = [];
    setCaptureContextApi({
      recordContext: (type) => {
        types.push(type);
      },
    });
    return { types };
  }

  it('records nothing while no session is live', () => {
    const spy = spyApi();
    renderHook(({ recording }) => useSessionAnchor(recording, FULL), {
      initialProps: { recording: false },
    });
    expect(spy.types).toHaveLength(0);
  });

  it('anchors the moment the session becomes live, once per episode', () => {
    const spy = spyApi();
    const { rerender } = renderHook(({ recording }) => useSessionAnchor(recording, FULL), {
      initialProps: { recording: false },
    });
    expect(spy.types).toHaveLength(0);

    rerender({ recording: true });
    expect(spy.types).toEqual(['candidate', 'revision', 'scene', 'panel']);

    // Rerenders while live do not re-anchor: the change effects own updates.
    rerender({ recording: true });
    expect(spy.types).toHaveLength(4);

    // The session ends and a new one starts: it anchors again.
    rerender({ recording: false });
    rerender({ recording: true });
    expect(spy.types).toHaveLength(8);
  });

  it('anchors on mount when the screen remounts into a live session', () => {
    const spy = spyApi();
    renderHook(() => useSessionAnchor(true, FULL));
    expect(spy.types).toEqual(['candidate', 'revision', 'scene', 'panel']);
  });

  it('re-anchors after a reconnect', () => {
    const spy = spyApi();
    const { rerender } = renderHook(({ recording }) => useSessionAnchor(recording, FULL), {
      initialProps: { recording: true },
    });
    expect(spy.types).toHaveLength(4);
    act(() => {
      window.dispatchEvent(new Event('online'));
    });
    expect(spy.types).toHaveLength(8);
    // Not while idle: a reconnect with no session is silent.
    rerender({ recording: false });
    act(() => {
      window.dispatchEvent(new Event('online'));
    });
    expect(spy.types).toHaveLength(8);
  });

  it('anchors the values current at the moment the session starts', () => {
    const spy = spyApi();
    const { rerender } = renderHook(
      ({ recording, input }: { recording: boolean; input: SessionAnchorInput }) =>
        useSessionAnchor(recording, input),
      {
        initialProps: { recording: false, input: { ...FULL, candidateId: 'c1', revisionId: 'r3' } },
      },
    );
    // The owner picks another video before pressing the mic.
    rerender({
      recording: false,
      input: { ...FULL, candidateId: 'c2', revisionId: 'r-c2-1', sceneId: null },
    });
    rerender({
      recording: true,
      input: { ...FULL, candidateId: 'c2', revisionId: 'r-c2-1', sceneId: null },
    });
    expect(spy.types).toEqual(['candidate', 'revision', 'panel']);
  });
});
