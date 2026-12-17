/**
 * Fake-audio fixtures for the capture e2e projects (see playwright.config.ts).
 *
 * Chromium plays these with --use-file-for-fake-audio-capture. Generated with
 * ffmpeg at config load time; 240 s covers the longest scenario (2-minute
 * recording) with margin. Nothing is downloaded; output stays in out/.
 */
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, renameSync } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const AUDIO_DIR = resolve(HERE, '..', 'out', 'e2e-audio');
const DURATION_S = 240;

export interface CaptureAudio {
  silence: string;
  speech: string;
  quietSpeech: string;
}

function ffmpeg(): string {
  for (const candidate of ['ffmpeg', '/usr/sbin/ffmpeg', '/usr/bin/ffmpeg']) {
    try {
      execFileSync(candidate, ['-version'], { stdio: 'pipe' });
      return candidate;
    } catch {
      // try the next path
    }
  }
  throw new Error('ffmpeg not found; capture e2e audio fixtures cannot be built');
}

function build(binary: string, args: string[], target: string): void {
  if (existsSync(target)) return;
  // Workers build this at the same time: name the file only when it is complete.
  const partial = join(dirname(target), `.${process.pid}-${basename(target)}`);
  execFileSync(binary, ['-y', ...args, partial], { stdio: 'pipe', timeout: 60_000 });
  renameSync(partial, target);
}

/** Digital silence: RMS stays far below the speech threshold. */
export function ensureCaptureAudio(): CaptureAudio {
  mkdirSync(AUDIO_DIR, { recursive: true });
  const binary = ffmpeg();
  const silence = join(AUDIO_DIR, 'silence.wav');
  const speech = join(AUDIO_DIR, 'speech.wav');
  const quietSpeech = join(AUDIO_DIR, 'quiet-speech-012.wav');
  build(
    binary,
    [
      '-f',
      'lavfi',
      '-i',
      'anullsrc=r=48000:cl=mono',
      '-t',
      String(DURATION_S),
      '-c:a',
      'pcm_s16le',
    ],
    silence,
  );
  // Speech-like, tuned to survive Chromium's noise suppression: steady
  // synthetic tones get classified as noise and suppressed to ~0.005 RMS
  // (below the speech threshold), so the source uses fast pitch chirps and a
  // syllable envelope — short-term spectral motion, like real speech. Gaps
  // stay far under the 8 s silence warning; measured worst sub-threshold
  // streak is ~200 ms at the meter's 100 ms granularity.
  const speechExpr =
    '(0.35*sin(2*PI*(120+60*sin(2*PI*t*7)+30*sin(2*PI*t*11.3))*t)' +
    ' + 0.25*sin(2*PI*(240+90*sin(2*PI*t*5.7))*t)' +
    ' + 0.15*sin(2*PI*(480+120*sin(2*PI*t*9.1))*t))' +
    ' * (0.6+0.4*sin(2*PI*t*4.3+1.2*sin(2*PI*t*2.3)))';
  build(
    binary,
    [
      '-f',
      'lavfi',
      '-i',
      `aevalsrc='${speechExpr}':s=48000:d=${DURATION_S}`,
      '-af',
      'volume=0.9',
      '-c:a',
      'pcm_s16le',
    ],
    speech,
  );
  // Same speech much quieter: below the client's level threshold (so nothing
  // is heard) but above the server's speech-analysis threshold.
  build(
    binary,
    [
      '-f',
      'lavfi',
      '-i',
      `aevalsrc='${speechExpr}':s=48000:d=${DURATION_S}`,
      '-af',
      'volume=0.012',
      '-c:a',
      'pcm_s16le',
    ],
    quietSpeech,
  );
  return { silence, speech, quietSpeech };
}
