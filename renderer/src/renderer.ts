// Host-side render orchestrator: spool contract, idempotency, cancellation, atomic output.

import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { compileScene, type SceneCompileError } from "./compile.js";
import { limitsForDuration, type RendererConfig } from "./config.js";
import {
  cleanupStaleWorkDirs,
  readWorkerProgress,
  WORKER_PROGRESS_FILE,
  writeHeartbeat,
} from "./heartbeat.js";
import {
  type InputHashes,
  type JobRead,
  JobValidationError,
  readJobInput,
  sha256File,
} from "./job.js";
import { runSandboxed, type SandboxRunResult, sandboxUnavailableMessage } from "./sandbox.js";
import { frameCount, previewFrameList } from "./shared/job.js";

export interface RenderError {
  code: string;
  message: string;
  scene_line?: string;
}

export interface OutputHashes {
  video_sha256: string | null;
  poster_sha256: string | null;
  report_sha256: string | null;
  frames: Record<string, string>;
}

export interface RenderHashes {
  input: InputHashes | null;
  input_sha256: string | null;
  output: OutputHashes | null;
}

export interface RenderTimings {
  total_ms: number;
  compile_ms: number | null;
  sandbox_wall_ms: number | null;
  page_load_ms: number | null;
  render_ms: number | null;
  frames_rendered: number | null;
  ms_per_frame: number | null;
  worker_total_ms: number | null;
  peak_rss_mb: number | null;
}

export interface RenderResult {
  contract: 1;
  job_id: string;
  mode: "preview" | "final" | null;
  state: "done" | "failed" | "cancelled";
  error: RenderError | null;
  hashes: RenderHashes;
  timings: RenderTimings;
  layout_problems: unknown[];
  layout_summary: Record<string, unknown> | null;
  ffprobe: Record<string, unknown> | null;
  report: string | null;
  outputs: { video: string | null; poster: string | null; frames: string[] };
}

type StoredReport = {
  timings?: Record<string, number>;
  layout_problems?: unknown[];
  layout_summary?: Record<string, unknown>;
  ffprobe?: Record<string, unknown> | null;
  outputs?: { frames?: string[]; poster?: string | null; video?: string | null };
};

function emptyTimings(): RenderTimings {
  return {
    total_ms: 0,
    compile_ms: null,
    sandbox_wall_ms: null,
    page_load_ms: null,
    render_ms: null,
    frames_rendered: null,
    ms_per_frame: null,
    worker_total_ms: null,
    peak_rss_mb: null,
  };
}

function frameNames(framesDir: string): string[] {
  if (!fs.existsSync(framesDir)) return [];
  return fs
    .readdirSync(framesDir)
    .filter((name) => name.endsWith(".png"))
    .sort();
}

function outputHashesFromDir(dir: string, mode: "preview" | "final"): OutputHashes {
  const videoPath = path.join(dir, "video.mp4");
  const posterPath = path.join(dir, "poster.png");
  const reportPath = path.join(dir, "report.json");
  const frames: Record<string, string> = {};
  for (const name of frameNames(path.join(dir, "frames"))) {
    frames[name] = sha256File(path.join(dir, "frames", name));
  }
  return {
    video_sha256: mode === "final" && fs.existsSync(videoPath) ? sha256File(videoPath) : null,
    poster_sha256: mode === "final" && fs.existsSync(posterPath) ? sha256File(posterPath) : null,
    report_sha256: fs.existsSync(reportPath) ? sha256File(reportPath) : null,
    frames,
  };
}

function hashesEqual(a: OutputHashes, b: OutputHashes): boolean {
  if (
    a.video_sha256 !== b.video_sha256 ||
    a.poster_sha256 !== b.poster_sha256 ||
    a.report_sha256 !== b.report_sha256
  ) {
    return false;
  }
  const keysA = Object.keys(a.frames).sort();
  const keysB = Object.keys(b.frames).sort();
  return (
    keysA.length === keysB.length &&
    keysA.every((key, i) => key === keysB[i] && a.frames[key] === b.frames[key])
  );
}

function readStoredResult(outDir: string): RenderResult | null {
  const file = path.join(outDir, "result.json");
  if (!fs.existsSync(file)) return null;
  try {
    return JSON.parse(fs.readFileSync(file, "utf8")) as RenderResult;
  } catch {
    return null;
  }
}

