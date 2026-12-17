// k.words: reading order, shrink-then-wrap, whole-unit separation, mark, gap, wordAt, report items, skip.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { compileScene } from "../build/compile.js";
import { loadConfig } from "../build/config.js";
import { renderJob } from "../build/renderer.js";
import { writeDemoWav } from "../scripts/lib/wav.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

async function renderWords(id, body, opts = {}) {
  const durationMs = opts.durationMs ?? 1200;
  const framesMs = opts.framesMs ?? [500];
  const config = loadConfig({ cwd: root });
  config.spool = path.join(root, "out/tests/words-spool");
  const dir = path.join(config.spool, "in", id);
  fs.rmSync(dir, { recursive: true, force: true });
  fs.rmSync(path.join(config.spool, "out", id), { recursive: true, force: true });
  fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
  fs.writeFileSync(
    path.join(dir, "scene.ts"),
    `import { defineScene } from "@studio/kit";\nexport default defineScene((k) => {\n${body}\n});\n`,
  );
  writeDemoWav({ durationMs, markers: {}, file: path.join(dir, "narration.wav") });
  fs.writeFileSync(
    path.join(dir, "job.json"),
    JSON.stringify({
      mode: "preview",
      duration_ms: durationMs,
      seed: 1,
      scenes: [{ id: "s", title: id, start_ms: 0, end_ms: durationMs }],
      cues: [],
      markers: {},
      palette: {},
      frames_ms: framesMs,
    }),
  );
  const result = await renderJob(config, id);
  assert.equal(result.state, "done", JSON.stringify(result.error));
  const report = JSON.parse(
    fs.readFileSync(path.join(config.spool, "out", id, "report.json"), "utf8"),
  );
  return { result, report };
}

function overlapArea(a, b) {
  const ox = Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1);
  const oy = Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1);
  return ox > 0 && oy > 0 ? ox * oy : 0;
}

test("order is kept at an isometric angle and report items share a groupId in reading order", async () => {
  const { result, report } = await renderWords(
    "words-iso",
    `  const box = k.box({ at: [0, 0, 0], size: [1.5, 1, 1.5], color: "muted" });
  k.words({ at: [0, 3, 0], text: ["QA 76.73", "Knuth,", "Donald E.", "Shelf 4B"], size: 46 });
  k.fitCamera([box], { azimuth: 45, elevation: 35.264, padding: 0.3, dynamic: false });
  return () => {};`,
  );
  assert.deepEqual(result.layout_problems, []);
  const items = report.problem_frames[0].items.filter((it) => it.kind === "words");
  assert.deepEqual(
    items.map((it) => it.text),
    ["QA 76.73", "Knuth,", "Donald E.", "Shelf 4B"],
  );
  const groupIds = new Set(items.map((it) => it.groupId));
  assert.equal(groupIds.size, 1);
  assert.ok(items[0].groupId);
  for (let i = 1; i < items.length; i++) {
    assert.ok(
      Math.abs(items[i].bounds.y1 - items[0].bounds.y1) < 0.5,
      "tiles must sit upright on one line",
    );
    assert.ok(items[i].bounds.x1 > items[i - 1].bounds.x2, "tiles must stay in reading order");
  }
});

