// Stack labels, token rows, and word card rows stay ordered, separated, and on one consistent side.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { loadConfig } from "../build/config.js";
import { renderJob } from "../build/renderer.js";
import { writeDemoWav } from "../scripts/lib/wav.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

async function renderScene(id, durationMs, scene) {
  const config = loadConfig({ cwd: root });
  config.spool = path.join(root, "out/tests/labels-spool");
  const dir = path.join(config.spool, "in", id);
  fs.rmSync(dir, { recursive: true, force: true });
  fs.rmSync(path.join(config.spool, "out", id), { recursive: true, force: true });
  fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
  fs.writeFileSync(path.join(dir, "scene.ts"), scene);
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

function assertStackColumnInvariants(report, maxReachPx = 320) {
  let fixedSide = null;
  for (const frame of report.problem_frames) {
    const labels = frame.items.filter((it) => it.kind === "label");
    if (labels.length < 2) continue;

    // 1. No overlap between labels and readable font size.
    for (let i = 0; i < labels.length; i++) {
      assert.ok(labels[i].fontSize >= 34, `font too small: ${labels[i].fontSize}`);
      for (let j = i + 1; j < labels.length; j++) {
        assert.equal(
          overlapArea(labels[i].bounds, labels[j].bounds),
          0,
          `frame ${frame.frame}: ${labels[i].text} overlaps ${labels[j].text}`,
        );
      }
    }

    // 2. Same side across all labels in the frame and no side flip over time.
    const sides = labels.map((l) => {
      const cx = (l.bounds.x1 + l.bounds.x2) / 2;
      return cx >= l.anchor.x ? "right" : "left";
    });
    assert.ok(
      sides.every((s) => s === sides[0]),
      `frame ${frame.frame}: mixed sides ${sides.join(",")}`,
    );
    if (fixedSide === null) fixedSide = sides[0];
    else
      assert.equal(
        sides[0],
        fixedSide,
        `frame ${frame.frame}: flipped from ${fixedSide} to ${sides[0]}`,
      );

    // 3. Order kept (top-to-bottom label bounds match top-to-bottom anchors).
    const byAnchor = [...labels].sort((a, b) => a.anchor.y - b.anchor.y);
    const byBox = [...labels].sort((a, b) => a.bounds.y1 - b.bounds.y1);
    assert.deepEqual(
      byBox.map((l) => l.id),
      byAnchor.map((l) => l.id),
      `frame ${frame.frame}: slab order broken`,
    );

    // 4. Every label stays within reach of its slab.
    for (const l of labels) {
      const dx = Math.max(l.bounds.x1 - l.anchor.x, 0, l.anchor.x - l.bounds.x2);
      const dy = Math.max(l.bounds.y1 - l.anchor.y, 0, l.anchor.y - l.bounds.y2);
      const dist = Math.hypot(dx, dy);
      assert.ok(
        dist <= maxReachPx,
        `frame ${frame.frame}: ${l.text} too far from anchor (${dist.toFixed(1)}px > ${maxReachPx})`,
      );
    }
  }
}

test("stacks of 3, 6, and 8 thin slabs keep order, no overlap, reach, and stable side across close/wide shots", async () => {
  const stack3 = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const stack = k.rows({ at: [0, 0, 0], count: 3, width: 3, depth: 2, thickness: 0.22, gap: 0.1 });
  stack.slabs.forEach((s, i) => k.label({ at: () => s.edge("right"), text: "layer " + (i + 1), size: 36 }));
  k.shots([{ at: 0, show: [stack] }]);
  return () => {};
});`;
  const r3 = await renderScene("lbl-stack3", 1000, stack3);
  assert.deepEqual(r3.result.layout_problems, []);
  assertStackColumnInvariants(r3.report, 320);

  const stack6AppearMove = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const stack = k.rows({
    at: [0, 0, 0],
    count: 6,
    width: 3.2,
    depth: 2.2,
    thickness: 0.2,
    gap: 0.08,
    colors: (i) => (i === 4 ? "accent" : "#493f5e"),
  });
  const labels = stack.slabs.map((s, i) =>
    k.label({ at: () => s.edge("right"), text: "#" + (1842 + i), size: 36 }),
  );
  const far = k.box({ at: [-6, 0, 6], size: [1.5, 3, 1.5], color: "muted" });
  k.shots([{ at: 0, show: [stack] }, { at: 900, show: [stack, far], move: 500 }]);
  return (ms) => {
    const p = k.ease(k.between(200, 1000));
    stack.slab(4).setPosition([p * 1.4, 4 * 0.28, -p * 1.4]);
    stack.slabs.forEach((s, i) => {
      const vis = ms >= i * 120;
      s.setVisible(vis);
      labels[i].setVisible(vis);
    });
    far.setVisible(ms >= 800);
  };
});`;
  const r6 = await renderScene("lbl-stack6", 1800, stack6AppearMove);
  assert.deepEqual(
    r6.result.layout_problems.filter((p) => p.code !== "label_nearer_other_object"),
    [],
    JSON.stringify(r6.result.layout_problems),
  );
  assertStackColumnInvariants(r6.report, 420);

  const stack8WideClose = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const names = [
    "London", "Central Park", "Eiffel Tower", "Princess of Wales",
    "New York City", "United States", "Tokyo Tower", "Berlin Wall",
  ];
  const stack = k.rows({
    at: [0, 0, 0],
    count: 8,
    width: 3.4,
    depth: 2.2,
    thickness: 0.18,
    gap: 0.08,
    colors: (i) => (i === 4 ? "accent" : "#493f5e"),
  });
  stack.slabs.forEach((s, i) => k.label({ at: () => s.edge("right"), text: names[i], size: 36 }));
  const far = k.box({ at: [-6, 0, 5], size: [1.4, 2.8, 1.4], color: "lavender" });
  k.shots([{ at: 0, show: [stack] }, { at: 900, show: [stack, far], move: 500 }]);
  return (ms) => {
    const p = k.ease(k.between(200, 800));
    stack.slab(4).setPosition([p * 1.2, 4 * 0.26, -p * 1.2]);
    far.setVisible(ms >= 800);
  };
});`;
  const r8 = await renderScene("lbl-stack8", 1800, stack8WideClose);
  assert.deepEqual(
    r8.result.layout_problems.filter((p) => p.code !== "label_nearer_other_object"),
    [],
    JSON.stringify(r8.result.layout_problems),
  );
  assertStackColumnInvariants(r8.report, 420);
});

test("dense stack fades non-highlighted labels while keeping highlighted slab labelled", async () => {
  const dense = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const stack = k.rows({
    at: [0, 0, 0],
    count: 14,
    width: 3.0,
    depth: 2.0,
    thickness: 0.08,
    gap: 0.04,
    colors: (i) => (i === 9 ? "accent" : "#493f5e"),
  });
  stack.slabs.forEach((s, i) => k.label({ at: () => s.edge("right"), text: "row " + i, size: 36 }));
  const far = k.box({ at: [-8, 0, 8], size: [2, 3, 2], color: "muted" });
  k.shots([{ at: 0, show: [stack, far] }]);
  return () => {};
});`;
  const { result, report } = await renderScene("lbl-dense", 1000, dense);
  assert.deepEqual(result.layout_problems, []);
  for (const frame of report.problem_frames) {
    const labels = frame.items.filter((it) => it.kind === "label");
    assert.ok(
      labels.some((l) => l.text === "row 9"),
      "highlighted row 9 must stay visible",
    );
    assert.ok(labels.length < 14, "non-highlighted labels fade out when dense stack cannot fit");
  }
});

