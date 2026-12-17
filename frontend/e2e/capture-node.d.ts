/**
 * Minimal Node ambient declarations for the capture e2e helpers.
 *
 * The frontend tsconfig pins `types: ["vite/client"]` and @types/node is not
 * a dependency, so Node globals and `node:` modules are otherwise untyped
 * here. This file declares only what e2e/capture-helpers.ts and
 * e2e/capture-audio.ts use. If @types/node is ever added, delete this file.
 */
declare const process: {
  env: Record<string, string | undefined>;
  cwd(): string;
  kill(pid: number, signal?: number | string): boolean;
  pid: number;
};

declare module 'node:child_process' {
  export interface ChildProcess {
    readonly pid?: number;
    readonly exitCode: number | null;
    kill(signal?: string): boolean;
    once(event: 'exit', listener: (code: number | null) => void): unknown;
    once(event: string, listener: () => void): unknown;
  }

  export interface SpawnOptions {
    cwd?: string;
    env?: Record<string, string | undefined>;
    stdio?: 'ignore' | 'pipe' | 'inherit';
    detached?: boolean;
  }

  export interface ExecFileOptions {
    cwd?: string;
    env?: Record<string, string | undefined>;
    stdio?: 'ignore' | 'pipe' | 'inherit';
    timeout?: number;
    encoding?: 'utf8';
    input?: string;
  }

  export function spawn(
    command: string,
    args?: readonly string[],
    options?: SpawnOptions,
  ): ChildProcess;

  export function execFileSync(
    command: string,
    args?: readonly string[],
    options?: ExecFileOptions,
  ): string;
}

declare module 'node:fs' {
  export function mkdtempSync(prefix: string): string;
  export function rmSync(target: string, options?: { recursive?: boolean; force?: boolean }): void;
  export function writeFileSync(path: string, data: string | Uint8Array): void;
  export function readFileSync(path: string, encoding: 'utf8'): string;
  export function mkdirSync(path: string, options?: { recursive?: boolean }): void;
  export function existsSync(path: string): boolean;
  export function renameSync(from: string, to: string): void;
}

declare module 'node:path' {
  export function basename(path: string): string;
  export function dirname(path: string): string;
}

declare module 'node:net' {
  export interface Server {
    once(event: 'error', listener: () => void): unknown;
    once(event: 'listening', listener: () => void): unknown;
    once(event: string, listener: () => void): unknown;
    listen(port: number, host: string, callback?: () => void): unknown;
    close(callback?: () => void): unknown;
  }

  export function createServer(): Server;
}

declare module 'node:os' {
  export function tmpdir(): string;
}

declare module 'node:crypto' {
  export function createHash(algorithm: 'sha256'): {
    update(data: string | Uint8Array): { digest(encoding: 'hex'): string };
  };
  export function randomUUID(): string;
}

declare module 'node:url' {
  export function fileURLToPath(url: URL | string): string;
}
