/**
 * Playwright global teardown: drop the databases globalSetup created for
 * this run. Only names carrying this run's E2E_DB_SUFFIX are touched, so a
 * concurrent run's databases are never at risk; DROP … WITH (FORCE) closes
 * connections a spec failed to clean up.
 */
import { dropRunDatabases } from './real-db';

export default function globalTeardown(): void {
  if (process.env.E2E_DB_SUFFIX === undefined) return;
  dropRunDatabases();
}
