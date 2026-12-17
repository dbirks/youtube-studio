// Render the demo scenes end-to-end through the production spool contract.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadConfig } from "../build/config.js";
import { renderJob } from "../build/renderer.js";
import { writeDemoWav } from "./lib/wav.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const args = process.argv.slice(2);
const preview = args.includes("--preview");
const onlyIdx = args.indexOf("--only");
const only = onlyIdx >= 0 ? args[onlyIdx + 1] : null;
// --seconds N stretches the demos: some faults only appear after several hundred frames.
const secondsIdx = args.indexOf("--seconds");
const seconds = secondsIdx >= 0 ? Number(args[secondsIdx + 1]) : 8;

const DEMOS = [
  {
    id: "find-one-row",
    title: "Demo - one email address among ten million rows",
    duration_ms: 26000,
    poster_ms: 23500,
    markers: {
      ask: 0,
      scan: 2600,
      silly: 8200,
      list: 11400,
      middle: 15400,
      back: 18000,
      note: 21000,
    },
    cues: [
      { start_ms: 200, end_ms: 2500, text: "You ask for one email address." },
      { start_ms: 2700, end_ms: 5300, text: "Without help, the database" },
      { start_ms: 5300, end_ms: 8000, text: "reads all ten million rows." },
      { start_ms: 8300, end_ms: 11100, text: "Silly: the answer never moves." },
      { start_ms: 11500, end_ms: 15200, text: "So it keeps a smaller list, in order." },
      { start_ms: 15500, end_ms: 17800, text: "It opens the list in the middle." },
      { start_ms: 18100, end_ms: 20800, text: "Too far? Back half the way." },
      { start_ms: 21100, end_ms: 23300, text: "Soon it has the note," },
      { start_ms: 23400, end_ms: 25800, text: "and reads exactly one row." },
    ],
  },
  {
    id: "huge-table",
    title: "Demo - huge table, one tiny row read",
    duration_ms: 8000,
    poster_ms: 6500,
    markers: { start: 0, read_start: 1500, read_end: 5600, done: 8000 },
    cues: [
      { start_ms: 300, end_ms: 3500, text: "2,016 cells. The reader touches one row." },
      { start_ms: 3600, end_ms: 7750, text: "Row 59 fills left to right: 28 cells." },
    ],
  },
  {
    id: "hash-collision",
    title: "Demo - three tokens hashed into rows, one collision",
    duration_ms: 8000,
    poster_ms: 6600,
    markers: { start: 0, gamma: 1200, token: 2600, owl: 4000, collision: 5600, done: 8000 },
    cues: [
      { start_ms: 300, end_ms: 3500, text: "Three tokens, hashed mod eight." },
      { start_ms: 3600, end_ms: 7750, text: "Gamma and token land on row 2 together." },
    ],
  },
  {
    id: "fan-vs-one",
    title: "Demo - one column to every layer vs one arrow to one layer",
    duration_ms: 8000,
    poster_ms: 6600,
    markers: { start: 0, fan: 900, fan_done: 3800, one: 4700, done: 8000 },
    cues: [
      { start_ms: 300, end_ms: 3500, text: "One column can feed every layer." },
      { start_ms: 3600, end_ms: 7750, text: "One arrow reaches only one layer." },
    ],
  },
  {
    id: "bars-units",
    title: "Demo - bar comparison with measured ms/frame",
    duration_ms: 8000,
    poster_ms: 6500,
    markers: { start: 0, baseline: 800, bwrap: 2600, container: 4400, done: 8000 },
    cues: [
      { start_ms: 300, end_ms: 3500, text: "Measured capture cost per frame." },
      { start_ms: 3600, end_ms: 7750, text: "Units matter: milliseconds per frame." },
    ],
  },
];

const config = loadConfig({ cwd: root });
config.spool = path.join(root, seconds === 8 ? "out/demos/spool" : "out/demos/spool-long");
const mode = preview ? "preview" : "final";
const selected = DEMOS.filter((d) => !only || d.id === only);
let failures = 0;
for (const demo of selected) {
  const stretch = (seconds * 1000) / demo.duration_ms;
  demo.duration_ms = Math.round(demo.duration_ms * stretch);
  demo.poster_ms = Math.round(demo.poster_ms * stretch);
  for (const name of Object.keys(demo.markers)) {
    demo.markers[name] = Math.round(demo.markers[name] * stretch);
  }
  for (const cue of demo.cues) {
    cue.start_ms = Math.round(cue.start_ms * stretch);
    cue.end_ms = Math.round(cue.end_ms * stretch);
  }
}

