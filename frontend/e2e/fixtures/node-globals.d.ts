/**
 * Minimal ambient types for the node built-ins the e2e fixtures use
 * (ffmpeg generation and cached media files). The project pins no
 * @types/node dependency, and Playwright transpiles the specs without it;
 * these declarations exist so `tsc --noEmit` stays honest. They describe
 * only the subset used here.
 */

interface StudioBuffer extends Uint8Array {
  subarray(start: number, end?: number): StudioBuffer;
}

declare interface StudioBufferConstructor {
  alloc(size: number): StudioBuffer;
  isBuffer(value: unknown): boolean;
}

declare const Buffer: StudioBufferConstructor & { readonly prototype: StudioBuffer };

declare module 'node:url' {
  export function fileURLToPath(url: URL | string): string;
}

// src/capture/uploader.test.ts imports node:crypto; the project has no
// @types/node, so declare only the webcrypto global it uses.
declare module 'node:crypto' {
  export const webcrypto: Crypto;
}

declare module 'node:child_process' {
  export function execFileSync(
    command: string,
    args: readonly string[],
    options?: { stdio?: 'pipe' | 'ignore' | 'inherit' },
  ): StudioBuffer;
}

declare module 'node:fs' {
  export function existsSync(path: string): boolean;
  export function mkdirSync(path: string, options?: { recursive?: boolean }): string | undefined;
  export function readFileSync(path: string): StudioBuffer;
}

declare module 'node:path' {
  export function resolve(...parts: string[]): string;
  export function join(...parts: string[]): string;
}
