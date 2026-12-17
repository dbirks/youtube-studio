// Measure final render wall time with one job and with two jobs at once.

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadConfig } from "../build/config.js";
import { renderJob } from "../build/renderer.js";
import { writeDemoWav } from "./lib/wav.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const spool = path.join(root, "out", "bench", "spool");
fs.rmSync(path.join(root, "out", "bench"), { recursive: true, force: true });
fs.mkdirSync(path.join(spool, "in"), { recursive: true });
fs.mkdirSync(path.join(spool, "out"), { recursive: true });
fs.mkdirSync(path.join(spool, "cancel"), { recursive: true });
const config = loadConfig({ configPath: path.join(root, "config.json"), cwd: root, env: {} });
config.spool = spool;
config.browser_cache =
  process.env.PLAYWRIGHT_BROWSERS_PATH || path.join(os.homedir(), ".cache", "ms-playwright");

const sceneSource = fs.readFileSync(path.join(root, "demos", "bars-units", "scene.ts"), "utf8");
const markers = { start: 0, baseline: 300, bwrap: 800, container: 1300, done: 2000 };
const durationMs = 2000;

function writeBenchJob(id) {
  const dir = path.join(spool, "in", id);
  fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
  fs.writeFileSync(path.join(dir, "scene.ts"), sceneSource);
  writeDemoWav({ durationMs, markers, file: path.join(dir, "narration.wav") });
  fs.writeFileSync(
    path.join(dir, "job.json"),
    JSON.stringify(
      {
        mode: "final",
        duration_ms: durationMs,
        seed: 20261217,
        scenes: [{ id, title: "Bench - bars units", start_ms: 0, end_ms: durationMs }],
        cues: [
          { start_ms: 200, end_ms: 950, text: "Measured capture cost per frame." },
          { start_ms: 1100, end_ms: 1950, text: "Units matter: milliseconds per frame." },
        ],
        markers,
        palette: {},
        poster_ms: 1200,
      },
      null,
      2,
    ),
  );
}

const rows = [];
async function timedRun(label, ids) {
  const start = Date.now();
  const results = await Promise.all(ids.map((id) => renderJob(config, id)));
  const wallMs = Date.now() - start;
  const row = {
    label,
    jobs: ids.length,
    wall_ms: wallMs,
    per_job: results.map((r) => ({
      job_id: r.job_id,
      state: r.state,
      error: r.error?.code ?? null,
      total_ms: r.timings.total_ms,
      sandbox_wall_ms: r.timings.sandbox_wall_ms,
      render_ms: r.timings.render_ms,
      ms_per_frame: r.timings.ms_per_frame,
      peak_rss_mb: r.timings.peak_rss_mb,
    })),
  };
  rows.push(row);
  console.log(
    `${label}: wall=${wallMs} ms jobs=${ids.length} ` +
      results
        .map(
          (r) => `${r.job_id}:${r.state}/${r.timings.total_ms}ms(rss=${r.timings.peak_rss_mb}MB)`,
        )
        .join(" "),
  );
}

writeBenchJob("one-solo");
await timedRun("1 job", ["one-solo"]);
writeBenchJob("two-a");
writeBenchJob("two-b");
await timedRun("2 jobs concurrently", ["two-a", "two-b"]);

const report = {
  generatedAt: new Date().toISOString(),
  job: { duration_ms: durationMs, frames: 60, mode: "final", scene: "demos/bars-units/scene.ts" },
  limits: config.limits,
  rows,
};
fs.writeFileSync(path.join(root, "out", "bench", "bench.json"), JSON.stringify(report, null, 2));
console.log(`report: ${path.join(root, "out", "bench", "bench.json")}`);
const failed = rows.some((row) => row.per_job.some((j) => j.state !== "done"));
process.exitCode = failed ? 1 : 0;
