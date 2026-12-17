// Bubblewrap sandbox construction, availability preflight and host-side supervision.

import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import * as os from "node:os";
import path from "node:path";
import type { RendererConfig } from "./config.js";

export interface SandboxPreflight {
  ok: boolean;
  message: string;
}

export interface SandboxSpec {
  jobId: string;
  inputDir: string;
  sceneDir: string;
  stagingDir: string;
}

export interface SandboxRunResult {
  exitCode: number | null;
  signal: string | null;
  killedReason: string | null;
  killedMessage: string | null;
  stdout: string;
  stderr: string;
  wall_ms: number;
  peak_rss_bytes: number;
}

const preflightCache = new Map<string, SandboxPreflight>();

export function checkSandboxAvailable(
  config: RendererConfig,
  forceRefresh = false,
): SandboxPreflight {
  const key = config.bwrap_path;
  const cached = preflightCache.get(key);
  if (!forceRefresh && cached) return cached;
  let result: SandboxPreflight;
  const r = spawnSync(
    config.bwrap_path,
    [
      "--ro-bind",
      "/usr",
      "/usr",
      "--ro-bind-try",
      "/lib64",
      "/lib64",
      "--ro-bind-try",
      "/lib",
      "/lib",
      "--dev",
      "/dev",
      "--proc",
      "/proc",
      "--unshare-all",
      "--die-with-parent",
      "--clearenv",
      "--setenv",
      "PATH",
      "/usr/bin:/bin",
      "/usr/bin/true",
    ],
    { encoding: "utf8", timeout: 5000, env: { PATH: "/usr/bin:/bin" } },
  );
  if (r.error) {
    const e = r.error as NodeJS.ErrnoException;
    result = {
      ok: false,
      message: `bwrap preflight failed to start (${e.code ?? e.message}): ${config.bwrap_path}`,
    };
  } else if (r.status !== 0) {
    result = {
      ok: false,
      message: `bwrap preflight exited ${r.status}${r.signal ? ` (${r.signal})` : ""}: ${(r.stderr || "").trim().slice(0, 300)}`,
    };
  } else {
    result = { ok: true, message: "sandbox available" };
  }
  preflightCache.set(key, result);
  return result;
}

export function sandboxUnavailableMessage(config: RendererConfig): string | null {
  const preflight = checkSandboxAvailable(config);
  if (preflight.ok) return null;
  return `sandbox_unavailable: ${preflight.message}; refusing to run scene code unprotected`;
}

export function buildBwrapArgs(config: RendererConfig, spec: SandboxSpec): string[] {
  const limits = config.limits;
  // Never pin to more cores than the host can actually use (small pods, cgroup limits).
  const cores = Math.max(1, Math.min(Math.floor(limits.cpus), os.availableParallelism()));
  const coreList = cores === 1 ? "0" : `0-${cores - 1}`;
  const cpuSeconds = Math.max(1, Math.ceil(limits.cpu_seconds));
  return [
    "--ro-bind",
    "/usr",
    "/usr",
    "--ro-bind-try",
    "/lib64",
    "/lib64",
    "--ro-bind-try",
    "/lib",
    "/lib",
    "--ro-bind",
    config.runtime_dir,
    "/runtime",
    "--ro-bind",
    path.join(config.renderer_root, "node_modules"),
    "/render/node_modules",
    "--ro-bind",
    spec.inputDir,
    "/input",
    "--ro-bind",
    spec.sceneDir,
    "/scene",
    "--ro-bind",
    config.browser_cache,
    "/browsers",
    "--dev",
    "/dev",
    "--proc",
    "/proc",
    "--size",
    String(limits.scratch_bytes),
    "--tmpfs",
    "/tmp",
    "--size",
    String(limits.output_bytes),
    "--tmpfs",
    "/out",
    "--bind",
    spec.stagingDir,
    "/out/export",
    "--unshare-all",
    "--die-with-parent",
    "--clearenv",
    "--setenv",
    "PATH",
    "/usr/bin:/bin",
    "--setenv",
    "HOME",
    "/tmp",
    "--setenv",
    "TMPDIR",
    "/tmp",
    "--setenv",
    "PLAYWRIGHT_BROWSERS_PATH",
    "/browsers",
    "--setenv",
    "RENDER_NODE_MODULES",
    "/render/node_modules",
    "--setenv",
    "JOB_INPUT",
    "/input",
    "--setenv",
    "SCENE_DIR",
    "/scene",
    "--setenv",
    "RUNTIME_DIR",
    "/runtime",
    "--setenv",
    "OUT_STAGE",
    "/out",
    "--setenv",
    "OUT_EXPORT",
    "/out/export",
    "--setenv",
    "OUTPUT_LIMIT_BYTES",
    String(limits.output_bytes),
    "--setenv",
    "SAMPLE_INTERVAL_MS",
    String(config.sample_interval_ms),
    "--setenv",
    "JOB_ID",
    spec.jobId,
    ...(process.env.STUDIO_PROFILE === "1"
      ? (["--setenv", "STUDIO_PROFILE", "1"] as const)
      : ([] as const)),
    ...(process.env.STUDIO_PIXEL_SKIP === "1"
      ? (["--setenv", "STUDIO_PIXEL_SKIP", "1"] as const)
      : ([] as const)),
    ...(process.env.STUDIO_NO_SKIP === "1"
      ? (["--setenv", "STUDIO_NO_SKIP", "1"] as const)
      : ([] as const)),
    "/usr/bin/prlimit",
    `--nproc=${Math.max(32, Math.floor(limits.processes))}`,
    `--cpu=${cpuSeconds}`,
    `--fsize=${Math.floor(limits.output_file_bytes)}`,
    `--nofile=${Math.max(256, Math.floor(limits.open_files))}`,
    "--",
    "/usr/bin/taskset",
    "-c",
    coreList,
    "/usr/bin/node",
    "/runtime/worker.js",
  ];
}