test("side-by-side token row places every label over or under its own box without clumping", async () => {
  const tokens = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const words = ["Diana", "Princess", "of", "Wales"];
  const boxes = words.map((w, i) => {
    const b = k.box({
      at: [(i - 1.5) * 0.72, 0, -(i - 1.5) * 0.72],
      size: [0.55, 0.55, 0.55],
      color: i === 1 ? "accent" : "lavender",
    });
    k.label({ at: () => b.top(), text: w, size: 36 });
    return b;
  });
  k.shots([{ at: 0, show: boxes }]);
  return () => {};
});`;
  const { result, report } = await renderScene("lbl-tokens", 1000, tokens);
  assert.deepEqual(result.layout_problems, []);
  for (const frame of report.problem_frames) {
    const labels = frame.items.filter((it) => it.kind === "label");
    assert.equal(labels.length, 4);
    for (const l of labels) {
      const cx = (l.bounds.x1 + l.bounds.x2) / 2;
      assert.ok(Math.abs(cx - l.anchor.x) < 40, `${l.text} drifted horizontally from its token`);
    }
  }
});

test("two rows of wide word cards stay in their own rows and separate cleanly as rows", async () => {
  const cards = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const rowA = ["I", "live", "in", "New", "York", "City"];
  const rowB = ["I", "walked", "through", "New", "York", "City", "yesterday"];
  const cardsA = rowA.map((w, i) =>
    k.card({ at: [-3 + i * 1.3, 3.0, 3 - i * 1.3], text: w, size: 48, bg: "ink", color: "text", border: "muted" }),
  );
  const cardsB = rowB.map((w, i) =>
    k.card({ at: [-3.5 + i * 1.3, 0.5, 3.5 - i * 1.3], text: w, size: 48, bg: "ink", color: "text", border: "muted" }),
  );
  k.shots([{ at: 0, show: [...cardsA, ...cardsB] }]);
  return () => {};
});`;
  const { result, report } = await renderScene("lbl-cards", 1000, cards);
  assert.deepEqual(result.layout_problems, []);
  for (const frame of report.problem_frames) {
    const items = frame.items.filter((it) => it.kind === "card");
    assert.equal(items.length, 13);
    const firstRow = items.slice(0, 6);
    const secondRow = items.slice(6);
    const maxYFirst = Math.max(...firstRow.map((c) => c.bounds.y2));
    const minYSecond = Math.min(...secondRow.map((c) => c.bounds.y1));
    assert.ok(maxYFirst < minYSecond, `rows interleaved: maxY1=${maxYFirst} minY2=${minYSecond}`);
  }
});

