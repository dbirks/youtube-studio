// Sandboxed worker: serves runtime + compiled scene on loopback, renders frames with
// Playwright/Chromium (own sandbox retained), streams MP4 to ffmpeg, analyses layout,
// and exports bounded artifacts to /out/export.

import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import type { Browser, BrowserContext, Page } from "playwright";
import type { LayoutFrameReport } from "./harness/analyze.js";
import { WORKER_PROGRESS_FILE, writeProgressFile } from "./heartbeat.js";
import { startStaticServer } from "./server.js";
import {
  computeMotionReport,
  frameCount,
  type JobJson,
  type MotionReport,
  motionFrameList,
  posterFrame,
  previewFrameList,
  sampledFrameList,
} from "./shared/job.js";

const FPS = 30;
const WIDTH = 1080;
const HEIGHT = 1920;
const inputDir = process.env.JOB_INPUT ?? "/input";
const sceneDir = process.env.SCENE_DIR ?? "/scene";
const runtimeDir = process.env.RUNTIME_DIR ?? "/runtime";
const nodeModules = process.env.RENDER_NODE_MODULES ?? "/render/node_modules";
const outStage = process.env.OUT_STAGE ?? "/out";
const outExport = process.env.OUT_EXPORT ?? "/out/export";
const outputLimitBytes = Number(process.env.OUTPUT_LIMIT_BYTES || "64000000");
const jobId = process.env.JOB_ID ?? "";

class AppError extends Error {
  readonly code: string;
  readonly sceneLine?: string;
  constructor(code: string, message: string, sceneLine?: string) {
    super(message);
    this.code = code;
    this.sceneLine = sceneLine;
  }
}

interface CaptureResult {
  png: string | null;
  same?: boolean;
  report?: LayoutFrameReport;
}

interface StudioPageApi {
  meta(): {
    width: number;
    height: number;
    fps: number;
    frames: number;
    markers: Record<string, number>;
    cues: { start_ms: number; end_ms: number; text: string }[];
    scenes: { id: string; title: string; start_ms: number; end_ms: number }[];
    gl: Record<string, string>;
  };
  renderAndCapture(
    frame: number,
    options: { scale: number; analyze: boolean; pixelSkip?: boolean },
  ): Promise<CaptureResult>;
  motionAt(frame: number): string;
  fingerprintCurrent(): string;
  profile(): Record<string, number>;
  audit(): { cspViolations: string[]; pageErrors: string[] };
  dispose(): void;
}

interface StudioWindow {
  __studio: StudioPageApi;
  __studioReady?: boolean;
  __studioError?: string;
}

const hrtimeMs = (): number => Number(process.hrtime.bigint()) / 1e6;

function pad4(n: number): string {
  return String(n).padStart(4, "0");
}

function decodeDataUrl(url: string): Buffer {
  const marker = "base64,";
  const idx = url.indexOf(marker);
  if (idx < 0) throw new Error("capture did not return a PNG data URL");
  return Buffer.from(url.slice(idx + marker.length), "base64");
}