test("two k.words lines close together separate as whole units and never mix", async () => {
  const { result, report } = await renderWords(
    "words-two-lines",
    `  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1], color: "muted" });
  const a = k.words({ at: [0, 2.1, 0], text: "Catalog entry Atlas of Maps", size: 46 });
  const b = k.words({ at: [0, 2.0, 0], text: "Archive shelf European Atlases 1904", size: 46 });
  k.shots([{ at: 0, show: [box, a, b] }]);
  return () => {};`,
  );
  assert.deepEqual(result.layout_problems, []);
  const items = report.problem_frames[0].items.filter((it) => it.kind === "words");
  assert.equal(items.length, 10);
  const groups = new Map();
  for (const it of items) {
    const list = groups.get(it.groupId) ?? [];
    list.push(it);
    groups.set(it.groupId, list);
  }
  assert.equal(groups.size, 2);
  const [first, second] = [...groups.values()];
  assert.deepEqual(
    first.map((i) => i.text),
    ["Catalog", "entry", "Atlas", "of", "Maps"],
  );
  assert.deepEqual(
    second.map((i) => i.text),
    ["Archive", "shelf", "European", "Atlases", "1904"],
  );
  const firstMaxY = Math.max(...first.map((i) => i.bounds.y2));
  const secondMinY = Math.min(...second.map((i) => i.bounds.y1));
  const secondMaxY = Math.max(...second.map((i) => i.bounds.y2));
  const firstMinY = Math.min(...first.map((i) => i.bounds.y1));
  assert.ok(firstMaxY < secondMinY || secondMaxY < firstMinY, "lines must separate without mixing");
  for (let i = 0; i < items.length; i++) {
    for (let j = i + 1; j < items.length; j++) {
      assert.equal(overlapArea(items[i].bounds, items[j].bounds), 0);
    }
  }
});

test("too long line shrinks to readable minimum first, then breaks into lines in reading order", async () => {
  const { result: shrinkRes, report: shrinkRep } = await renderWords(
    "words-shrink",
    `  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1] });
  const w = k.words({ at: [0, 2, 0], text: "Central Library Reference Desk", size: 56 });
  k.shots([{ at: 0, show: [box, w] }]);
  return () => {};`,
  );
  assert.deepEqual(shrinkRes.layout_problems, []);
  const shrinkItems = shrinkRep.problem_frames[0].items.filter((it) => it.kind === "words");
  assert.equal(shrinkItems.length, 4);
  assert.ok(
    shrinkItems[0].fontSize < 56 && shrinkItems[0].fontSize >= 34,
    `${shrinkItems[0].fontSize}`,
  );
  for (const it of shrinkItems) {
    assert.ok(Math.abs(it.bounds.y1 - shrinkItems[0].bounds.y1) < 0.5, "shrunk line fits on 1 row");
  }

  const longWords = [
    "Reference",
    "Department",
    "Microfilm",
    "Periodicals",
    "Special",
    "Collections",
    "Reading",
    "Room",
    "Basement",
    "Annex",
  ];
  const { result: wrapRes, report: wrapRep } = await renderWords(
    "words-wrap",
    `  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1] });
  const w = k.words({ at: [0, 2, 0], text: ${JSON.stringify(longWords)}, size: 52 });
  k.shots([{ at: 0, show: [box, w] }]);
  return () => {};`,
  );
  assert.deepEqual(wrapRes.layout_problems, []);
  const wrapItems = wrapRep.problem_frames[0].items.filter((it) => it.kind === "words");
  assert.deepEqual(
    wrapItems.map((it) => it.text),
    longWords,
  );
  assert.ok(
    Math.abs(wrapItems[0].fontSize - 34) < 0.2,
    `expected min size 34, got ${wrapItems[0].fontSize}`,
  );
  const rowYs = [...new Set(wrapItems.map((it) => Math.round(it.bounds.y1)))];
  assert.ok(rowYs.length >= 2, "must break into multiple lines");
  for (let i = 1; i < wrapItems.length; i++) {
    const prev = wrapItems[i - 1].bounds;
    const cur = wrapItems[i].bounds;
    const sameRow = Math.abs(cur.y1 - prev.y1) < 0.5;
    if (sameRow) assert.ok(cur.x1 > prev.x2, "same-row tiles advance left to right");
    else assert.ok(cur.y1 > prev.y2, "wrapped lines sit directly below each other");
  }
});

