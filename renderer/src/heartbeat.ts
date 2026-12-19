// Small, host-readable liveness and frame-progress files for render jobs.

import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

export const WORKER_PROGRESS_FILE = ".worker-progress.json";

export interface HeartbeatProgress {
  frames_done: number;
  frames_total: number;
}

function validCount(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

/** Atomically write the small JSON file shared by the worker and host. */
export function writeProgressFile(file: string, framesDone: number, framesTotal: number): void {
  if (!validCount(framesDone) || !validCount(framesTotal)) {
    throw new Error("heartbeat frame counts must be finite non-negative numbers");
  }
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const temporary = path.join(
    path.dirname(file),
    `.${path.basename(file)}.${process.pid}.${randomUUID()}.tmp`,
  );
  const payload = {
    timestamp: new Date().toISOString(),
    frames_done: framesDone,
    frames_total: framesTotal,
  };
  try {
    fs.writeFileSync(temporary, JSON.stringify(payload), "utf8");
    fs.renameSync(temporary, file);
  } finally {
    fs.rmSync(temporary, { force: true });
  }
}

/** Write the heartbeat that the backend reads from the job's .work directory. */
export function writeHeartbeat(workDir: string, framesDone: number, framesTotal: number): void {
  writeProgressFile(path.join(workDir, "progress.json"), framesDone, framesTotal);
}

/** Read the worker's latest frame counts without trusting partial JSON. */
export function readWorkerProgress(stagingDir: string): HeartbeatProgress | null {
  try {
    const raw = JSON.parse(
      fs.readFileSync(path.join(stagingDir, WORKER_PROGRESS_FILE), "utf8"),
    ) as Record<string, unknown>;
    if (!validCount(raw.frames_done) || !validCount(raw.frames_total)) return null;
    return { frames_done: raw.frames_done, frames_total: raw.frames_total };
  } catch {
    return null;
  }
}

/**
 * Remove workspaces left by a renderer that is not running this job now.
 *
 * The renderer contract has one host process. The active set prevents cleanup
 * from removing workspaces belonging to concurrent jobs in that process.
 */
export function cleanupStaleWorkDirs(
  spool: string,
  activeJobIds: ReadonlySet<string> = new Set(),
): void {
  const workRoot = path.join(spool, ".work");
  let entries: fs.Dirent[];
  try {
    entries = fs.readdirSync(workRoot, { withFileTypes: true });
  } catch {
    return;
  }
  for (const entry of entries) {
    if (!entry.isDirectory()) continue;
    const separator = entry.name.lastIndexOf("-");
    const jobId = separator > 0 ? entry.name.slice(0, separator) : entry.name;
    if (activeJobIds.has(jobId)) continue;
    fs.rmSync(path.join(workRoot, entry.name), { recursive: true, force: true });
  }
}
