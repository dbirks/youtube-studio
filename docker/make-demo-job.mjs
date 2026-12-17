// Deployment verification helper (not part of the render path):
// create one demo job (renderer/demos/bars-units) in the spool directory so
// a renderer container can be checked end-to-end. Usage:
//   node make-demo-job.mjs [job-id]        (inside the renderer image)
//   node docker/make-demo-job.mjs [id]     (from the repo, needs the
//                                           renderer build: pnpm build first)
// The renderer watcher picks the job up from <spool>/in and writes results
// to <spool>/out/<job-id>.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = fs.existsSync(path.join(here, "demos")) ? here : path.resolve(here, "..", "renderer");
const { writeDemoWav } = await import(
  path.join(root, "scripts", "lib", "wav.mjs")
);

const spool = process.env.RENDERER_SPOOL ?? path.join(root, "out", "spool");
const jobId = process.argv[2] ?? "container-demo";
const demo = "bars-units";
const durationMs = 8000;
const markers = { start: 0, baseline: 800, bwrap: 2600, container: 4400, done: 8000 };
const cues = [
  { start_ms: 300, end_ms: 3500, text: "Measured capture cost per frame." },
  { start_ms: 3600, end_ms: 7750, text: "Units matter: milliseconds per frame." },
];

const inDir = path.join(spool, "in", jobId);
fs.rmSync(inDir, { recursive: true, force: true });
fs.mkdirSync(path.join(inDir, "assets"), { recursive: true });
fs.copyFileSync(path.join(root, "demos", demo, "scene.ts"), path.join(inDir, "scene.ts"));
writeDemoWav({ durationMs, markers, file: path.join(inDir, "narration.wav") });
fs.writeFileSync(
  path.join(inDir, "job.json"),
  JSON.stringify(
    {
      mode: "final",
      duration_ms: durationMs,
      seed: 20261217,
      scenes: [{ id: demo, title: `Demo - ${demo} container check`, start_ms: 0, end_ms: durationMs }],
      cues,
      markers,
      palette: {},
      poster_ms: 6500,
    },
    null,
    2,
  ),
);
console.log(`[make-demo-job] created ${inDir} (mode=final ${durationMs}ms)`);