test("mark highlights inclusive range and clears with no options", async () => {
  const { result, report } = await renderWords(
    "words-mark",
    `  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1] });
  const w = k.words({ at: [0, 2, 0], text: ["alpha", "beta", "gamma", "delta"], bg: "lavender", color: "ink" });
  k.shots([{ at: 0, show: [box, w] }]);
  return (ms) => {
    if (ms < 500) w.mark(1, 2, { bg: "accent", color: "ink" });
    else w.mark();
    if (ms > 1000) w.mark(0, 0, { color: "accent" });
  };`,
    { framesMs: [200, 800, 1100] },
  );
  assert.deepEqual(result.layout_problems, []);
  const f0 = report.problem_frames[0].items.filter((it) => it.kind === "words");
  const f1 = report.problem_frames[1].items.filter((it) => it.kind === "words");
  assert.equal(f0[0].bgColor, "#c9b6ff");
  assert.equal(f0[1].bgColor, "#ff9f45");
  assert.equal(f0[2].bgColor, "#ff9f45");
  assert.equal(f0[3].bgColor, "#c9b6ff");
  assert.ok(
    f1.every((it) => it.bgColor === "#c9b6ff"),
    "mark() with no options clears highlights",
  );
  const f2 = report.problem_frames[2].items.filter((it) => it.kind === "words");
  assert.equal(f2[0].bgColor, "#ff9f45", "a colour alone highlights the plate");
});

test("setGap 0 joins into one plate and setGap 1 separates tiles smoothly", async () => {
  const { result, report } = await renderWords(
    "words-gap",
    `  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1] });
  const w = k.words({ at: [0, 2, 0], text: "due on Tuesday", size: 48 });
  k.shots([{ at: 0, show: [box, w] }]);
  return (ms) => {
    if (ms < 400) w.setGap(1);
    else if (ms < 800) w.setGap(0.5);
    else w.setGap(0);
  };`,
    { framesMs: [200, 600, 1000] },
  );
  assert.deepEqual(result.layout_problems, []);
  const span = (frame) => {
    const items = frame.items.filter((it) => it.kind === "words");
    return {
      items,
      width: items[items.length - 1].bounds.x2 - items[0].bounds.x1,
      gap: items[1].bounds.x1 - items[0].bounds.x2,
    };
  };
  const g1 = span(report.problem_frames[0]);
  const gHalf = span(report.problem_frames[1]);
  const g0 = span(report.problem_frames[2]);
  assert.ok(g1.gap >= 9, `gap=1 should separate tiles: ${g1.gap}`);
  assert.ok(Math.abs(g0.gap) < 0.5, `gap=0 tiles should meet flush: ${g0.gap}`);
  assert.ok(g0.width < gHalf.width && gHalf.width < g1.width, "width shrinks smoothly from 1 to 0");
});

test("wordAt works as from/to of k.arrow and at of k.card, tracking moves", async () => {
  const { result, report } = await renderWords(
    "words-wordat",
    `  const box = k.box({ at: [-2, 0, 0], size: [1.2, 1.2, 1.2], color: "muted" });
  const w = k.words({ at: [0, 3, 0], text: ["QA 76.73", "Knuth,", "Shelf 4B"], size: 44 });
  const arrowIn = k.arrow(box.top(), w.wordAt(2), { color: "accent" });
  const arrowOut = k.arrow(w.wordAt(0), [3, 0, 0], { color: "lavender" });
  const badge = k.card({ at: w.wordAt(1), text: "checked out", size: 38, bg: "accent", color: "ink" });
  k.shots([{ at: 0, show: [box, w, arrowIn, arrowOut, badge] }]);
  return (ms) => {
    w.setPosition([ms / 600 - 1, 3, 0]);
  };`,
    { framesMs: [100, 900] },
  );
  assert.deepEqual(result.layout_problems, []);
  const checkMoved = (frame) => {
    const tiles = frame.items.filter((it) => it.kind === "words");
    const badge = frame.items.find((it) => it.kind === "card");
    assert.equal(tiles.length, 3);
    assert.ok(badge);
    const tile1Cx = (tiles[1].bounds.x1 + tiles[1].bounds.x2) / 2;
    const badgeCx = (badge.bounds.x1 + badge.bounds.x2) / 2;
    assert.ok(
      Math.abs(tile1Cx - badgeCx) < 2,
      `card ${badgeCx} should align with tile 1 ${tile1Cx}`,
    );
    return tile1Cx;
  };
  const cx0 = checkMoved(report.problem_frames[0]);
  const cx1 = checkMoved(report.problem_frames[1]);
  assert.ok(cx1 > cx0 + 20, "card and arrow anchor move with wordAt");
  assert.ok(result.layout_summary.longest_static_ms < 1000);
});

