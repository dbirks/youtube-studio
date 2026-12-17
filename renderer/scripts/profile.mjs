// Render profiling: run final jobs with STUDIO_PROFILE=1 and print where the
// per-frame time goes (scene update, state hash, WebGL, overlay, composite,
// pixel hash, PNG encode, analyze, transfer, ffmpeg). Writes out/profile/<tag>.json.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadConfig } from "../build/config.js";
import { renderJob } from "../build/renderer.js";
import { writeDemoWav } from "./lib/wav.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const args = process.argv.slice(2);
const secondsIdx = args.indexOf("--seconds");
const seconds = secondsIdx >= 0 ? Number(args[secondsIdx + 1]) : 8;
const cpusIdx = args.indexOf("--cpus");
const cpus = cpusIdx >= 0 ? Number(args[cpusIdx + 1]) : null;
const pixelSkip = args.includes("--pixel-skip");
const noSkip = args.includes("--no-skip");
const tagIdx = args.indexOf("--tag");
const tag = tagIdx >= 0 ? args[tagIdx + 1] : "run";
const onlyIdx = args.indexOf("--only");
const only = onlyIdx >= 0 ? args[onlyIdx + 1] : null;

process.env.STUDIO_PROFILE = "1";
if (pixelSkip) process.env.STUDIO_PIXEL_SKIP = "1";
if (noSkip) process.env.STUDIO_NO_SKIP = "1";

const DEMOS = {
  "huge-table": {
    title: "Demo - huge table",
    duration_ms: 8000,
    poster_ms: 6500,
    markers: { start: 0, read_start: 1500, read_end: 5600, done: 8000 },
    cues: [
      { start_ms: 300, end_ms: 3500, text: "2,016 cells. The reader touches one row." },
      { start_ms: 3600, end_ms: 7750, text: "Row 59 fills left to right: 28 cells." },
    ],
  },
  "bars-units": {
    title: "Demo - bars units",
    duration_ms: 8000,
    poster_ms: 6500,
    markers: { start: 0, baseline: 800, bwrap: 2600, container: 4400, done: 8000 },
    cues: [
      { start_ms: 300, end_ms: 3500, text: "Measured capture cost per frame." },
      { start_ms: 3600, end_ms: 7750, text: "Units matter: milliseconds per frame." },
    ],
  },
};

const config = loadConfig({ configPath: path.join(root, "config.json"), cwd: root, env: {} });
config.spool = path.join(root, "out", "profile", "spool");
config.browser_cache =
  process.env.PLAYWRIGHT_BROWSERS_PATH || path.join(os.homedir(), ".cache", "ms-playwright");
if (cpus) config.limits.cpus = cpus;
fs.rmSync(config.spool, { recursive: true, force: true });
fs.mkdirSync(path.join(config.spool, "in"), { recursive: true });
fs.mkdirSync(path.join(config.spool, "out"), { recursive: true });
fs.mkdirSync(path.join(config.spool, "cancel"), { recursive: true });

