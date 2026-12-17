// Forgiving-scene acceptance: the code a language model naturally writes must type-check, while
// real mistakes still fail. One test per acceptance point, plus a rendered scene using them all.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { compileScene } from "../build/compile.js";
import { renderJob } from "../build/renderer.js";
import { createPalette } from "../build/shared/colors.js";
import { makeSpool, testConfig, writeJob } from "./helpers.mjs";

function ok(scene, name) {
  const result = compileScene(scene, name);
  assert.ok(result.ok, `${name} should compile: ${JSON.stringify(result.errors)}`);
  return result;
}
function fails(scene, name) {
  const result = compileScene(scene, name);
  assert.ok(!result.ok, `${name} should NOT compile`);
  return result;
}

const wrap = (body) =>
  `import { defineScene } from "@studio/kit";\nexport default defineScene((k) => {\n${body}\n  return () => {};\n});\n`;

// Point 1: visible / alpha / opacity accepted by every options type.
test("every maker accepts visible, alpha and opacity", () => {
  ok(
    wrap(`
    k.dottedGround({ center: [0, 0], radius: 6, visible: true, alpha: 0.8, opacity: 0.5 });
    k.box({ at: [0, 0, 0], size: [1, 1, 1], visible: false, alpha: 0.5 });
    k.rows({ at: [2, 0, 0], count: 3, visible: true, opacity: 0.9 });
    k.table({ at: [-2, 0, 0], rows: 2, cols: 2, visible: true, alpha: 0.7 });
    k.cells({ at: [0, 0, 2], rows: 2, cols: 2, visible: false, opacity: 0.6 });
    k.arrow([0, 0, 0], [1, 1, 1], { visible: true, alpha: 0.4 });
    k.label({ at: [0, 1, 0], text: "hi", visible: true, opacity: 0.8 });
    k.card({ at: [0, 2, 0], text: "card", visible: false, alpha: 0.9 });
    k.words({ at: [0, 3, 0], text: "words", visible: true, opacity: 0.7 });
    k.text({ at: [10, 10], text: "t", visible: true, alpha: 0.5 });
    k.panel({ at: [100, 100], width: 200, lines: ["a"], visible: false, opacity: 0.6 });
    k.bars({ at: [3, 0, 2], items: [{ label: "a", value: 1, unit: "" }], visible: true, alpha: 0.8 });
  `),
    "visibility-options",
  );
});

// Point 2: one shared handle surface on every handle where it means something.
test("every handle exposes setVisible/setOpacity/setAlpha/setColor and world handles expose position/center/edge", () => {
  ok(
    wrap(`
    const box = k.box({ at: [0, 0, 0], size: [1, 1, 1] });
    box.setVisible(false); box.setOpacity(0.5); box.setAlpha(0.6); box.setColor("accent");
    box.setPosition(1, 2, 3); box.setPosition([1, 2, 3]);
    const c = box.center(); const e = box.edge("left");
    void c; void e;
    const rows = k.rows({ at: [2, 0, 0], count: 2 });
    rows.setVisible(true); rows.setOpacity(0.9); rows.setAlpha(0.8); rows.setColor("lavender");
    rows.setPosition(0, 0, 0); void rows.center(); void rows.edge("right");
    const card = k.card({ at: [0, 2, 0], text: "x" });
    card.setVisible(true); card.setOpacity(0.5); card.setAlpha(0.5); card.setColor("text");
    card.setPosition(0, 2, 0); void card.center(); void card.edge("front");
    const words = k.words({ at: [0, 3, 0], text: "w" });
    words.setVisible(true); words.setOpacity(0.5); words.setAlpha(0.5); words.setColor("lavender");
    words.setPosition([0, 3, 0]); void words.center(); void words.edge("bottom");
    const label = k.label({ at: [0, 1, 0], text: "l" });
    label.setVisible(true); label.setOpacity(0.5); label.setAlpha(0.5); label.setColor("text");
    label.setPosition(0, 1, 0); void label.center(); void label.edge("left");
    const text = k.text({ at: [10, 10], text: "t" });
    text.setVisible(true); text.setOpacity(0.5); text.setAlpha(0.5); text.setColor("text");
    text.setPosition(20, 30);
    const panel = k.panel({ at: [100, 100], width: 200, lines: ["a"] });
    panel.setVisible(true); panel.setOpacity(0.5); panel.setAlpha(0.5); panel.setColor("text");
  `),
    "handle-surface",
  );
});

// Point 3: shots / during / fitCamera accept every handle incl. nested arrays; screen-fixed text
// and panels are accepted and ignored for camera room.
test("shots, during and fitCamera accept nested arrays incl. screen-fixed text and panels", () => {
  ok(
    wrap(`
    const box = k.box({ at: [0, 0, 0], size: [1, 1, 1] });
    const card = k.card({ at: [0, 2, 0], text: "x" });
    const words = k.words({ at: [0, 3, 0], text: "w" });
    const label = k.label({ at: [0, 1, 0], text: "l" });
    const title = k.text({ at: [10, 10], text: "t" });
    const panel = k.panel({ at: [100, 100], width: 200, lines: ["a"] });
    k.shots([
      { at: 0, show: [box, [card, [words, label]]] },
      { at: 800, show: [title, panel, box] },
    ]);
    k.during(0, 1500, box, [card, [words, label]]);
    k.fitCamera([box, [card, title, panel]], { padding: 0.2 });
  `),
    "nested-shot-targets",
  );
});