function storedResultValid(
  outDir: string,
  stored: RenderResult,
  inputSha: string,
  jobMode: "preview" | "final",
): boolean {
  if (stored?.hashes?.input_sha256 !== inputSha) return false;
  if (stored.state === "failed" || stored.state === "cancelled") return true;
  if (stored.state !== "done") return false;
  if (!stored.hashes.output) return false;
  const current = outputHashesFromDir(outDir, jobMode);
  return hashesEqual(stored.hashes.output, current);
}

function replaceOutDir(staging: string, outDir: string): void {
  fs.mkdirSync(path.dirname(outDir), { recursive: true });
  let backup: string | null = null;
  if (fs.existsSync(outDir)) {
    backup = path.join(
      path.dirname(outDir),
      `.old-${path.basename(outDir)}-${randomUUID().slice(0, 8)}`,
    );
    fs.renameSync(outDir, backup);
  }
  fs.renameSync(staging, outDir);
  if (backup && fs.existsSync(backup)) fs.rmSync(backup, { recursive: true, force: true });
}

function writeResult(staging: string, outDir: string, result: RenderResult): void {
  fs.writeFileSync(path.join(staging, "result.json"), JSON.stringify(result, null, 2));
  replaceOutDir(staging, outDir);
}

function trimMessage(message: string, max = 4000): string {
  return message.length > max ? `${message.slice(0, max)}\n… (truncated)` : message;
}

function makeBaseResult(
  jobId: string,
  input: InputHashes | null,
  inputSha: string | null,
): RenderResult {
  return {
    contract: 1,
    job_id: jobId,
    mode: null,
    state: "failed",
    error: null,
    hashes: { input, input_sha256: inputSha, output: null },
    timings: emptyTimings(),
    layout_problems: [],
    layout_summary: null,
    ffprobe: null,
    report: null,
    outputs: { video: null, poster: null, frames: [] },
  };
}

function failureFromCompile(
  jobId: string,
  job: JobRead,
  errors: SceneCompileError[],
  compileMs: number,
  totalMs: number,
): RenderResult {
  const first = errors[0];
  const result = makeBaseResult(jobId, job.hashes, job.inputSha256);
  result.mode = job.job.mode;
  result.state = "failed";
  result.error = {
    code: first.code,
    message: trimMessage(errors.map((e) => e.message).join("\n")),
    scene_line: first.scene_line,
  };
  result.timings.compile_ms = compileMs;
  result.timings.total_ms = totalMs;
  return result;
}

async function finalizeSuccess(
  staging: string,
  _outDir: string,
  jobId: string,
  job: JobRead,
  sandboxWallMs: number,
  compileMs: number,
  totalMs: number,
  sandboxPeakBytes: number,
): Promise<RenderResult> {
  const mode = job.job.mode;
  const reportPath = path.join(staging, "report.json");
  if (!fs.existsSync(reportPath)) {
    return failStaged(
      staging,
      jobId,
      job,
      "render_failed",
      "worker finished without report.json",
      compileMs,
      sandboxWallMs,
      totalMs,
      undefined,
      sandboxPeakBytes,
    );
  }
  let report: StoredReport;
  try {
    report = JSON.parse(fs.readFileSync(reportPath, "utf8")) as StoredReport;
  } catch (err) {
    return failStaged(
      staging,
      jobId,
      job,
      "render_failed",
      `report.json unreadable: ${String(err)}`,
      compileMs,
      sandboxWallMs,
      totalMs,
      undefined,
      sandboxPeakBytes,
    );
  }
  const frames = frameNames(path.join(staging, "frames"));
  const hasVideo = fs.existsSync(path.join(staging, "video.mp4"));
  const hasPoster = fs.existsSync(path.join(staging, "poster.png"));
  if (mode === "final" && (!hasVideo || !hasPoster || frames.length === 0)) {
    return failStaged(
      staging,
      jobId,
      job,
      "render_failed",
      "final output is missing video.mp4, poster.png or frames",
      compileMs,
      sandboxWallMs,
      totalMs,
      undefined,
      sandboxPeakBytes,
    );
  }
  if (mode === "preview" && frames.length === 0) {
    return failStaged(
      staging,
      jobId,
      job,
      "render_failed",
      "preview output has no frames",
      compileMs,
      sandboxWallMs,
      totalMs,
      undefined,
      sandboxPeakBytes,
    );
  }
  const result = makeBaseResult(jobId, job.hashes, job.inputSha256);
  result.mode = mode;
  result.state = "done";
  result.error = null;
  result.hashes.output = outputHashesFromDir(staging, mode);
  const rt = report.timings ?? {};
  result.timings = {
    total_ms: Math.round(totalMs),
    compile_ms: Math.round(compileMs),
    sandbox_wall_ms: Math.round(sandboxWallMs),
    page_load_ms: rt.page_load_ms ?? null,
    render_ms: rt.render_ms ?? null,
    frames_rendered: rt.frames_rendered ?? null,
    ms_per_frame: rt.ms_per_frame ?? null,
    worker_total_ms: rt.worker_total_ms ?? null,
    peak_rss_mb: Math.round((sandboxPeakBytes / 1048576) * 10) / 10,
  };
  result.layout_problems = report.layout_problems ?? [];
  result.layout_summary = report.layout_summary ?? null;
  result.ffprobe = report.ffprobe ?? null;
  result.report = "report.json";
  result.outputs = {
    video: mode === "final" ? "video.mp4" : null,
    poster: mode === "final" ? "poster.png" : null,
    frames: frames.map((name) => `frames/${name}`),
  };
  return result;
}

