/**
 * Self-contained media fixtures for the publish/publishing/settings specs.
 *
 * Deliberately independent of e2e/fixtures and e2e/fixtures-b (other slices
 * own those): its own generated sample video, poster frames and a short
 * tone for voice samples, cached in out/test-media (gitignored), with
 * Range-aware serving because the video element asks for byte ranges.
 */

import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Route } from '@playwright/test';

/** readFileSync's return type: @types/node globals are not in this tsconfig. */
type MediaBuffer = ReturnType<typeof readFileSync>;

const FIXTURES_C_DIR = fileURLToPath(new URL('.', import.meta.url));
const MEDIA_DIR = resolve(FIXTURES_C_DIR, '../../out/test-media');
const SAMPLE_PATH = join(MEDIA_DIR, 'sample-c-6s.webm');
const POSTER_PATHS = [join(MEDIA_DIR, 'poster-c-1.png'), join(MEDIA_DIR, 'poster-c-2.png')];
const TONE_PATH = join(MEDIA_DIR, 'sample-c-tone.m4a');
const TONE_WAV_PATH = join(MEDIA_DIR, 'sample-c-tone.wav');

/** 6 s of 270x480 (9:16) test pattern; the publish preview shape. */
export function ensureSampleVideoC(): MediaBuffer {
  if (!existsSync(SAMPLE_PATH)) {
    mkdirSync(MEDIA_DIR, { recursive: true });
    execFileSync(
      'ffmpeg',
      [
        '-y',
        '-f',
        'lavfi',
        '-i',
        'testsrc2=size=270x480:rate=25',
        '-t',
        '6',
        '-pix_fmt',
        'yuv420p',
        '-movflags',
        '+faststart',
        SAMPLE_PATH,
      ],
      { stdio: 'pipe' },
    );
  }
  return readFileSync(SAMPLE_PATH);
}

/** Real poster frames (1 s and 4 s into the sample video), cached in out/. */
export function ensurePostersC(): MediaBuffer[] {
  ensureSampleVideoC();
  if (POSTER_PATHS.some((posterPath) => !existsSync(posterPath))) {
    mkdirSync(MEDIA_DIR, { recursive: true });
    const times = [1, 4];
    POSTER_PATHS.forEach((posterPath, index) => {
      if (existsSync(posterPath)) return;
      execFileSync(
        'ffmpeg',
        ['-y', '-ss', String(times[index]), '-i', SAMPLE_PATH, '-frames:v', '1', posterPath],
        { stdio: 'pipe' },
      );
    });
  }
  return POSTER_PATHS.map((posterPath) => readFileSync(posterPath));
}

/** A short tone standing in for a generated voice sample. */
export function ensureSampleToneC(): MediaBuffer {
  if (!existsSync(TONE_PATH)) {
    mkdirSync(MEDIA_DIR, { recursive: true });
    execFileSync(
      'ffmpeg',
      ['-y', '-f', 'lavfi', '-i', 'sine=frequency=220:duration=2', '-c:a', 'aac', TONE_PATH],
      { stdio: 'pipe' },
    );
  }
  return readFileSync(TONE_PATH);
}

/**
 * The same tone as PCM WAV: the voices samples route serves it as
 * audio/wav, and Chromium decodes WAV natively (the AAC fixture above is a
 * proprietary codec the test browser may lack).
 */
export function ensureSampleVoiceWavC(): MediaBuffer {
  if (!existsSync(TONE_WAV_PATH)) {
    mkdirSync(MEDIA_DIR, { recursive: true });
    execFileSync(
      'ffmpeg',
      [
        '-y',
        '-f',
        'lavfi',
        '-i',
        'sine=frequency=220:duration=2',
        '-c:a',
        'pcm_s16le',
        TONE_WAV_PATH,
      ],
      { stdio: 'pipe' },
    );
  }
  return readFileSync(TONE_WAV_PATH);
}

function parseRange(range: string, total: number): { start: number; end: number } | null {
  const match = /^bytes=(\d*)-(\d*)$/.exec(range.trim());
  if (match === null) return null;
  const startRaw = match[1] ?? '';
  const endRaw = match[2] ?? '';
  const start = startRaw === '' ? 0 : Number.parseInt(startRaw, 10);
  const end = endRaw === '' ? total - 1 : Number.parseInt(endRaw, 10);
  if (!Number.isFinite(start) || !Number.isFinite(end)) return null;
  return { start, end: Math.min(end, total - 1) };
}

/** Fulfill a media request honouring a single byte range (206) when asked. */
export async function fulfillMediaC(
  route: Route,
  body: MediaBuffer,
  contentType: string,
): Promise<void> {
  const range = route.request().headers().range;
  const baseHeaders: Record<string, string> = {
    'Content-Type': contentType,
    'Accept-Ranges': 'bytes',
  };
  if (range === undefined) {
    await route.fulfill({ status: 200, headers: baseHeaders, body });
    return;
  }
  const parsed = parseRange(range, body.length);
  if (parsed === null || parsed.start > parsed.end || parsed.start >= body.length) {
    await route.fulfill({
      status: 416,
      headers: { ...baseHeaders, 'Content-Range': `bytes */${body.length}` },
      body: Buffer.alloc(0),
    });
    return;
  }
  const { start, end } = parsed;
  await route.fulfill({
    status: 206,
    headers: {
      ...baseHeaders,
      'Content-Range': `bytes ${start}-${end}/${body.length}`,
      'Content-Length': String(end - start + 1),
    },
    body: body.subarray(start, end + 1),
  });
}
