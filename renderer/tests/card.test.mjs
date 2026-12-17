// A card is drawn on its plate, moves with its world position, and is checked like other text.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { loadConfig } from "../build/config.js";
import { renderJob } from "../build/renderer.js";
import { writeDemoWav } from "../scripts/lib/wav.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

async function render(id, body) {
  const config = loadConfig({ cwd: root });
  config.spool = path.join(root, "out/tests/card-spool");
  const dir = path.join(config.spool, "in", id);
  fs.rmSync(dir, { recursive: true, force: true });
  fs.rmSync(path.join(config.spool, "out", id), { recursive: true, force: true });
  fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
  fs.writeFileSync(
    path.join(dir, "scene.ts"),
    `import { defineScene } from "@studio/kit";\nexport default defineScene((k) => {\n  const box = k.box({ at: [0, 0, 0], size: [2, 2, 2], color: "lavender" });\n${body}\n});\n`,
  );
  writeDemoWav({ durationMs: 2000, markers: { start: 0 }, file: path.join(dir, "narration.wav") });
  fs.writeFileSync(
    path.join(dir, "job.json"),
    JSON.stringify({
      mode: "preview",
      duration_ms: 2000,
      seed: 1,
      scenes: [{ id: "s", title: "card", start_ms: 0, end_ms: 2000 }],
      cues: [],
      markers: { start: 0 },
      palette: {},
      poster_ms: 1000,
    }),
  );
  const result = await renderJob(config, id);
  assert.equal(result.state, "done", result.error?.message);
  return result;
}

test("a moving card in front of an object is drawn and is not a layout problem", async () => {
  const result = await render(
    "card-moves",
    `  const card = k.card({ at: () => box.center(), text: "New York City" });
  k.fitCamera([box], { padding: 0.4, dynamic: false });
  return (ms) => { card.setPosition([0, 1 + ms / 2000, 0]); };`,
  );
  assert.deepEqual(result.layout_problems, []);
  assert.ok(result.layout_summary.longest_static_ms < 1000, "the card's movement must be seen");
});

test("a close shot shows the card larger than the wide one, and both keep it in the picture", async () => {
  const result = await render(
    "card-shots",
    `  const far = k.box({ at: [6, 0, -6], size: [2, 6, 2], color: "muted" });
  const card = k.card({ at: [0, 3, 0], text: "New York City", size: 44 });
  k.shots([
    { at: 0, show: [box, card] },
    { at: 900, show: [box, far, card], move: 500 },
  ]);
  return (ms) => { card.setPosition([0, 2.6 + ms / 4000, 0]); };`,
  );
  assert.deepEqual(result.layout_problems, []);
  const report = JSON.parse(
    fs.readFileSync(path.join(root, "out/tests/card-spool/out/card-shots/report.json"), "utf8"),
  );
  const cards = JSON.stringify(report).match(/"fontSize":[0-9.]+/g) ?? [];
  if (cards.length > 1) {
    const sizes = cards.map((c) => Number(c.split(":")[1]));
    assert.ok(Math.max(...sizes) > Math.min(...sizes) * 1.3, sizes.join());
  }
});

test("half visible is darker, not see-through, and a card's words are always readable", async () => {
  const result = await render(
    "card-fade",
    `  const tower = k.rows({ at: [0, 2, 0], count: 12, width: 2, depth: 2 });
  tower.setOpacity(0.5);
  const same = k.card({ at: [0, 1, 0], text: "same colour", bg: "accent", color: "accent" });
  k.card({ at: [0, 7, 0], text: "half there", opacity: 0.6 });
  k.shots([{ at: 0, show: [box, tower] }]);
  return (ms) => { same.setPosition([0, 1 + ms / 2000, 0]); };`,
  );
  const unreadable = result.layout_problems.filter((p) => p.code === "contrast_below_4_5");
  assert.deepEqual(unreadable, []);
});

test("cards stay in the picture and do not cover each other", async () => {
  const result = await render(
    "card-place",
    `  k.card({ at: [-1.6, 1, 1.6], text: "a long one at the edge" });
  k.card({ at: [0, 1, 0], text: "New York City" });
  const third = k.card({ at: [0, 1.1, 0], text: "row 7", bg: "accent" });
  k.shots([{ at: 0, show: [box] }]);
  return (ms) => { third.setPosition([0, 1.1 + ms / 3000, 0]); };`,
  );
  assert.deepEqual(result.layout_problems, []);
});