function failStaged(
  _staging: string,
  jobId: string,
  job: JobRead,
  code: string,
  message: string,
  compileMs: number,
  sandboxWallMs: number,
  totalMs: number,
  sceneLine?: string,
  peakRssBytes = 0,
): RenderResult {
  const result = makeBaseResult(jobId, job.hashes, job.inputSha256);
  result.mode = job.job.mode;
  result.state = "failed";
  result.error = { code, message: trimMessage(message), scene_line: sceneLine };
  result.timings.compile_ms = Math.round(compileMs);
  result.timings.sandbox_wall_ms = Math.round(sandboxWallMs);
  result.timings.total_ms = Math.round(totalMs);
  result.timings.peak_rss_mb =
    peakRssBytes > 0 ? Math.round((peakRssBytes / 1048576) * 10) / 10 : null;
  return result;
}

function readWorkerError(staging: string): RenderError | null {
  const file = path.join(staging, "worker-error.json");
  if (!fs.existsSync(file)) return null;
  try {
    const raw = JSON.parse(fs.readFileSync(file, "utf8")) as {
      code?: string;
      message?: string;
      scene_line?: string;
    };
    return {
      code: raw.code ?? "render_failed",
      message: trimMessage(raw.message ?? "worker reported an error"),
      scene_line: raw.scene_line,
    };
  } catch {
    return null;
  }
}

const hrtimeMs = (): number => Number(process.hrtime.bigint()) / 1e6;
const RENDER_FPS = 30;
const HEARTBEAT_INTERVAL_MS = 1000;
const activeJobs = new Map<string, number>();

function activeJobIds(): ReadonlySet<string> {
  return new Set(activeJobs.keys());
}

function activateJob(jobId: string): void {
  activeJobs.set(jobId, (activeJobs.get(jobId) ?? 0) + 1);
}

function deactivateJob(jobId: string): void {
  const count = activeJobs.get(jobId) ?? 0;
  if (count <= 1) activeJobs.delete(jobId);
  else activeJobs.set(jobId, count - 1);
}