function readProcChildren(pid: number, out: number[]): void {
  try {
    const taskDir = `/proc/${pid}/task`;
    for (const tid of fs.readdirSync(taskDir)) {
      const childrenPath = `${taskDir}/${tid}/children`;
      try {
        const text = fs.readFileSync(childrenPath, "utf8").trim();
        for (const token of text.split(/\s+/)) {
          if (!token) continue;
          const childPid = Number(token);
          if (Number.isInteger(childPid) && childPid > 0) {
            out.push(childPid);
            readProcChildren(childPid, out);
          }
        }
      } catch {
        /* task exited */
      }
    }
  } catch {
    /* process exited */
  }
}

function rssBytes(pid: number): number {
  try {
    const status = fs.readFileSync(`/proc/${pid}/status`, "utf8");
    const m = status.match(/VmRSS:\s+(\d+)\s+kB/);
    if (!m) return 0;
    return Number(m[1]) * 1024;
  } catch {
    return 0;
  }
}

export function processTreeRssBytes(rootPid: number): number {
  const pids = [rootPid];
  readProcChildren(rootPid, pids);
  let total = 0;
  for (const pid of pids) total += rssBytes(pid);
  return total;
}

function dirBytes(dir: string): number {
  let total = 0;
  const walk = (d: string): void => {
    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(d, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const full = path.join(d, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (entry.isFile()) {
        try {
          total += fs.statSync(full).size;
        } catch {
          /* racing file */
        }
      }
    }
  };
  walk(dir);
  return total;
}

function remainingPids(rootPid: number): number[] {
  const pids = [rootPid];
  readProcChildren(rootPid, pids);
  return pids.filter((pid) => {
    try {
      process.kill(pid, 0);
      return true;
    } catch {
      return false;
    }
  });
}

export async function runSandboxed(
  config: RendererConfig,
  spec: SandboxSpec,
  cancelPath: string,
): Promise<SandboxRunResult> {
  const args = [...buildBwrapArgs(config, spec)];
  const started = Date.now();
  const child = spawn(config.bwrap_path, args, {
    detached: true,
    stdio: ["ignore", "pipe", "pipe"],
    env: { PATH: "/usr/bin:/bin" },
  });
  let stdout = "";
  let stderr = "";
  child.stdout?.on("data", (d) => {
    stdout += String(d);
  });
  child.stderr?.on("data", (d) => {
    stderr += String(d);
  });
  let killedReason: string | null = null;
  let killedMessage: string | null = null;
  let killing = false;
  let peakRssBytes = 0;
  const limitBytes = config.limits.output_bytes;
  const memoryBytes = config.limits.memory_mb * 1024 * 1024;
  const killTree = (reason: string, message: string): void => {
    if (killedReason) return;
    killedReason = reason;
    killedMessage = message;
    killing = true;
    const pid = child.pid;
    if (pid !== undefined) {
      try {
        process.kill(-pid, "SIGKILL");
      } catch {
        try {
          child.kill("SIGKILL");
        } catch {
          /* already exited */
        }
      }
      setTimeout(() => {
        if (pid !== undefined) {
          for (const leftover of remainingPids(pid)) {
            try {
              process.kill(leftover, "SIGKILL");
            } catch {
              /* gone */
            }
          }
        }
      }, 200);
    }
  };
  const timer = setInterval(() => {
    if (child.pid === undefined) return;
    const elapsed = Date.now() - started;
    if (fs.existsSync(cancelPath)) {
      killTree("cancelled", "cancel marker present");
      return;
    }
    if (elapsed > config.limits.wall_timeout_ms) {
      killTree(
        "render_timeout",
        `job exceeded wall timeout ${config.limits.wall_timeout_ms} ms; if scene code runs an unbounded loop in update(t_ms) or setProgress, bound the iteration or add a termination condition`,
      );
      return;
    }
    const rss = processTreeRssBytes(child.pid);
    if (rss > peakRssBytes) peakRssBytes = rss;
    if (rss > memoryBytes) {
      killTree("limit_memory", `memory ${rss} bytes exceeded limit ${memoryBytes}`);
      return;
    }
    const bytes = dirBytes(spec.stagingDir);
    if (bytes > limitBytes) {
      killTree("limit_output", `output ${bytes} bytes exceeded limit ${limitBytes}`);
    }
  }, 100);
  const exit = await new Promise<{ code: number | null; signal: string | null }>((resolve) => {
    child.on("close", (code, signal) => resolve({ code, signal }));
  });
  clearInterval(timer);
  if (killing && child.pid !== undefined) {
    for (const leftover of remainingPids(child.pid)) {
      try {
        process.kill(leftover, "SIGKILL");
      } catch {
        /* gone */
      }
    }
  }
  return {
    exitCode: exit.code,
    signal: exit.signal,
    killedReason,
    killedMessage,
    stdout,
    stderr,
    wall_ms: Date.now() - started,
    peak_rss_bytes: peakRssBytes,
  };
}