// Point 4: type-only imports from @studio/kit and any shared/types path are accepted; the import
// check stays strict for everything else.
test("type-only imports of kit types are accepted from @studio/kit and shared/types paths", () => {
  ok(
    `import { defineScene } from "@studio/kit";\nimport type { Vec3 } from "@studio/kit";\nexport default defineScene((k) => {\n  const p: Vec3 = [0, 0, 0];\n  k.box({ at: p, size: [1, 1, 1] });\n  return () => {};\n});\n`,
    "type-import-kit",
  );
  ok(
    `import { defineScene } from "@studio/kit";\nimport type { Vec3 } from "../../shared/types.js";\nexport default defineScene((k) => {\n  const p: Vec3 = [0, 0, 0];\n  k.box({ at: p, size: [1, 1, 1] });\n  return () => {};\n});\n`,
    "type-import-shared-types-js",
  );
  ok(
    `import { defineScene } from "@studio/kit";\nimport type { Palette } from "@studio/shared/types";\nexport default defineScene((k) => {\n  const pal: Palette = k.palette;\n  void pal;\n  return () => {};\n});\n`,
    "type-import-shared-types-bare",
  );
});

test("the import check stays strict: value imports from non-kit paths are still rejected", () => {
  const rejected = compileScene(
    `import { createPalette } from "../../shared/colors.js";\nexport default defineScene(() => () => {});`,
    "value-import-colors",
  );
  assert.ok(!rejected.ok);
  assert.equal(rejected.errors[0].code, "scene_import_rejected");
  const dynamic = compileScene(
    `const m = await import("./x");\nexport default defineScene(() => () => {});`,
    "dynamic-import",
  );
  assert.ok(!dynamic.ok);
  assert.equal(dynamic.errors[0].code, "scene_import_rejected");
});

// Point 5: style (implicit-any, unused names) does not fail, but real mistakes still do.
test("implicit-any and evolving arrays do not fail the check", () => {
  ok(
    wrap(`
    const tokens = [];
    for (let i = 0; i < 3; i++) tokens.push(k.box({ at: [i, 0, 0], size: [0.5, 0.5, 0.5] }));
    const scale = (n) => n * 2;
    const unusedLocal = 42;
    void unusedLocal; void scale;
    return (t) => { for (let i = 0; i < tokens.length; i++) tokens[i].setAlpha(t / 1000); };
  `),
    "style-tolerance",
  );
});

test("real mistakes still fail the check", () => {
  const badAt = fails(wrap(`k.box({ at: 5, size: [1, 1, 1] });`), "wrong-at-type");
  assert.match(badAt.errors[0].message, /TS/);
  const badMethod = fails(
    wrap(`const b = k.box({ at: [0, 0, 0] });\n b.setNope();`),
    "unknown-method",
  );
  assert.match(badMethod.errors[0].message, /TS2339|does not exist/);
});

// Point 6: k.lerp overloads for numbers and points.
test("k.lerp accepts both numbers and points", () => {
  ok(
    `import { defineScene, lerp, type Vec3 } from "@studio/kit";\nexport default defineScene((k) => {\n  const n: number = k.lerp(0, 10, 0.5);\n  const p: Vec3 = k.lerp([0, 0, 0], [2, 4, 6], 0.5);\n  const s: number = lerp(1, 2, 0.5);\n  const sp: Vec3 = lerp([0, 0, 0], [1, 1, 1], 0.25);\n  void n; void p; void s; void sp;\n  return () => {};\n});\n`,
    "lerp-overloads",
  );
  const mismatch = fails(
    `import { defineScene } from "@studio/kit";\nexport default defineScene((k) => {\n  const bad = k.lerp([0, 0, 0], 5, 0.5);\n  void bad;\n  return () => {};\n});\n`,
    "lerp-mismatch",
  );
  assert.ok(!mismatch.ok);
});

// Point 7: rgb()/rgba() colour strings resolve; the rgba alpha channel is ignored (documented).
test("rgb() and rgba() colour strings resolve to hex", () => {
  const palette = createPalette();
  assert.equal(palette.resolve("rgb(255, 159, 69)"), "#ff9f45");
  assert.equal(palette.resolve("rgba(255, 159, 69, 0.5)"), "#ff9f45");
  assert.equal(palette.resolve("rgb(12,34,56)"), "#0c2238");
  assert.equal(palette.resolve("accent"), palette.accent);
  ok(
    wrap(
      `k.box({ at: [0, 0, 0], size: [1, 1, 1], color: "rgb(255, 159, 69)" });\n    k.card({ at: [0, 2, 0], text: "x", bg: "rgba(40, 40, 70, 0.9)" });`,
    ),
    "rgb-colors",
  );
});