function freshStaging(spool: string, jobId: string): string {
  const dir = path.join(spool, "out", `.tmp-${jobId}-${randomUUID().slice(0, 8)}`);
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

function resetStaging(staging: string): string {
  fs.rmSync(staging, { recursive: true, force: true });
  fs.mkdirSync(staging, { recursive: true });
  return staging;
}

function stageResultOnly(spool: string, jobId: string, result: RenderResult): void {
  const staging = freshStaging(spool, jobId);
  const outDir = path.join(spool, "out", jobId);
  writeResult(staging, outDir, result);
}

export async function renderJob(
  config: RendererConfig,
  jobId: string,
  options: { force?: boolean } = {},
): Promise<RenderResult> {
  const spool = config.spool;
  const started = hrtimeMs();
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(jobId)) {
    const result = makeBaseResult(jobId, null, null);
    result.error = {
      code: "invalid_job",
      message: `job_id "${jobId}" is not a safe directory name`,
    };
    return result;
  }
  cleanupStaleWorkDirs(spool, activeJobIds());
  const outDir = path.join(spool, "out", jobId);
  let job: JobRead;
  try {
    job = readJobInput(path.join(spool, "in", jobId), jobId);
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    const result = makeBaseResult(jobId, null, null);
    result.error = {
      code: err instanceof JobValidationError ? err.code : "invalid_job",
      message: trimMessage(message),
    };
    result.timings.total_ms = Math.round(hrtimeMs() - started);
    stageResultOnly(spool, jobId, result);
    return result;
  }
  if (!options.force) {
    const stored = readStoredResult(outDir);
    if (stored && storedResultValid(outDir, stored, job.inputSha256, job.job.mode)) {
      return stored;
    }
  }
  const cancelPath = path.join(spool, "cancel", jobId);
  if (fs.existsSync(cancelPath)) {
    const result = makeBaseResult(jobId, job.hashes, job.inputSha256);
    result.mode = job.job.mode;
    result.state = "cancelled";
    result.error = { code: "cancelled", message: "cancel marker present before start" };
    result.timings.total_ms = Math.round(hrtimeMs() - started);
    stageResultOnly(spool, jobId, result);
    return result;
  }
  const unavailable = sandboxUnavailableMessage(config);
  if (unavailable) {
    const result = makeBaseResult(jobId, job.hashes, job.inputSha256);
    result.mode = job.job.mode;
    result.state = "failed";
    result.error = { code: "sandbox_unavailable", message: trimMessage(unavailable) };
    result.timings.total_ms = Math.round(hrtimeMs() - started);
    stageResultOnly(spool, jobId, result);
    return result;
  }

  const compileStart = hrtimeMs();
  const compiled = compileScene(job.sceneSource, jobId);
  const compileMs = hrtimeMs() - compileStart;
  if (!compiled.ok) {
    const result = failureFromCompile(jobId, job, compiled.errors, compileMs, hrtimeMs() - started);
    stageResultOnly(spool, jobId, result);
    return result;
  }
  const workDir = path.join(spool, ".work", `${jobId}-${randomUUID().slice(0, 8)}`);
  fs.mkdirSync(workDir, { recursive: true });
  fs.writeFileSync(path.join(workDir, "scene.js"), compiled.js);
  const staging = freshStaging(spool, jobId);
  const framesTotal =
    job.job.mode === "preview"
      ? previewFrameList(job.job, RENDER_FPS).length
      : frameCount(job.job.duration_ms, RENDER_FPS);
  const updateHeartbeat = (): void => {
    const progress = readWorkerProgress(staging);
    writeHeartbeat(workDir, progress?.frames_done ?? 0, progress?.frames_total ?? framesTotal);
  };
  let sandboxResult: SandboxRunResult;
  let heartbeatTimer: NodeJS.Timeout | null = null;
  activateJob(jobId);
  try {
    updateHeartbeat();
    heartbeatTimer = setInterval(() => {
      try {
        updateHeartbeat();
      } catch {
        // A transient filesystem error must not kill the render; retry next tick.
      }
    }, HEARTBEAT_INTERVAL_MS);
    sandboxResult = await runSandboxed(
      { ...config, limits: limitsForDuration(config.limits, job.job.duration_ms) },
      { jobId, inputDir: job.dir, sceneDir: workDir, stagingDir: staging },
      cancelPath,
    );
  } finally {
    if (heartbeatTimer !== null) clearInterval(heartbeatTimer);
    deactivateJob(jobId);
    fs.rmSync(path.join(staging, WORKER_PROGRESS_FILE), { force: true });
    fs.rmSync(workDir, { recursive: true, force: true });
  }
  const elapsed = hrtimeMs() - started;

  if (sandboxResult.killedReason === "cancelled") {
    resetStaging(staging);
    const result = makeBaseResult(jobId, job.hashes, job.inputSha256);
    result.mode = job.job.mode;
    result.state = "cancelled";
    result.error = {
      code: "cancelled",
      message: "cancel marker observed; sandbox killed and partial output removed",
    };
    result.timings.compile_ms = Math.round(compileMs);
    result.timings.sandbox_wall_ms = sandboxResult.wall_ms;
    result.timings.total_ms = Math.round(elapsed);
    writeResult(staging, outDir, result);
    return result;
  }

  if (sandboxResult.killedReason) {
    resetStaging(staging);
    const result = failStaged(
      staging,
      jobId,
      job,
      sandboxResult.killedReason,
      sandboxResult.killedMessage ?? sandboxResult.killedReason,
      compileMs,
      sandboxResult.wall_ms,
      elapsed,
      undefined,
      sandboxResult.peak_rss_bytes,
    );
    writeResult(staging, outDir, result);
    return result;
  }

  const workerError = readWorkerError(staging);
  if (workerError) {
    resetStaging(staging);
    const result = failStaged(
      staging,
      jobId,
      job,
      workerError.code,
      workerError.message,
      compileMs,
      sandboxResult.wall_ms,
      elapsed,
      workerError.scene_line,
      sandboxResult.peak_rss_bytes,
    );
    writeResult(staging, outDir, result);
    return result;
  }

  if (sandboxResult.exitCode !== 0) {
    resetStaging(staging);
    const signal = sandboxResult.signal;
    const code = signal === "SIGXCPU" || signal === "SIGKILL" ? "limit_cpu" : "render_failed";
    const message =
      code === "limit_cpu"
        ? `sandbox process exceeded the ${config.limits.cpu_seconds}s CPU limit while running scene code (often an unbounded loop in update(t_ms), setProgress or scene build); bound the iteration or add a termination condition; worker exit ${sandboxResult.exitCode ?? "null"} signal ${signal ?? "none"}\n${sandboxResult.stderr.slice(-800)}`
        : `${code}: worker exit ${sandboxResult.exitCode ?? "null"} signal ${signal ?? "none"}\n${sandboxResult.stderr.slice(-800)}`;
    const result = failStaged(
      staging,
      jobId,
      job,
      code,
      message,
      compileMs,
      sandboxResult.wall_ms,
      elapsed,
      undefined,
      sandboxResult.peak_rss_bytes,
    );
    writeResult(staging, outDir, result);
    return result;
  }

  const result = await finalizeSuccess(
    staging,
    outDir,
    jobId,
    job,
    sandboxResult.wall_ms,
    compileMs,
    elapsed,
    sandboxResult.peak_rss_bytes,
  );
  if (result.state === "done") {
    writeResult(staging, outDir, result);
  } else {
    resetStaging(staging);
    writeResult(staging, outDir, result);
  }
  return result;
}

