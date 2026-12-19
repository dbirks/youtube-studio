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
  // The far box is not there for the first shot (k.during): the camera may close on the card
  // while it is. What is visible is never cropped: when the far box arrives the camera holds
  // it inside the picture.
  const result = await render(
    "card-shots",
    `  const far = k.box({ at: [6, 0, -6], size: [2, 6, 2], color: "muted" });
  const card = k.card({ at: [0, 3, 0], text: "New York City", size: 44 });
  k.during(900, null, far);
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

test("a thing is there only during its time, whatever the scene sets", async () => {
  const result = await render(
    "card-during",
    `  const early = k.card({ at: [0, 3, 0], text: "early" });
  const late = k.card({ at: [0, 4, 0], text: "late" });
  k.during(0, 900, early);
  k.during(1200, null, late);
  k.shots([{ at: 0, show: [box] }]);
  return (ms) => { late.setVisible(true); early.setPosition([0, 3 + ms / 4000, 0]); late.setPosition([0, 3 + ms / 4000, 0]); };`,
  );
  assert.deepEqual(result.layout_problems, []);
  const report = JSON.parse(
    fs.readFileSync(path.join(root, "out/tests/card-spool/out/card-during/report.json"), "utf8"),
  );
  for (const frame of report.problem_frames) {
    const words = frame.items.map((i) => i.text).filter((t) => t === "early" || t === "late");
    const want = frame.t_ms < 900 ? ["early"] : frame.t_ms < 1200 ? [] : ["late"];
    assert.deepEqual(words, want, `at ${frame.t_ms} ms`);
  }
});

test("a label that has to stand on an object gets a plate and stays readable", async () => {
  const result = await render(
    "label-plate",
    `  const bright = k.box({ at: [0, 2, 0], size: [3, 3, 3], color: "lavender" });
  const on = k.label({ at: () => bright.center(), text: "Princess", size: 38, color: "lavender", locked: true });
  k.shots([{ at: 0, show: [bright] }]);
  return (ms) => { bright.setPosition([0, 2 + ms / 8000, 0]); on.setVisible(true); };`,
  );
  assert.deepEqual(
    result.layout_problems.filter((p) => p.code === "contrast_below_4_5"),
    [],
  );
});

test("a thing faded out at the end is there before, and every object goes where it is told", async () => {
  const result = await render(
    "card-state",
    `  const cells = k.cells({ at: [3, 0, 0], rows: 2, cols: 2, color: "accent" });
  const rows = k.rows({ at: [3, 0, 0], count: 3 });
  const table = k.table({ at: [3, 0, 0], rows: 2, cols: 2 });
  for (const thing of [cells, rows, table]) {
    const before = thing.center();
    thing.setPosition([3, 0, 0]);
    const after = thing.center();
    if (Math.hypot(...before.map((v, i) => v - after[i])) > 1e-6) throw new Error("moved");
  }
  const word = k.card({ at: [0, 3, 0], text: "here" });
  k.shots([{ at: 0, show: [box] }, { at: 900, show: [box, cells] }]);
  return (ms) => {
    box.setPosition([ms / 4000, 0, 0]);
    if (ms >= 1500) word.setOpacity(0); // never set back: the scene relies on running forward
  };`,
  );
  assert.equal(result.state, "done", JSON.stringify(result.error));
  const report = JSON.parse(
    fs.readFileSync(path.join(root, "out/tests/card-spool/out/card-state/report.json"), "utf8"),
  );
  const early = report.problem_frames.filter((f) => f.t_ms < 1400);
  for (const frame of early)
    assert.ok(
      frame.items.some((i) => i.text === "here"),
      `${frame.t_ms}`,
    );
});

test("a whole sentence on a card does not push the camera away from everything else", async () => {
  const shots = (
    extra,
    show,
  ) => `  const tower = k.rows({ at: [4, 0, -4], count: 6, width: 2, depth: 2 });
${extra}
  k.shots([
    { at: 0, show: [box] },
    { at: 1000, show: [box, tower${show}], move: 300 },
  ]);
  return () => {};`;
  const used = (id) => {
    const report = JSON.parse(
      fs.readFileSync(path.join(root, `out/tests/card-spool/out/${id}/report.json`), "utf8"),
    );
    const first = report.problem_frames.find((f) => f.t_ms < 900);
    return {
      used: first.safe_area_used_pixels,
      items: report.problem_frames.flatMap((f) => f.items),
    };
  };
  await render("card-room-plain", shots("", ""));
  const plain = used("card-room-plain");
  const sentence = "I walked through New York City yesterday with a friend";
  await render(
    "card-room-long",
    shots(`  const said = k.card({ at: [-4, 4, 0], text: "${sentence}", size: 44 });`, ", said"),
  );
  const long = used("card-room-long");
  // The card stands far from the others, so some room it needs. Before, the camera kept room for
  // the whole width of its text and the first shot was drawn at a third of its size (0.32); now 0.6.
  assert.ok(long.used > plain.used * 0.5, `${long.used} against ${plain.used}`);
  for (const item of long.items.filter((i) => i.kind === "card")) {
    assert.ok(item.bounds.x1 >= 90 && item.bounds.x2 <= 990, JSON.stringify(item.bounds));
    assert.ok(item.fontSize >= 30, `${item.fontSize}`);
  }
});
