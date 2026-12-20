/**
 * Per-run databases for the real-server e2e specs.
 *
 * Every Playwright run creates its own copy of each spec family's database
 * (`studio_e2e_real_<run>`, `studio_e2e_capture_<run>`, …) on the
 * development Postgres server: globalSetup creates and migrates them once,
 * serially, before any worker starts; globalTeardown drops them. Two runs on
 * one machine (two shells, two checkouts) then never share a schema, so
 * `alembic upgrade head` cannot race another run's migration — the failure
 * behind "Online migration expected to match one row … 0 found". This mirrors
 * backend/tests/conftest.py, which gives every pytest session a private
 * database.
 *
 * The run suffix travels to the worker processes through E2E_DB_SUFFIX,
 * which globalSetup sets before the workers fork; the fallback keeps a spec
 * usable on its own (it then creates its database privately).
 */
import { execFileSync } from 'node:child_process';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const BACKEND_DIR = resolve(HERE, '..', '..', 'backend');

/** The development Postgres server; `postgres` is the maintenance database. */
const PG_ADMIN_URL = 'postgresql://studio:studio@127.0.0.1:55440/postgres';

/**
 * Every database the real-server specs use. Each family keeps its own
 * database inside a run (real.spec.ts seeds sample data, the capture specs
 * expect a clean capture table, …); the per-run suffix separates runs.
 */
export const REAL_DB_BASES = [
  'studio_e2e_real',
  'studio_e2e_capture',
  'studio_e2e_review_voice',
  'studio_narrate_ui',
  'studio_narrate_phone_ui',
  'studio_publish_ui',
] as const;

let memoSuffix: string | null = null;

/** This run's database suffix: E2E_DB_SUFFIX (set by globalSetup), else pid + random. */
export function runDbSuffix(): string {
  const fromEnv = process.env.E2E_DB_SUFFIX;
  if (fromEnv !== undefined && fromEnv !== '') return fromEnv;
  memoSuffix ??= `${String(process.pid)}_${Math.random().toString(36).slice(2, 10)}`;
  return memoSuffix;
}

/** The run-scoped name of one of the REAL_DB_BASES databases. */
export function runDbName(base: string): string {
  return `${base}_${runDbSuffix()}`;
}

/** psycopg URL of the run-scoped database. */
export function runDbUrl(base: string): string {
  return `postgresql://studio:studio@127.0.0.1:55440/${runDbName(base)}`;
}

/** SQLAlchemy/alembic URL of the run-scoped database. */
export function runDbUrlSqlAlchemy(base: string): string {
  return `postgresql+psycopg://studio:studio@127.0.0.1:55440/${runDbName(base)}`;
}

function runPython(script: string, args: readonly string[]): void {
  execFileSync('uv', ['run', 'python', '-c', script, ...args], {
    cwd: BACKEND_DIR,
    timeout: 120_000,
    stdio: 'pipe',
  });
}

/** Create the run's databases on the dev server (idempotent) — globalSetup. */
export function createRunDatabases(): void {
  const script = [
    'import sys',
    'import psycopg',
    'from psycopg import sql',
    `conn = psycopg.connect('${PG_ADMIN_URL}', autocommit=True)`,
    'for name in sys.argv[1:]:',
    '    try:',
    "        conn.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))",
    '    except psycopg.errors.DuplicateDatabase:',
    '        pass',
  ].join('\n');
  runPython(
    script,
    REAL_DB_BASES.map((base) => runDbName(base)),
  );
}

/**
 * Migrate every run database once, serially — globalSetup. The specs still
 * run `alembic upgrade head` themselves; against a database already at head
 * that is a no-op, so concurrent workers of one run cannot race a migration.
 */
export function migrateRunDatabases(): void {
  for (const base of REAL_DB_BASES) {
    execFileSync('uv', ['run', 'alembic', 'upgrade', 'head'], {
      cwd: BACKEND_DIR,
      env: { ...process.env, STUDIO_DATABASE_URL: runDbUrlSqlAlchemy(base) },
      timeout: 180_000,
      stdio: 'pipe',
    });
  }
}

/** Drop the run's databases (globalTeardown); FORCE closes leftover sessions. */
export function dropRunDatabases(): void {
  const script = [
    'import sys, time',
    'import psycopg',
    'from psycopg import sql',
    `conn = psycopg.connect('${PG_ADMIN_URL}', autocommit=True)`,
    'for name in sys.argv[1:]:',
    // A server a spec started may still be reconnecting while FORCE terminates its sessions;
    // retry briefly instead of failing the whole run (seen intermittently in teardown).
    '    for attempt in range(5):',
    '        try:',
    "            conn.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))",
    '            break',
    '        except psycopg.errors.ObjectInUse:',
    '            if attempt == 4:',
    '                raise',
    '            time.sleep(1 + attempt)',
  ].join('\n');
  runPython(
    script,
    REAL_DB_BASES.map((base) => runDbName(base)),
  );
}