for (const demo of selected) {
  const inDir = path.join(config.spool, "in", demo.id);
  const outDir = path.join(config.spool, "out", demo.id);
  fs.rmSync(inDir, { recursive: true, force: true });
  fs.rmSync(outDir, { recursive: true, force: true });
  fs.mkdirSync(path.join(inDir, "assets"), { recursive: true });
  fs.copyFileSync(path.join(root, "demos", demo.id, "scene.ts"), path.join(inDir, "scene.ts"));
  writeDemoWav({
    durationMs: demo.duration_ms,
    markers: demo.markers,
    file: path.join(inDir, "narration.wav"),
  });
  fs.writeFileSync(
    path.join(inDir, "job.json"),
    JSON.stringify(
      {
        mode,
        duration_ms: demo.duration_ms,
        seed: 20261217,
        scenes: [{ id: demo.id, title: demo.title, start_ms: 0, end_ms: demo.duration_ms }],
        cues: demo.cues,
        markers: demo.markers,
        palette: {},
        poster_ms: demo.poster_ms,
      },
      null,
      2,
    ),
  );
  console.log(`\n=== ${demo.id} (${mode}) ===`);
  const result = await renderJob(config, demo.id);
  console.log(
    `state=${result.state} error=${result.error ? `${result.error.code}: ${result.error.message.split("\n")[0]}` : "none"} total_ms=${result.timings.total_ms} render_ms=${result.timings.render_ms} ms_per_frame=${result.timings.ms_per_frame}`,
  );
  const summary = result.layout_summary ?? {};
  console.log(
    `layout: problems=${result.layout_problems.length} min_share=${(summary.safe_area_share_min ?? 0).toFixed(3)} mean_share=${(summary.safe_area_share_mean ?? 0).toFixed(3)} bbox_min=${(summary.safe_area_bbox_share_min ?? 0).toFixed(3)} motion_ok=${summary.motion_ok} longest_static_ms=${summary.longest_static_ms}`,
  );
  if (result.layout_problems.length > 0) {
    for (const p of result.layout_problems.slice(0, 12)) {
      console.log(`  layout problem: frame=${p.frame} ${p.code}: ${p.message}`);
    }
  }
  if (result.ffprobe) {
    console.log(
      `ffprobe: ${result.ffprobe.width}x${result.ffprobe.height} ${result.ffprobe.codec}/${result.ffprobe.pix_fmt} ${result.ffprobe.r_frame_rate} frames=${result.ffprobe.nb_frames} audio=${result.ffprobe.audio_codec}`,
    );
  }
  if (result.state !== "done") failures++;
  if (result.layout_problems.length > 0) failures++;
  if (result.state === "done" && !preview) {
    const p = result.layout_summary ?? {};
    if (p.motion_ok !== true) failures++;
    const f = result.ffprobe ?? {};
    if (
      f.width !== 1080 ||
      f.height !== 1920 ||
      f.r_frame_rate !== "30/1" ||
      f.nb_frames !== Math.round((demo.duration_ms * 30) / 1000) ||
      f.has_audio !== true
    ) {
      failures++;
      console.log("  ffprobe verification failed");
    }
    const video = path.join(outDir, "video.mp4");
    const poster = path.join(outDir, "poster.png");
    const framesDir = path.join(outDir, "frames");
    console.log(`video: ${video}`);
    console.log(`poster: ${poster}`);
    console.log(`frames: ${framesDir} (${fs.readdirSync(framesDir).join(", ")})`);
  } else if (result.state === "done" && preview) {
    const framesDir = path.join(outDir, "frames");
    console.log(
      `preview frames: ${path.join(framesDir, "...")} (${fs.readdirSync(framesDir).join(", ")})`,
    );
  }
}
if (failures > 0) {
  console.log(`\nDEMO FAILURES: ${failures}`);
  process.exit(1);
}
console.log("\nALL DEMOS PASSED");