// Point 8 (rendered): one scene that uses every acceptance point at once and actually renders.
const spool = makeSpool("forgiving");
const config = testConfig(spool);

const everythingScene = `import { defineScene, lerp, type Vec3 } from "@studio/kit";
import type { ColorInput } from "../../shared/types.js";

export default defineScene((k) => {
  const start: Vec3 = [0, 0, 0];
  const end: Vec3 = [1.5, 2.5, 0];
  const warm: ColorInput = "rgb(255, 159, 69)";
  const cool: ColorInput = "rgba(122, 79, 200, 0.8)";

  k.dottedGround({ center: [0, 0], radius: 8, color: "lavender", alpha: 0.6, visible: true });
  const box = k.box({ at: start, size: [1, 1, 1], color: warm, visible: true, alpha: 1 });
  const rows = k.rows({ at: [-3, 0, 0], count: 3, color: cool, opacity: 0.9, visible: true });
  const table = k.table({ at: [3, 0, 0], rows: 2, cols: 2, color: "lavender", visible: true, alpha: 0.95 });
  const cells = k.cells({ at: [0, 0, 3], rows: 2, cols: 3, color: "lavender", opacity: 0.85 });
  const bars = k.bars({ at: [-3, 0, 3], items: [{ label: "a", value: 1, unit: "", color: "accent" }, { label: "b", value: 2, unit: "" }], alpha: 0.9, visible: true });
  const arrow = k.arrow(box.top(), () => rows.top(), { color: warm, alpha: 0.9, visible: true });

  const card = k.card({ at: [0, 4, 0], text: "one plate", color: "text", bg: "rgba(30, 26, 56, 0.9)", size: 46, visible: true, alpha: 1 });
  const words = k.words({ at: [0, 2.4, 0], text: "words fade in", size: 40, color: "lavender", visible: true, opacity: 0.95 });
  const label = k.label({ at: () => box.top(), text: "box", size: 30, color: "text", visible: true, alpha: 1 });
  const title = k.text({ at: [80, 100], text: "Title", size: 40, color: "text", alpha: 1, visible: true });
  const panel = k.panel({ at: [880, 780], width: 320, lines: ["const a = 1;", "const b = 2;"], title: "Code", color: "text", visible: true, opacity: 0.9 });

  const blendedNumber = k.lerp(0, 10, 0.5);
  const blendedPoint: Vec3 = k.lerp(start, end, 0.5);
  const soloNumber = lerp(1, 2, 0.5);
  const soloPoint: Vec3 = lerp(start, end, 0.25);

  // Shared handle surface: center()/edge() on card, words and label.
  void card.center(); void card.edge("left");
  void words.center(); void words.edge("right");
  void label.center(); void label.edge("bottom");

  // shots with nested arrays; screen-fixed title/panel are accepted and ignored for camera room.
  k.shots([
    { at: 0, show: [box, rows, table], padding: 0.22 },
    { at: 750, show: [card, [words, label], title, panel], padding: 0.16 },
  ]);
  // during with handles and nested arrays.
  k.during(0, 1500, box, [rows, table, cells, bars]);
  k.during(500, null, arrow);

  return (t) => {
    const p = k.ease(k.between(0, 1500));
    box.setPosition(k.lerp(start, end, p));
    box.setAlpha(1 - 0.3 * p);
    box.setColor(t > 800 ? "rgb(200, 60, 60)" : warm);
    box.setVisible(t < 1600);
    rows.setOpacity(0.9); rows.setAlpha(0.8); rows.setVisible(true);
    table.setColor("lavender"); table.setAlpha(0.95);
    cells.setAlpha(0.85); cells.setVisible(true);
    bars.setOpacity(0.9); bars.setAlpha(0.9);
    arrow.setAlpha(0.9); arrow.setVisible(t > 500);
    card.setAlpha(k.clamp01(t / 800)); card.setVisible(t > 400);
    card.setPosition(k.lerp([0, 4, 0], [0, 4.4, 0], p));
    words.setOpacity(0.95); words.setVisible(t > 300);
    label.setAlpha(1); label.setPosition(box.top()); label.setColor("text");
    title.setAlpha(1); title.setVisible(true);
    panel.setAlpha(0.9); panel.setVisible(t > 600);
    void blendedNumber; void blendedPoint; void soloNumber; void soloPoint;
  };
});
`;

test("a scene using every acceptance point renders", async () => {
  writeJob(spool, "forgiving-everything", {
    duration_ms: 1800,
    frames_ms: [0, 700, 1400],
    scene: everythingScene,
  });
  const result = await renderJob(config, "forgiving-everything");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  assert.equal(result.error, null);
  const outDir = path.join(spool, "out", "forgiving-everything");
  const frames = fs.readdirSync(path.join(outDir, "frames"));
  assert.ok(frames.length >= 3, `expected frames, got ${frames.length}`);
});
