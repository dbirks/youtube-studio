/**
 * Minimal WebVTT parser for the caption track (revision.vtt_url). Only the
 * subset the studio writes: a WEBVTT header, timestamped blocks and optional
 * settings. Returns cues in milliseconds; malformed blocks are skipped,
 * never guessed.
 */

export interface VttCue {
  startMs: number;
  endMs: number;
  text: string;
}

function parseTimestamp(value: string): number | null {
  // hh:mm:ss.mmm or mm:ss.mmm
  const match = /^(\d{1,2}):(\d{2}):(\d{2})\.(\d{3})$|^(\d{1,2}):(\d{2})\.(\d{3})$/.exec(value);
  if (!match) return null;
  if (match[1] !== undefined) {
    const hours = Number(match[1]);
    const minutes = Number(match[2]);
    const seconds = Number(match[3]);
    const millis = Number(match[4]);
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis;
  }
  const minutes = Number(match[5]);
  const seconds = Number(match[6]);
  const millis = Number(match[7]);
  return (minutes * 60 + seconds) * 1000 + millis;
}

export function parseVtt(source: string): VttCue[] {
  const cues: VttCue[] = [];
  const blocks = source.replace(/\r/g, '').split(/\n\n+/);
  for (const block of blocks) {
    const lines = block.split('\n').filter((line) => line.trim().length > 0);
    if (lines.length === 0) continue;
    if (lines[0]?.trim().toUpperCase().startsWith('WEBVTT')) continue;
    const timingIndex = lines.findIndex((line) => line.includes('-->'));
    if (timingIndex < 0) continue;
    const timing = lines[timingIndex]?.split('-->');
    if (timing === undefined || timing.length < 2) continue;
    const startRaw = timing[0]?.trim().split(/\s+/)[0];
    const endRaw = timing[1]?.trim().split(/\s+/)[0];
    if (startRaw === undefined || endRaw === undefined) continue;
    const startMs = parseTimestamp(startRaw);
    const endMs = parseTimestamp(endRaw);
    if (startMs === null || endMs === null) continue;
    const text = lines
      .slice(timingIndex + 1)
      .join('\n')
      .replace(/<[^>]+>/g, '')
      .trim();
    if (text.length === 0) continue;
    cues.push({ startMs, endMs, text });
  }
  return cues.sort((a, b) => a.startMs - b.startMs);
}

/** The cue active at timeMs, if any. */
export function activeCue(cues: VttCue[], timeMs: number): VttCue | null {
  for (const cue of cues) {
    if (timeMs >= cue.startMs && timeMs < cue.endMs) return cue;
  }
  return null;
}
