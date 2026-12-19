/**
 * Playwright global setup: give this run its own databases (see
 * e2e/real-db.ts). Runs before the workers fork, so the suffix set here is
 * inherited by every worker; runs before the webServer tasks, so the schema
 * is ready when the first real-server spec migrates or seeds.
 */
import { createRunDatabases, migrateRunDatabases, runDbSuffix } from './real-db';

export default function globalSetup(): void {
  // Pin the suffix in the runner's environment; the workers fork from here.
  process.env.E2E_DB_SUFFIX = runDbSuffix();
  createRunDatabases();
  migrateRunDatabases();
}
