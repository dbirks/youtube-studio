/**
 * Self-contained media fixtures for the compare/versions/library specs.
 *
 * Deliberately independent of e2e/fixtures (another slice owns that folder):
 * its own generated 6 s sample video and poster frames, cached in
 * out/test-media (gitignored), with Range-aware serving because the video
 * element asks for byte ranges before it will play or seek.
 */

import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Route } from '@playwright/test';

/** readFileSync's return type: @types/node globals are not in this tsconfig. */
type MediaBuffer = ReturnType<typeof readFileSync>;

const FIXTURES_B_DIR = fileURLToPath(new URL('.', import.meta.url));
const MEDIA_DIR = resolve(FIXTURES_B_DIR, '../../out/test-media');
const SAMPLE_PATH = join(MEDIA_DIR, 'sample-b-6s.webm');
const POSTER_PATHS = [join(MEDIA_DIR, 'poster-b-1.png'), join(MEDIA_DIR, 'poster-b-2.png')];

/** 6 s of 540x960 (9:16) test pattern; matches the fixture time scale. */
export function ensureSampleVideoB(): MediaBuffer {
  if (!existsSync(SAMPLE_PATH)) {
    mkdirSync(MEDIA_DIR, { recursive: true });
    execFileSync(
      'ffmpeg',
      [
        '-y',
        '-f',
        'lavfi',
        '-i',
        'testsrc2=size=540x960:rate=25',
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
export function ensurePostersB(): MediaBuffer[] {
  ensureSampleVideoB();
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
export async function fulfillMediaB(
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
