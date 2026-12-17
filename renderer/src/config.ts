// Renderer configuration and sandbox limits (loaded from JSON + optional env overrides).

import fs from "node:fs";
import * as os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

export interface Limits {
  wall_timeout_ms: number;
  cpu_seconds: number;
  memory_mb: number;
  processes: number;
  output_bytes: number;
  output_file_bytes: number;
  open_files: number;
  cpus: number;
  scratch_bytes: number;
}

/** The configured CPU and wall limits are for a video of this length. */
const LIMIT_BASE_MS = 8000;

/**
 * Work grows with the number of frames, so the CPU and wall limits must too. With a
 * fixed CPU limit the kernel killed Chromium's GPU process after about 240 heavy
 * frames, and the rest of the video was black.
 */
export function limitsForDuration(limits: Limits, durationMs: number): Limits {
  const factor = Math.max(1, durationMs / LIMIT_BASE_MS);
  return {
    ...limits,
    cpu_seconds: limits.cpu_seconds * factor,
    wall_timeout_ms: Math.ceil(limits.wall_timeout_ms * factor),
  };
}

export interface RendererConfig {
  spool: string;
  limits: Limits;
  poll_interval_ms: number;
  max_concurrent_jobs: number;
  sample_interval_ms: number;
  gl: "swiftshader";
  bwrap_path: string;
  node_path: string;
  runtime_dir: string;
  browser_cache: string;
  renderer_root: string;
}

const RENDERER_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const DEFAULT_CONFIG_PATH = path.join(RENDERER_ROOT, "config.json");

function positiveInt(name: string, value: unknown): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
    throw new Error(`config ${name} must be a positive number`);
  }
  return Math.floor(value);
}

function mergeLimits(base: Limits, partial: Partial<Limits> | undefined, source: string): Limits {
  const merged: Limits = { ...base };
  if (!partial) return merged;
  for (const key of Object.keys(base) as (keyof Limits)[]) {
    if (partial[key] !== undefined) {
      const v = partial[key] as unknown;
      if (typeof v !== "number" || !Number.isFinite(v)) {
        throw new Error(`config limits.${key} from ${source} must be a number`);
      }
      merged[key] = key === "cpu_seconds" || key === "cpus" ? v : positiveInt(`limits.${key}`, v);
    }
  }
  return merged;
}

export function loadConfig(
  options: { configPath?: string; env?: NodeJS.ProcessEnv; cwd?: string } = {},
): RendererConfig {
  const env = options.env ?? process.env;
  const configPath = options.configPath ?? env.RENDERER_CONFIG ?? DEFAULT_CONFIG_PATH;
  const defaults = JSON.parse(
    fs.readFileSync(DEFAULT_CONFIG_PATH, "utf8"),
  ) as Partial<RendererConfig>;
  let fileConfig: Partial<RendererConfig> = {};
  try {
    fileConfig = JSON.parse(fs.readFileSync(configPath, "utf8")) as Partial<RendererConfig>;
  } catch (err) {
    throw new Error(
      `renderer config ${configPath} unreadable: ${err instanceof Error ? err.message : String(err)}`,
    );
  }
  const mergedLimits = mergeLimits(
    mergeLimits(defaults.limits as Limits, fileConfig.limits, configPath),
    env.RENDERER_LIMITS_JSON
      ? (JSON.parse(env.RENDERER_LIMITS_JSON) as Partial<Limits>)
      : undefined,
    "RENDERER_LIMITS_JSON",
  );
  const cwd = options.cwd ?? process.cwd();
  const spoolRaw = env.RENDERER_SPOOL ?? fileConfig.spool ?? defaults.spool ?? "out/spool";
  const spool = path.isAbsolute(spoolRaw) ? spoolRaw : path.resolve(cwd, spoolRaw);
  const gl = fileConfig.gl ?? defaults.gl ?? "swiftshader";
  if (gl !== "swiftshader")
    throw new Error(`unsupported gl config ${String(gl)}; only swiftshader is pinned`);
  const runtimeRaw =
    env.RENDERER_RUNTIME_DIR ?? fileConfig.runtime_dir ?? path.join(RENDERER_ROOT, "build");
  const runtime_dir = path.isAbsolute(runtimeRaw)
    ? runtimeRaw
    : path.resolve(RENDERER_ROOT, runtimeRaw);
  const browserRaw =
    env.RENDERER_BROWSER_DIR ??
    fileConfig.browser_cache ??
    env.PLAYWRIGHT_BROWSERS_PATH ??
    path.join(os.homedir(), ".cache", "ms-playwright");
  return {
    spool,
    limits: mergedLimits,
    poll_interval_ms: positiveInt(
      "poll_interval_ms",
      fileConfig.poll_interval_ms ?? defaults.poll_interval_ms ?? 100,
    ),
    max_concurrent_jobs: positiveInt(
      "max_concurrent_jobs",
      fileConfig.max_concurrent_jobs ?? defaults.max_concurrent_jobs ?? 2,
    ),
    sample_interval_ms: positiveInt(
      "sample_interval_ms",
      fileConfig.sample_interval_ms ?? defaults.sample_interval_ms ?? 1000,
    ),
    gl,
    bwrap_path: env.RENDERER_BWRAP_PATH ?? fileConfig.bwrap_path ?? defaults.bwrap_path ?? "bwrap",
    node_path: env.RENDERER_NODE_PATH ?? fileConfig.node_path ?? "/usr/bin/node",
    runtime_dir,
    browser_cache: path.isAbsolute(browserRaw)
      ? browserRaw
      : path.resolve(RENDERER_ROOT, browserRaw),
    renderer_root: RENDERER_ROOT,
  };
}
