import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, renameSync } from 'node:fs';
import { basename, dirname, join } from 'node:path';

/**
 * Make a media file with ffmpeg unless it exists. Test workers do this at the same
 * time on a fresh clone, so the file gets its name only when it is complete.
 */
export function ffmpegOnce(path: string, args: string[]): void {
  if (existsSync(path)) return;
  mkdirSync(dirname(path), { recursive: true });
  const partial = join(dirname(path), `.${process.pid}-${basename(path)}`);
  execFileSync('ffmpeg', ['-nostdin', '-y', ...args, partial], { stdio: 'pipe' });
  renameSync(partial, path);
}
