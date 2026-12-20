/**
 * Playwright global setup: give this run its own databases (see
 * e2e/real-db.ts). Runs before the workers fork, so the suffix set here is
 * inherited by every worker; runs before the webServer tasks, so the schema
 * is ready when the first real-server spec migrates or seeds.
 */
import { ensurePosters } from './fixtures/video';
import { ensurePostersB } from './fixtures-b/media';
import { ensurePostersC, ensureSampleToneC, ensureSampleVoiceWavC } from './fixtures-c/media';
import { createRunDatabases, migrateRunDatabases, runDbSuffix } from './real-db';

export default function globalSetup(): void {
  // Pin the suffix in the runner's environment; the workers fork from here.
  process.env.E2E_DB_SUFFIX = runDbSuffix();
  createRunDatabases();
  migrateRunDatabases();
  // Make every fixture video, poster and sound once, before any test starts. On a fresh clone
  // out/test-media is empty, and the first mock in each worker encoded the sample video inside
  // its test (~28 s): four conversation tests ran out of their 30 s (seen in a fresh-clone run).
  ensurePosters();
  ensurePostersB();
  ensurePostersC();
  ensureSampleToneC();
  ensureSampleVoiceWavC();
}