for (const [name, made] of [
  ["one after the other", "const a = one.map(card(0.3)); const b = two.map(card(0));"],
  [
    "word by word in turn",
    "const a: ReturnType<typeof k.card>[] = []; const b: ReturnType<typeof k.card>[] = []; two.forEach((w, i) => { if (one[i]) a.push(card(0.3)(one[i], i)); b.push(card(0)(w, i)); });",
  ],
]) {
  test(`two sentences at nearly the same place are never mixed into one, made ${name}`, async () => {
    const code = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const one = ["I", "live", "in", "Oslo"];
  const two = ["We", "walked", "through", "Oslo", "today"];
  const card = (up: number) => (w: string, i: number) =>
    k.card({ at: [-3 + i * 1.1, 1.5 + up, 3 - i * 1.1], text: w, size: 48, bg: "ink", color: "text", border: "muted" });
  ${made}
  k.shots([{ at: 0, show: [...a, ...b] }]);
  return () => {};
});
`;
    const { result, report } = await renderScene(`lbl-mix-${name.length}`, 1000, code);
    assert.equal(result.state, "done", JSON.stringify(result.error ?? {}));
    assert.ok(report.problem_frames.length > 0, "nothing was measured");
    for (const frame of report.problem_frames) {
      const cards = frame.items.filter((it) => it.kind === "card");
      assert.equal(cards.length, 9);
      const read = [...cards]
        .sort((p, q) => Math.round((p.bounds.y1 - q.bounds.y1) / 20) || p.bounds.x1 - q.bounds.x1)
        .map((it) => it.text)
        .join(" ");
      assert.ok(read.includes("I live in Oslo"), read);
      assert.ok(read.includes("We walked through Oslo today"), read);
      for (let i = 0; i < cards.length; i++)
        for (let j = i + 1; j < cards.length; j++)
          assert.ok(overlapArea(cards[i].bounds, cards[j].bounds) < 4, read);
    }
  });
}

test("a row repeated twice below itself, made in turn, stays three rows without overlap", async () => {
  // The arrangement of a real scene whose rows once covered each other.
  const code = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const words = ["Anna,", "Que", "en", "of Norway"];
  const make = (y: number, size: number) => (w: string, i: number) =>
    k.card({ at: [-3.6 + i * 2.4, y, 0], text: w, size, bg: "lavender", color: "text" });
  const first = words.map(make(5, 44));
  const second: typeof first = [];
  const third: typeof first = [];
  words.forEach((w, i) => {
    second.push(make(3, 40)(w, i));
    third.push(make(1.5, 40)(w, i));
  });
  const counter = k.card({ at: [6, 3, 0], text: "3", size: 52, bg: "ink", color: "text", border: "muted" });
  k.shots([{ at: 0, show: [...first, ...second, ...third, counter] }]);
  return () => {};
});
`;
  const { report } = await renderScene("lbl-copies", 1000, code);
  assert.ok(report.problem_frames.length > 0, "nothing was measured");
  for (const frame of report.problem_frames) {
    const cards = frame.items.filter((it) => it.kind === "card").map((it) => it.bounds);
    assert.equal(cards.length, 13);
    for (let i = 0; i < cards.length; i++)
      for (let j = i + 1; j < cards.length; j++)
        assert.ok(overlapArea(cards[i], cards[j]) < 4, `cards ${i} and ${j} cover each other`);
  }
});