export interface SpoolRunSummary {
  processed: string[];
  results: RenderResult[];
}

export async function processSpoolOnce(config: RendererConfig): Promise<SpoolRunSummary> {
  cleanupStaleWorkDirs(config.spool, activeJobIds());
  const inDir = path.join(config.spool, "in");
  const ids = fs.existsSync(inDir)
    ? fs
        .readdirSync(inDir, { withFileTypes: true })
        .filter((e) => e.isDirectory() && !e.name.startsWith("."))
        .map((e) => e.name)
        .sort()
    : [];
  const processed: string[] = [];
  const results: RenderResult[] = [];
  let index = 0;
  const next = async (): Promise<void> => {
    while (index < ids.length) {
      const id = ids[index++];
      const result = await renderJob(config, id);
      processed.push(id);
      results.push(result);
    }
  };
  const workers = Math.max(1, Math.min(config.max_concurrent_jobs, ids.length || 1));
  await Promise.all(Array.from({ length: workers }, () => next()));
  return { processed, results };
}

export function jobSignature(inDir: string, jobId: string): string {
  const dir = path.join(inDir, jobId);
  const parts: string[] = [];
  for (const name of ["job.json", "scene.ts", "narration.wav"]) {
    try {
      const st = fs.statSync(path.join(dir, name));
      parts.push(`${name}:${st.size}:${st.mtimeMs}`);
    } catch {
      parts.push(`${name}:missing`);
    }
  }
  return parts.join("|");
}