test("identical-frame skip never skips a tile colour change", async () => {
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1], color: "muted" });
  const w = k.words({ at: [0, 2, 0], text: "one two three", bg: "lavender", color: "ink" });
  k.shots([{ at: 0, show: [box, w] }]);
  return (ms) => {
    if (ms >= 200 && ms < 400) w.word(1).setBg("accent");
    else if (ms >= 400) w.mark(0, 2, { bg: "accent", color: "ink" });
  };
});`;
  const config = loadConfig({ cwd: root });
  config.spool = path.join(root, "out/tests/words-spool");
  const run = async (id) => {
    const dir = path.join(config.spool, "in", id);
    fs.rmSync(dir, { recursive: true, force: true });
    fs.rmSync(path.join(config.spool, "out", id), { recursive: true, force: true });
    fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
    fs.writeFileSync(path.join(dir, "scene.ts"), scene);
    writeDemoWav({ durationMs: 600, markers: {}, file: path.join(dir, "narration.wav") });
    fs.writeFileSync(
      path.join(dir, "job.json"),
      JSON.stringify({
        mode: "preview",
        duration_ms: 600,
        seed: 1,
        scenes: [{ id: "s", title: id, start_ms: 0, end_ms: 600 }],
        cues: [],
        markers: {},
        palette: {},
        frames_ms: [100, 300, 500],
      }),
    );
    const res = await renderJob(config, id);
    assert.equal(res.state, "done", JSON.stringify(res.error));
    return Object.values(res.hashes.output.frames);
  };
  process.env.STUDIO_NO_SKIP = "1";
  let truth;
  try {
    truth = await run("words-skip-off");
  } finally {
    delete process.env.STUDIO_NO_SKIP;
  }
  const skipped = await run("words-skip-on");
  assert.equal(new Set(truth).size, 3, "every colour change must be visible");
  assert.deepEqual(skipped, truth, "skip-on hashes must match no-skip truth");
});

test("compiler reports diagnostics for wrong use of k.words", () => {
  const bad = compileScene(
    `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  k.words({ at: [0, 0, 0], text: 123, gap: "wide" });
  const w = k.words({ at: [0, 1, 0], text: "a b" });
  w.word("0").setBg("accent");
  w.mark("0", 1);
  return () => {};
});`,
    "words-bad",
  );
  assert.equal(bad.ok, false);
  assert.ok(bad.errors.length >= 3);
  assert.equal(bad.errors[0].code, "scene_type_error");
  assert.match(bad.errors[0].message, /scene\.ts:3:\d+: error TS/);
});

test("the camera frames words where they arrive, not the way they fly in", async () => {
  const scene = (from) => `  const box = k.box({ at: [0, 0, 0], size: [4, 1, 2], color: "muted" });
  const line = k.words({ at: [0, 3, 0], text: "Knuth Volume One", size: 46, opacity: 0 });
  k.shots([{ at: 0, show: [box, line], move: 0 }]);
  return (t) => {
    const p = Math.min(1, t / 600);
    line.setPosition(${from} * (1 - p), 3, 0).setOpacity(p);
  };`;
  const width = async (id, from) => {
    const { report } = await renderWords(id, scene(from), { framesMs: [1000] });
    return report.problem_frames[0].safe_area_bbox_share;
  };
  const still = await width("words-still", 0);
  const flying = await width("words-flying", 15);
  assert.ok(still > 0.1, `something is drawn: ${still}`);
  assert.ok(Math.abs(flying - still) < 0.02, `flying ${flying}, still ${still}`);
});
