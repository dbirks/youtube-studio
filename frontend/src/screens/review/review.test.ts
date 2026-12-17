import { describe, expect, it } from 'vitest';
import type { Scene, ScriptLine } from '../../api/types';
import { findScene, findScriptLine } from './useReview';
import { activeCue, parseVtt } from './vtt';

const VTT = `WEBVTT

00:00:00.000 --> 00:01:30.000
Every token you add one row.

00:01:30.000 --> 00:02:10.000
Each layer keeps a key and a value.

00:02:10.000 --> 00:03:00.000
So each new token adds one row.
`;

describe('parseVtt', () => {
  it('parses timestamps and text into millisecond cues', () => {
    const cues = parseVtt(VTT);
    expect(cues).toHaveLength(3);
    expect(cues[0]).toEqual({ startMs: 0, endMs: 90_000, text: 'Every token you add one row.' });
    expect(cues[2]?.startMs).toBe(130_000);
  });

  it('skips malformed blocks instead of guessing', () => {
    const cues = parseVtt('WEBVTT\n\nnot a timing block\n\n00:00:01.000 --> bogus\nhi\n');
    expect(cues).toHaveLength(0);
  });

  it('finds the active cue at a time', () => {
    const cues = parseVtt(VTT);
    expect(activeCue(cues, 95_000)?.text).toBe('Each layer keeps a key and a value.');
    expect(activeCue(cues, 200_000)).toBeNull();
  });
});

const scenes: Scene[] = [
  { id: 's1', title: 'a', start_ms: 0, end_ms: 1400, showing: '', simplifies: '' },
  { id: 's2', title: 'b', start_ms: 1400, end_ms: 2600, showing: '', simplifies: '' },
  { id: 's3', title: 'c', start_ms: 2600, end_ms: 6000, showing: '', simplifies: '' },
];

const script: ScriptLine[] = [
  { id: 'l1', written: '', spoken: 'one', start_ms: 0, end_ms: 900, scene_id: 's1', claim_ids: [] },
  {
    id: 'l2',
    written: '',
    spoken: 'two',
    start_ms: 1400,
    end_ms: 2100,
    scene_id: 's2',
    claim_ids: [],
  },
];

describe('timeline helpers', () => {
  it('finds the scene containing a time, and the last one started', () => {
    expect(findScene(scenes, 500)?.id).toBe('s1');
    expect(findScene(scenes, 1500)?.id).toBe('s2');
    expect(findScene(scenes, 5999)?.id).toBe('s3');
    expect(findScene(scenes, 7000)?.id).toBe('s3');
    expect(findScene(scenes, -5)).toBeNull();
  });

  it('finds the script line containing a time', () => {
    expect(findScriptLine(script, 100)?.id).toBe('l1');
    expect(findScriptLine(script, 1000)).toBeNull();
    expect(findScriptLine(script, 1500)?.id).toBe('l2');
  });
});