const ids = Object.keys(DEMOS).filter((id) => !only || id === only);
const report = {
  tag,
  seconds,
  cpus: cpus ?? config.limits.cpus,
  pixel_skip: pixelSkip,
  no_skip: noSkip,
  jobs: {},
};
for (const id of ids) {
  const demo = DEMOS[id];
  const stretch = (seconds * 1000) / 8000;
  const durationMs = Math.round(demo.duration_ms * stretch);
  const markers = {};
  for (const name of Object.keys(demo.markers))
    markers[name] = Math.round(demo.markers[name] * stretch);
  const dir = path.join(config.spool, "in", id);
  fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
  fs.copyFileSync(path.join(root, "demos", id, "scene.ts"), path.join(dir, "scene.ts"));
  writeDemoWav({ durationMs, markers, file: path.join(dir, "narration.wav") });
  fs.writeFileSync(
    path.join(dir, "job.json"),
    JSON.stringify(
      {
        mode: "final",
        duration_ms: durationMs,
        seed: 20261217,
        scenes: [{ id, title: demo.title, start_ms: 0, end_ms: durationMs }],
        cues: demo.cues.map((c) => ({
          start_ms: Math.round(c.start_ms * stretch),
          end_ms: Math.round(c.end_ms * stretch),
          text: c.text,
        })),
        markers,
        palette: {},
        poster_ms: Math.round(demo.poster_ms * stretch),
      },
      null,
      2,
    ),
  );
  const started = Date.now();
  const result = await renderJob(config, id);
  const wallMs = Date.now() - started;
  if (result.state !== "done") {
    console.log(`${id}: FAILED ${result.error?.code}: ${result.error?.message?.slice(0, 300)}`);
    process.exitCode = 1;
    continue;
  }
  const profilePath = path.join(config.spool, "out", id, "profile.json");
  const profile = fs.existsSync(profilePath)
    ? JSON.parse(fs.readFileSync(profilePath, "utf8"))
    : null;
  const frames = result.timings.frames_rendered ?? 1;
  const page = profile?.page ?? {};
  const worker = profile?.worker ?? {};
  const pageSum = Object.entries(page)
    .filter(([k]) => k.endsWith("_ms"))
    .reduce((acc, [, v]) => acc + v, 0);
  const entry = {
    wall_ms: wallMs,
    total_ms: result.timings.total_ms,
    compile_ms: result.timings.compile_ms,
    sandbox_wall_ms: result.timings.sandbox_wall_ms,
    page_load_ms: result.timings.page_load_ms,
    render_ms: result.timings.render_ms,
    ms_per_frame: result.timings.ms_per_frame,
    peak_rss_mb: result.timings.peak_rss_mb,
    frames,
    full_frames: page.full_frames,
    skipped_frames: page.skipped_frames,
    same_frames: page.same_frames,
    page_phase_ms_per_frame: Object.fromEntries(
      Object.entries(page)
        .filter(([k]) => k.endsWith("_ms"))
        .map(([k, v]) => [k.replace("_ms", ""), +(v / frames).toFixed(2)]),
    ),
    page_phase_total_ms: +pageSum.toFixed(1),
    evaluate_ms_total: worker.evaluate_ms,
    evaluate_ms_per_frame: +(worker.evaluate_ms / frames).toFixed(2),
    transfer_estimate_ms_per_frame: +((worker.evaluate_ms - pageSum) / frames).toFixed(2),
    decode_ms_per_frame: +(worker.decode_ms / frames).toFixed(2),
    ffmpeg_stdin_ms_per_frame: +(worker.ffmpeg_stdin_ms / frames).toFixed(2),
    ffmpeg_wall_ms: worker.ffmpeg_wall_ms,
    ffmpeg_cpu_ms: worker.ffmpeg_cpu_ms,
    process_tree_cpu_ms: worker.process_tree_cpu_ms,
  };
  report.jobs[id] = entry;
  console.log(
    `\n=== ${id} (${seconds}s, cpus=${entry.cpus ?? cpus ?? config.limits.cpus}${pixelSkip ? ", pixel-skip" : ""}) ===\n` +
      `wall=${wallMs}ms render=${entry.render_ms}ms ms_per_frame=${entry.ms_per_frame} ` +
      `frames: full=${entry.full_frames} skipped=${entry.skipped_frames} same=${entry.same_frames}`,
  );
  for (const [k, v] of Object.entries(entry.page_phase_ms_per_frame)) {
    console.log(`  ${k.padEnd(16)} ${String(v).padStart(8)} ms/frame`);
  }
  console.log(
    `  transfer(est)   ${String(entry.transfer_estimate_ms_per_frame).padStart(8)} ms/frame` +
      `  decode ${entry.decode_ms_per_frame}  stdin ${entry.ffmpeg_stdin_ms_per_frame}`,
  );
  console.log(
    `  ffmpeg wall=${entry.ffmpeg_wall_ms}ms cpu=${entry.ffmpeg_cpu_ms}ms (concurrent with capture); tree cpu=${entry.process_tree_cpu_ms}ms`,
  );
}
const outPath = path.join(root, "out", "profile", `${tag}.json`);
fs.writeFileSync(outPath, JSON.stringify(report, null, 2));
console.log(`\nprofile: ${outPath}`);