function readChildrenOf(pid: number, out: number[]): void {
  try {
    for (const tid of fs.readdirSync(`/proc/${pid}/task`)) {
      try {
        const text = fs.readFileSync(`/proc/${pid}/task/${tid}/children`, "utf8").trim();
        for (const token of text.split(/\s+/)) {
          if (!token) continue;
          const child = Number(token);
          if (Number.isInteger(child) && child > 0) {
            out.push(child);
            readChildrenOf(child, out);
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

/** CPU time (ms) of this worker's whole process tree (Chromium, ffmpeg, node). */
function treeCpuMs(rootPid: number): number {
  const pids = [rootPid];
  readChildrenOf(rootPid, pids);
  let total = 0;
  for (const pid of pids) {
    try {
      const stat = fs.readFileSync(`/proc/${pid}/stat`, "utf8");
      const parts = stat.slice(stat.lastIndexOf(")") + 2).split(" ");
      total += (Number(parts[11]) + Number(parts[12])) * 10; // USER_HZ = 100
    } catch {
      /* exited */
    }
  }
  return total;
}

function staged(...parts: string[]): string {
  return path.join(outStage, ...parts);
}

function ensureDir(dir: string): void {
  fs.mkdirSync(dir, { recursive: true });
}

function writeStaged(relPath: string, data: string | Buffer): void {
  const file = staged(...relPath.split("/"));
  ensureDir(path.dirname(file));
  try {
    fs.writeFileSync(file, data);
  } catch (err) {
    const e = err as NodeJS.ErrnoException;
    if (e.code === "ENOSPC" || e.code === "EDQUOT" || /No space left/i.test(e.message)) {
      throw new AppError(
        "limit_output",
        `output exceeded the configured size limit (${outputLimitBytes} bytes): ${e.message}`,
      );
    }
    throw err;
  }
}

function dirSize(dir: string): number {
  let total = 0;
  if (!fs.existsSync(dir)) return 0;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (dir === outStage && entry.name === "export") continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) total += dirSize(full);
    else if (entry.isFile()) total += fs.statSync(full).size;
  }
  return total;
}

function copyDir(from: string, to: string): void {
  ensureDir(to);
  for (const entry of fs.readdirSync(from, { withFileTypes: true })) {
    const src = path.join(from, entry.name);
    const dst = path.join(to, entry.name);
    if (entry.isDirectory()) copyDir(src, dst);
    else if (entry.isFile()) fs.copyFileSync(src, dst);
  }
}

function exportArtifacts(): void {
  ensureDir(outExport);
  const framesDir = staged("frames");
  if (fs.existsSync(framesDir)) copyDir(framesDir, path.join(outExport, "frames"));
  for (const name of ["report.json", "video.mp4", "poster.png", "profile.json"]) {
    const src = staged(name);
    if (fs.existsSync(src)) fs.copyFileSync(src, path.join(outExport, name));
  }
}

function writeWorkerError(code: string, message: string, sceneLine?: string): void {
  try {
    ensureDir(outExport);
    fs.writeFileSync(
      path.join(outExport, "worker-error.json"),
      JSON.stringify({ code, message, scene_line: sceneLine, job_id: jobId }, null, 2),
    );
  } catch (err) {
    console.error("failed to write worker error:", err);
  }
}

function firstLine(message: string): string {
  return message.split("\n")[0]?.slice(0, 500) ?? message.slice(0, 500);
}

function classifyError(err: unknown): { code: string; message: string; sceneLine?: string } {
  if (err instanceof AppError)
    return { code: err.code, message: err.message, sceneLine: err.sceneLine };
  const message = err instanceof Error ? (err.stack ?? err.message) : String(err);
  if (/ENOSPC|EDQUOT|No space left/i.test(message))
    return { code: "limit_output", message: firstLine(message) };
  if (/index out of bounds|out of memory|OOM/i.test(message))
    return { code: "scene_runtime_error", message };
  if (/No usable sandbox|sandbox|Failed to start|bwrap/i.test(message)) {
    return { code: "sandbox_unavailable", message };
  }
  if (/scene runtime error/i.test(message)) return { code: "scene_runtime_error", message };
  if (/scene (build|contract|boot) error/i.test(message))
    return { code: "scene_boot_error", message };
  if (
    /Target crashed|Execution context was destroyed|page crashed|Target page, context or browser has been closed/i.test(
      message,
    )
  ) {
    return {
      code: "limit_cpu",
      message: `the scene page was terminated while running scene code (often an unbounded loop in update(t_ms), setProgress or scene build); bound the iteration or add a termination condition — ${firstLine(message)}`,
    };
  }
  return { code: "render_failed", message };
}

function parseProbeFacts(raw: string): Record<string, unknown> {
  const parsed = JSON.parse(raw) as {
    streams: { codec_type: string; [key: string]: unknown }[];
    format: { [key: string]: unknown };
  };
  const video: Record<string, unknown> = parsed.streams.find((s) => s.codec_type === "video") ?? {};
  const audio: Record<string, unknown> | null =
    parsed.streams.find((s) => s.codec_type === "audio") ?? null;
  return {
    width: video.width ?? null,
    height: video.height ?? null,
    codec: video.codec_name ?? null,
    profile: video.profile ?? null,
    pix_fmt: video.pix_fmt ?? null,
    r_frame_rate: video.r_frame_rate ?? null,
    avg_frame_rate: video.avg_frame_rate ?? null,
    nb_frames: video.nb_frames === undefined ? null : Number(video.nb_frames),
    nb_read_frames: video.nb_read_frames === undefined ? null : Number(video.nb_read_frames),
    video_duration: video.duration === undefined ? null : Number(video.duration),
    format_duration: Number(parsed.format.duration),
    format_name: parsed.format.format_name ?? null,
    bit_rate: Number(parsed.format.bit_rate),
    has_audio: !!audio,
    audio_codec: audio ? (audio.codec_name ?? null) : null,
    audio_sample_rate: audio ? Number(audio.sample_rate) : null,
    audio_channels: audio ? (audio.channels ?? null) : null,
    audio_duration: audio ? Number(audio.duration) : null,
  };
}

function probeMp4(file: string): Record<string, unknown> {
  const r = spawnSync(
    "/usr/bin/ffprobe",
    ["-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", file],
    { encoding: "utf8", maxBuffer: 16 * 1024 * 1024 },
  );
  if (r.status !== 0)
    throw new AppError("ffprobe_failed", `ffprobe failed: ${r.stderr?.slice(0, 500)}`);
  return parseProbeFacts(r.stdout);
}

type PlaywrightModule = typeof import("playwright");

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function closeWithTimeout(p: Promise<unknown>, ms = 2000): Promise<void> {
  await Promise.race([p.then(() => undefined), delay(ms)]);
}

async function main(): Promise<void> {
  const workerStart = hrtimeMs();
  const job = JSON.parse(fs.readFileSync(path.join(inputDir, "job.json"), "utf8")) as JobJson;
  if (job.mode !== "preview" && job.mode !== "final") {
    throw new AppError("invalid_job", `unsupported mode ${String(job.mode)}`);
  }
  const frames = frameCount(job.duration_ms, FPS);
  const sampledFrames = sampledFrameList(
    job,
    job.mode,
    FPS,
    Number(process.env.SAMPLE_INTERVAL_MS || 1000),
  );
  const sampledSet = new Set(sampledFrames);
  const previewFrames = previewFrameList(job, FPS);
  const motionFrames = motionFrameList(job, FPS, 500);
  const motionSet = new Set(motionFrames);
  const progressTotal = job.mode === "preview" ? previewFrames.length : frames;
  let lastProgressWrite = -Infinity;
  const reportProgress = (done: number, force = false): void => {
    const now = hrtimeMs();
    if (!force && now - lastProgressWrite < 250) return;
    lastProgressWrite = now;
    try {
      writeProgressFile(path.join(outExport, WORKER_PROGRESS_FILE), done, progressTotal);
    } catch {
      // Progress is advisory; a transient write failure must not stop rendering.
    }
  };
  reportProgress(0, true);
  const sampleReports = new Map<number, LayoutFrameReport>();
  const motionHashes = new Map<number, string>();

  const srv = await startStaticServer({ runtimeDir, inputDir, sceneDir });
  const pwUrl = pathToFileURL(path.join(nodeModules, "playwright", "index.js")).href;
  const pwModule = (await import(pwUrl)) as unknown as {
    chromium?: PlaywrightModule["chromium"];
    default?: PlaywrightModule;
  };
  const chromium = pwModule.chromium ?? pwModule.default?.chromium;
  if (!chromium) throw new AppError("render_failed", "playwright chromium export missing");

  let browser: Browser | null = null;
  let context: BrowserContext | null = null;
  let page: Page | null = null;
  const pageErrors: string[] = [];
  try {
    browser = await chromium.launch({
      headless: true,
      chromiumSandbox: true,
      args: [
        "--force-device-scale-factor=1",
        "--disable-background-timer-throttling",
        "--use-angle=swiftshader",
        "--enable-unsafe-swiftshader",
        "--disable-gpu",
        "--disable-dev-shm-usage",
      ],
    });
  } catch (err) {
    await srv.close().catch(() => {});
    const message = err instanceof Error ? err.message : String(err);
    if (/sandbox|No usable sandbox|Failed to start/i.test(message)) {
      throw new AppError("sandbox_unavailable", `Chromium sandbox could not start: ${message}`);
    }
    throw new AppError("browser_launch_failed", message);
  }

  const blockedRequests: string[] = [];
  try {
    context = await browser.newContext({
      viewport: { width: WIDTH, height: HEIGHT },
      deviceScaleFactor: 1,
      locale: "en-US",
    });
    await context.route("**/*", async (route) => {
      let allowed = false;
      try {
        allowed = new URL(route.request().url()).origin === srv.origin;
      } catch {
        allowed = false;
      }
      if (!allowed) {
        blockedRequests.push(route.request().url());
        try {
          await route.abort("blockedbyclient");
        } catch {
          /* already handled */
        }
        return;
      }
      try {
        await route.continue();
      } catch {
        /* page closed */
      }
    });
    page = await context.newPage();
    page.on("pageerror", (err) => pageErrors.push(String(err)));
    const pageLoadStart = hrtimeMs();
    await page.goto(`${srv.origin}/index.html`, { waitUntil: "load" });
    const loaded = await page
      .waitForFunction(
        () => {
          const w = window as unknown as StudioWindow;
          return w.__studioReady === true || !!w.__studioError;
        },
        { timeout: 30000 },
      )
      .then(() => true)
      .catch(() => false);
    if (!loaded) {
      throw new AppError("scene_boot_error", "render page did not become ready in 30 s");
    }
    const bootError = await page.evaluate(
      () => (window as unknown as StudioWindow).__studioError ?? null,
    );
    if (bootError) throw new AppError("scene_boot_error", String(bootError));

    const studioPage = page;
    if (process.env.STUDIO_NO_SKIP === "1") {
      await studioPage.evaluate(() => {
        (window as unknown as { __studioForceFull?: boolean }).__studioForceFull = true;
      });
    }
    const meta = await studioPage.evaluate(() =>
      (window as unknown as StudioWindow).__studio.meta(),
    );
    const gl = meta.gl;
    const pageLoadMs = +(hrtimeMs() - pageLoadStart).toFixed(1);

    const pixelSkip = process.env.STUDIO_PIXEL_SKIP === "1";
    const profiling = process.env.STUDIO_PROFILE === "1";
    let profEvalMs = 0;
    let profDecodeMs = 0;
    let profStdinMs = 0;
    let ffWallMs = 0;
    let ffCpuMs = 0;
    let ffCpuTimer: NodeJS.Timeout | null = null;

    async function capture(frame: number, scale: number, analyze: boolean): Promise<CaptureResult> {
      const mark = hrtimeMs();
      const result = await studioPage.evaluate(
        async (args: { frame: number; scale: number; analyze: boolean; pixelSkip: boolean }) => {
          const api = (window as unknown as StudioWindow).__studio;
          return api.renderAndCapture(args.frame, {
            scale: args.scale,
            analyze: args.analyze,
            pixelSkip: args.pixelSkip,
          });
        },
        { frame, scale, analyze, pixelSkip },
      );
      profEvalMs += hrtimeMs() - mark;
      return result;
    }

    async function fingerprintCurrent(): Promise<string> {
      return studioPage.evaluate(() =>
        (window as unknown as StudioWindow).__studio.fingerprintCurrent(),
      );
    }

    async function motionAt(frame: number): Promise<string> {
      return studioPage.evaluate(
        (f: number) => (window as unknown as StudioWindow).__studio.motionAt(f),
        frame,
      );
    }

    function recordMotion(frame: number, hash: string): void {
      if (motionSet.has(frame) && !motionHashes.has(frame)) motionHashes.set(frame, hash);
    }

    let timings: Record<string, number> = { page_load_ms: pageLoadMs };
    const renderStart = hrtimeMs();
    let framesRendered = 0;
    let probeFacts: Record<string, unknown> | null = null;

    if (job.mode === "preview") {
      let lastBuf: Buffer | null = null;
      for (const frame of previewFrames) {
        const result = await capture(frame, 0.5, true);
        const decodeMark = hrtimeMs();
        const buf: Buffer | null = result.same ? lastBuf : decodeDataUrl(result.png ?? "");
        profDecodeMs += hrtimeMs() - decodeMark;
        if (!buf) throw new AppError("render_failed", "identical-frame reuse before first frame");
        lastBuf = buf;
        writeStaged(`frames/frame-${pad4(frame)}.png`, buf);
        if (result.report) sampleReports.set(frame, { ...result.report, frame });
        const fp = await fingerprintCurrent();
        recordMotion(frame, fp);
        framesRendered++;
        reportProgress(framesRendered);
      }
      reportProgress(framesRendered, true);
      for (const frame of motionFrames) {
        if (motionHashes.has(frame)) continue;
        const hash = await motionAt(frame);
        motionHashes.set(frame, hash);
      }
    } else {
      const wavPath = path.join(inputDir, "narration.wav");
      if (!fs.existsSync(wavPath)) throw new AppError("invalid_job", "narration.wav missing");
      const outVideo = staged("video.mp4");
      const durationS = job.duration_ms / 1000;
      const ffArgs = [
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "-framerate",
        "30",
        "-i",
        "pipe:0",
        "-i",
        wavPath,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "17",
        "-pix_fmt",
        "yuv420p",
        "-r",
        "30",
        "-frames:v",
        String(frames),
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-ar",
        "48000",
        "-af",
        "apad",
        "-t",
        String(durationS),
        "-movflags",
        "+faststart",
        outVideo,
      ];
      const ff = spawn("/usr/bin/ffmpeg", ffArgs, { stdio: ["pipe", "ignore", "pipe"] });
      let ffStderr = "";
      const ffSpawnMark = hrtimeMs();
      ffCpuTimer = profiling
        ? setInterval(() => {
            try {
              const stat = fs.readFileSync(`/proc/${ff.pid}/stat`, "utf8");
              const parts = stat.slice(stat.lastIndexOf(")") + 2).split(" ");
              ffCpuMs = (Number(parts[11]) + Number(parts[12])) * 10;
            } catch {
              /* exited */
            }
          }, 250)
        : null;
      ff.stderr.on("data", (d) => {
        ffStderr += String(d);
      });
      ff.stdin.on("error", (err) => {
        if ((err as NodeJS.ErrnoException).code !== "EPIPE") ffStderr += String(err);
      });
      const ffDone = new Promise<{ code: number | null; signal: string | null }>((resolve) => {
        ff.on("close", (code, signal) => {
          ffWallMs = hrtimeMs() - ffSpawnMark;
          resolve({ code, signal });
        });
      });
      const posterIdx = posterFrame(job, FPS);
      let lastBuf: Buffer | null = null;
      try {
        for (let frame = 0; frame < frames; frame++) {
          const needsReport = sampledSet.has(frame);
          const result = await capture(frame, 1, needsReport);
          const decodeMark = hrtimeMs();
          let buf: Buffer | null;
          if (result.same) {
            buf = lastBuf;
          } else {
            buf = decodeDataUrl(result.png ?? "");
            lastBuf = buf;
          }
          profDecodeMs += hrtimeMs() - decodeMark;
          if (!buf) throw new AppError("render_failed", "identical-frame reuse before first frame");
          if (needsReport && result.report) sampleReports.set(frame, { ...result.report, frame });
          if (needsReport) writeStaged(`frames/frame-${pad4(frame)}.png`, buf);
          if (frame === posterIdx) writeStaged("poster.png", buf);
          if (motionSet.has(frame)) recordMotion(frame, await fingerprintCurrent());
          framesRendered++;
          reportProgress(framesRendered);
          const writeMark = hrtimeMs();
          if (!ff.stdin.write(buf)) {
            await new Promise<void>((resolve) => ff.stdin.once("drain", () => resolve()));
          }
          profStdinMs += hrtimeMs() - writeMark;
        }
        reportProgress(framesRendered, true);
        ff.stdin.end();
        const ffResult = await ffDone;
        if (ffCpuTimer) {
          clearInterval(ffCpuTimer);
          ffCpuTimer = null;
        }
        if (ffResult.code !== 0) {
          if (/No space left|ENOSPC/i.test(ffStderr)) {
            throw new AppError(
              "limit_output",
              `ffmpeg hit output limit: ${ffStderr.slice(0, 300)}`,
            );
          }
          throw new AppError(
            "ffmpeg_failed",
            `ffmpeg exit ${ffResult.code}: ${ffStderr.slice(0, 500)}`,
          );
        }
      } catch (err) {
        if (ffCpuTimer) {
          clearInterval(ffCpuTimer);
          ffCpuTimer = null;
        }
        ff.stdin.destroy();
        ff.kill("SIGKILL");
        await ffDone.catch(() => {});
        throw err;
      }
      probeFacts = probeMp4(outVideo);
      const checkProbe = (): void => {
        const factsNow = probeFacts;
        if (!factsNow) throw new AppError("ffprobe_failed", "ffprobe facts missing");
        const p = factsNow;
        const expectedDuration = job.duration_ms / 1000;
        const facts: [string, boolean, unknown][] = [
          ["width", p.width === WIDTH, p.width],
          ["height", p.height === HEIGHT, p.height],
          ["pix_fmt", p.pix_fmt === "yuv420p", p.pix_fmt],
          ["codec", p.codec === "h264", p.codec],
          ["r_frame_rate", p.r_frame_rate === "30/1", p.r_frame_rate],
          ["nb_frames", p.nb_frames === frames, p.nb_frames],
          [
            "duration_s",
            Math.abs(Number(p.format_duration) - expectedDuration) <= 0.08,
            p.format_duration,
          ],
          ["has_audio", p.has_audio === true, p.has_audio],
          ["audio_codec", p.audio_codec === "aac", p.audio_codec],
        ];
        const failed = facts
          .filter(([, ok]) => !ok)
          .map(([name, , value]) => `${name}=${String(value)}`);
        if (failed.length > 0) {
          throw new AppError("ffprobe_failed", `ffprobe checks failed: ${failed.join("; ")}`);
        }
      };
      checkProbe();
    }

    const renderEnd = hrtimeMs();
    const audit = await studioPage.evaluate(() =>
      (window as unknown as StudioWindow).__studio.audit(),
    );
    const motion: MotionReport = computeMotionReport(job, FPS, motionHashes, 500);
    const frameReports = [...sampleReports.values()].sort((a, b) => a.frame - b.frame);
    // An object cut at the picture edge is one fact for the whole shot that frames something
    // else, not one per frame: report it once per object, side and shot (the first frame of
    // the run, like the other problems' first occurrence).
    const layoutProblems: { frame: number; code: string; message: string; item?: string }[] = [];
    const cutReported = new Set<string>();
    for (const r of frameReports) {
      for (const p of r.problems) {
        if (p.code === "object_cut_at_edge") {
          const key = `${p.item}|${p.edge}|${r.shot ?? ""}`;
          if (cutReported.has(key)) continue;
          cutReported.add(key);
        }
        layoutProblems.push({
          frame: r.frame,
          code: p.code,
          message: p.message,
          item: p.item,
        });
      }
    }
    for (const problem of motion.problems) {
      layoutProblems.push({
        frame: -1,
        code: "no_motion_over_6s",
        message: problem,
        item: undefined,
      });
    }
    const shares = frameReports.map((r) => r.safe_area_share);
    const bboxShares = frameReports.map((r) => r.safe_area_bbox_share);
    const layoutSummary = {
      frames: frameReports.length,
      safe_area_share_min: shares.length ? Math.min(...shares) : 0,
      safe_area_share_mean: shares.length ? shares.reduce((a, b) => a + b, 0) / shares.length : 0,
      safe_area_share_max: shares.length ? Math.max(...shares) : 0,
      safe_area_bbox_share_min: bboxShares.length ? Math.min(...bboxShares) : 0,
      safe_area_bbox_share_max: bboxShares.length ? Math.max(...bboxShares) : 0,
      motion_ok: motion.ok,
      longest_static_ms: motion.longest_static_ms,
    };
    const msPerFrame = framesRendered > 0 ? (renderEnd - renderStart) / framesRendered : 0;
    timings = {
      ...timings,
      render_ms: +(renderEnd - renderStart).toFixed(1),
      frames_rendered: framesRendered,
      ms_per_frame: +msPerFrame.toFixed(1),
      worker_total_ms: +(hrtimeMs() - workerStart).toFixed(1),
    };
    if (profiling) {
      const pageProfile = await studioPage.evaluate(() =>
        (window as unknown as StudioWindow).__studio.profile(),
      );
      writeStaged(
        "profile.json",
        JSON.stringify(
          {
            job_id: jobId,
            pixel_skip: pixelSkip,
            page: pageProfile,
            worker: {
              frames_rendered: framesRendered,
              evaluate_ms: +profEvalMs.toFixed(1),
              decode_ms: +profDecodeMs.toFixed(1),
              ffmpeg_stdin_ms: +profStdinMs.toFixed(1),
              ffmpeg_wall_ms: +ffWallMs.toFixed(1),
              ffmpeg_cpu_ms: Math.round(ffCpuMs),
              process_tree_cpu_ms: Math.round(treeCpuMs(process.pid)),
              worker_total_ms: timings.worker_total_ms,
            },
            note: "phase ms are in-page; cpu times overlap wall time; ffmpeg runs concurrently with capture",
          },
          null,
          2,
        ),
      );
    }
    const reportJson: Record<string, unknown> = {
      contract: 1,
      job_id: jobId,
      mode: job.mode,
      fps: FPS,
      width: WIDTH,
      height: HEIGHT,
      duration_ms: job.duration_ms,
      frames,
      sampled_frames: job.mode === "preview" ? previewFrames : sampledFrames,
      problem_frames: frameReports,
      layout_problems: layoutProblems,
      layout_summary: layoutSummary,
      motion,
      audit: {
        blocked_requests: blockedRequests,
        csp_violations: audit.cspViolations,
        page_errors: [...pageErrors, ...audit.pageErrors],
      },
      gl,
      timings,
      ffprobe: probeFacts,
      outputs: {
        frames:
          job.mode === "preview"
            ? previewFrames.map((f) => `frames/frame-${pad4(f)}.png`)
            : [...sampleReports.keys()]
                .sort((a, b) => a - b)
                .map((f) => `frames/frame-${pad4(f)}.png`),
        poster: job.mode === "final" ? "poster.png" : null,
        video: job.mode === "final" ? "video.mp4" : null,
      },
    };
    writeStaged("report.json", JSON.stringify(reportJson, null, 2));
    const stagedBytes = dirSize(outStage);
    if (stagedBytes > outputLimitBytes) {
      throw new AppError(
        "limit_output",
        `staged output ${stagedBytes} bytes exceeds limit ${outputLimitBytes}`,
      );
    }
    exportArtifacts();
    await closeWithTimeout(context.close());
    await closeWithTimeout(browser.close());
    await srv.close().catch(() => {});
    process.exitCode = 0;
  } finally {
    if (browser) await closeWithTimeout(browser.close());
    await srv.close().catch(() => {});
  }
}

main()
  .then(() => process.exit(0))
  .catch((err) => {
    const info = classifyError(err);
    console.error(`${info.code}: ${info.message}`);
    writeWorkerError(info.code, info.message, info.sceneLine);
    process.exit(1);
  });
