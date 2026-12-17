import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadConfig } from "../build/config.js";
import { writeDemoWav } from "../scripts/lib/wav.mjs";

export const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

export function testConfig(spool) {
  const config = loadConfig({ configPath: path.join(root, "config.json"), cwd: root, env: {} });
  config.spool = spool;
  config.browser_cache =
    process.env.PLAYWRIGHT_BROWSERS_PATH || path.join(os.homedir(), ".cache", "ms-playwright");
  return config;
}

export function makeSpool(name) {
  const dir = path.join(root, "out", "test-spool", name);
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(path.join(dir, "in"), { recursive: true });
  fs.mkdirSync(path.join(dir, "out"), { recursive: true });
  fs.mkdirSync(path.join(dir, "cancel"), { recursive: true });
  return dir;
}

export function writeJob(
  spool,
  id,
  {
    mode = "preview",
    duration_ms = 2000,
    seed = 11,
    scenes,
    cues = [],
    markers = {},
    palette,
    frames_ms,
    poster_ms,
    scene,
    assets = {},
  },
) {
  const dir = path.join(spool, "in", id);
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
  const job = {
    mode,
    duration_ms,
    seed,
    scenes: scenes ?? [{ id: "s1", title: `test ${mode}`, start_ms: 0, end_ms: duration_ms }],
    cues,
    markers,
    palette,
  };
  if (frames_ms !== undefined) job.frames_ms = frames_ms;
  if (poster_ms !== undefined) job.poster_ms = poster_ms;
  fs.writeFileSync(path.join(dir, "job.json"), JSON.stringify(job, null, 2));
  fs.writeFileSync(path.join(dir, "scene.ts"), scene);
  writeDemoWav({ durationMs: duration_ms, markers, file: path.join(dir, "narration.wav") });
  for (const [rel, content] of Object.entries(assets)) {
    const file = path.join(dir, "assets", rel);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, content);
  }
  fs.rmSync(path.join(spool, "out", id), { recursive: true, force: true });
  return dir;
}

export function simpleScene({ text = "simple box", move = false, extra = "" } = {}) {
  return `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  k.dottedGround({ center: [0, 0], radius: 6 });
  const box = k.box({ at: [0, 0, 0], size: [0.8, 0.8, 0.8], color: "lavender" });
  k.label({ at: () => box.top(), text: "${text}", size: 36 });
  ${extra}
  k.fitCamera([box], { padding: 0.32, dynamic: false });
  return (t) => {${move ? " box.setHeight(0.8 + 0.3 * k.ease(k.between(0, 1000)));" : ""} };
});
`;
}
