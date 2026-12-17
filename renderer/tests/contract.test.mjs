import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { compileScene } from "../build/compile.js";
import { limitsForDuration } from "../build/config.js";
import { readJobInput, sha256File, validateJob } from "../build/job.js";
import { layoutCaptions } from "../build/shared/captions.js";
import { makeSpool, root, simpleScene, writeJob } from "./helpers.mjs";

test("compile accepts a typed scene importing kit and three", () => {
  const src = `import { defineScene } from "@studio/kit";
import * as THREE from "three";
export default defineScene((k) => {
  const box = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshBasicMaterial());
  k.add(box);
  return (t: number) => { box.position.y = t / 1000; };
});
`;
  const result = compileScene(src, "ok");
  assert.equal(result.ok, true);
  assert.match(result.js, /from "\/vendor\/three\.module\.js"/);
  assert.match(result.js, /from "\/kit\/index\.js"/);
});

test("compile accepts global defineScene and global THREE-style typed API", () => {
  const src = `export default defineScene((k) => {
  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1] });
  k.fitCamera([box]);
  return (t) => {};
});
`;
  const result = compileScene(src, "global");
  assert.equal(result.ok, true);
});

test("every contract kit example compiles against the kit", () => {
  const doc = fs.readFileSync(path.join(root, "..", "docs", "contracts", "renderer.md"), "utf8");
  const start = doc.indexOf("### Toolkit surface");
  assert.ok(start >= 0, "contract has no Toolkit surface section");
  const end = doc.indexOf("\n## ", start);
  const section = doc.slice(start, end < 0 ? doc.length : end);
  const blocks = [...section.matchAll(/```ts\n([\s\S]*?)```/g)].map((m) => m[1]);
  assert.ok(blocks.length >= 6, `expected example blocks, got ${blocks.length}`);
  for (const block of blocks) {
    const scene = `import * as THREE from "three";\nimport { defineScene } from "@studio/kit";\nexport default defineScene((k) => {\n${block}  return () => {};\n});\n`;
    const result = compileScene(scene, "contract-example");
    assert.ok(
      result.ok,
      `contract example failed to compile:\n${block}\n${(result.errors ?? [])
        .map((e) => e.message)
        .join("\n")}`,
    );
  }
});

test("the guesses that failed model scenes now type-check", () => {
  // These are the exact call shapes the two compared models wrote from the kit
  // reference (setVisible/setOpacity on a table, a plain string cellColor,
  // setPosition([x, y, z]), a writable-looking .visible) plus the new common
  // handle surface; all must compile.
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const table = k.table({ at: [0, 0, 0], rows: 3, cols: 8, cellColor: "accent", rowColors: ["lavender", "accent"], highlightRows: [0] });
  table.setVisible(false).setOpacity(0.5).setColor("lavender");
  table.setPosition([1, 2, 3]);
  table.setPosition(4, 5, 6);
  const cell = table.cell(1, 2);
  cell.setPosition([0, 0, 0]);
  cell.center();
  cell.top();
  cell.edge("left");
  const cells = k.cells({ at: [0, 0, 0], rows: 4, cols: 4, rowColors: "lavender", color: "muted" });
  cells.setPosition(0, 0, 0);
  cells.setColor("accent");
  cells.setRowColor(0, "accent");
  cells.setCellColor(0, 0, "#ff0000");
  cells.center();
  cells.top();
  cells.edge("front");
  const rows = k.rows({ at: [0, 0, 0], count: 3, colors: (i: number) => (i === 1 ? "accent" : "lavender") });
  rows.setVisible(true);
  rows.setOpacity(1);
  rows.setColor("muted");
  rows.setPosition([0, 1, 0]);
  rows.center();
  rows.top();
  rows.edge("right");
  const ground = k.dottedGround();
  ground.setVisible(false);
  ground.setOpacity(0.3);
  ground.setColor("accent");
  ground.setPosition([0, 0, 0]);
  ground.center();
  ground.top();
  ground.edge("bottom");
  const arrow = k.arrow([0, 0, 0], [1, 1, 1]);
  arrow.setPosition([0, 0, 0]);
  arrow.center();
  arrow.top();
  arrow.edge("front");
  const bars = k.bars({ at: [0, 0, 0], items: [{ label: "a", value: 1, unit: "x" }], valueFormat: "x" });
  bars.setVisible(true);
  bars.setOpacity(0.8);
  bars.setColor("accent");
  bars.setPosition([0, 0, 0]);
  bars.center();
  bars.top();
  bars.edge("left");
  bars.setReveal(0.5);
  const label = k.label({ at: [0, 1, 0], text: "t", opacity: 0.5 });
  label.setOpacity(0.2);
  const text = k.text({ at: [90, 120], text: "t", opacity: 0.4 });
  text.setOpacity(0.2);
  const panel = k.panel({ at: [90, 200], width: 400, lines: ["a"], opacity: 0.9 });
  panel.setOpacity(0.5);
  const box = k.box({ at: [0, 0, 0] });
  box.setSize([1, 2, 3]);
  box.setPosition(1, 2, 3);
  k.fitCamera([table, cells, rows, arrow, bars, box], { dynamic: false });
  return (t) => {};
});
`;
  const result = compileScene(scene, "guesses");
  assert.equal(result.ok, true, (result.errors ?? []).map((e) => e.message).join("\n"));
});

test("compile rejects imports other than three and the toolkit with line numbers", () => {
  const src = `import fs from "node:fs";
import { defineScene } from "@studio/kit";
export default defineScene(() => () => {});
`;
  const result = compileScene(src, "import");
  assert.equal(result.ok, false);
  assert.equal(result.errors[0].code, "scene_import_rejected");
  assert.equal(result.errors[0].scene_line, "scene.ts:1:16");
  assert.match(result.errors[0].message, /scene\.ts:1:16/);
  assert.match(result.errors[0].message, /'three' and '@studio\/kit'/);
});

test("compile rejects dynamic import and relative imports", () => {
  const dynamic = compileScene(
    `const m = await import("./x");\nexport default defineScene(() => () => {});`,
    "dyn",
  );
  assert.equal(dynamic.ok, false);
  assert.equal(dynamic.errors[0].code, "scene_import_rejected");
  assert.match(dynamic.errors[0].message, /dynamic import/);
  const relative = compileScene(
    `import x from "./util.js";\nexport default defineScene(() => () => {});`,
    "rel",
  );
  assert.equal(relative.ok, false);
  assert.equal(relative.errors[0].code, "scene_import_rejected");
  assert.match(relative.errors[0].message, /\.\/util\.js/);
});

test("compile rejects wall clock, unseeded random, timers, network and DOM/process APIs with exact lines", () => {
  const cases = [
    ["Math.random()", 3, "Math.random"],
    ["Date.now()", 3, "Date"],
    ["setTimeout(() => {}, 10)", 3, "setTimeout"],
    ["fetch('https://example.com')", 3, "fetch"],
    ["process.env.SECRET", 3, "process"],
    ["document.body", 3, "document"],
    ["new Worker('x.js')", 3, "Worker"],
    ["eval('1')", 3, "eval"],
  ];
  for (const [snippet, line, needle] of cases) {
    const src = `import { defineScene } from "@studio/kit";\nexport default defineScene((k) => {\n  ${snippet};\n  return (t) => {};\n});\n`;
    const result = compileScene(src, "forbidden");
    assert.equal(result.ok, false, snippet);
    assert.equal(result.errors[0].code, "scene_forbidden_api", snippet);
    assert.equal(result.errors[0].line, line, snippet);
    assert.match(result.errors[0].message, new RegExp(`scene\\.ts:${line}:`), snippet);
    assert.match(result.errors[0].message, new RegExp(needle), snippet);
  }
});

test("compile reports readable TypeScript errors with scene line and column", () => {
  const src = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const n: number = "not a number";
  k.label({ at: [0, 0, 0], text: "x", size: "36" });
  return (t) => {};
});
`;
  const result = compileScene(src, "type");
  assert.equal(result.ok, false);
  assert.ok(result.errors.length >= 2);
  assert.equal(result.errors[0].code, "scene_type_error");
  assert.match(result.errors[0].message, /scene\.ts:3:\d+: error TS/);
  assert.match(result.errors[1].message, /scene\.ts:4:\d+: error TS/);
  assert.ok(result.errors[0].scene_line.startsWith("scene.ts:3:"));
});

test("compile enforces the defineScene default-export contract", () => {
  const missing = compileScene(`export const x = 1;`, "missing");
  assert.equal(missing.ok, false);
  assert.equal(missing.errors[0].code, "scene_contract_error");
  const wrong = compileScene(`export default function scene() {}`, "wrong");
  assert.equal(wrong.ok, false);
  assert.equal(wrong.errors[0].code, "scene_contract_error");
  assert.match(wrong.errors[0].message, /defineScene/);
});

test("job validation rejects malformed fields with clear messages", () => {
  const base = () => ({
    mode: "preview",
    duration_ms: 1000,
    seed: 1,
    scenes: [{ id: "s", title: "t", start_ms: 0, end_ms: 1000 }],
    cues: [],
    markers: {},
  });
  assert.equal(validateJob(base()).mode, "preview");
  assert.throws(() => validateJob({ ...base(), mode: "other" }), /mode must be/);
  assert.throws(() => validateJob({ ...base(), duration_ms: 0 }), /duration_ms/);
  assert.throws(() => validateJob({ ...base(), scenes: [] }), /scenes must be/);
  assert.throws(
    () => validateJob({ ...base(), scenes: [{ id: "s", title: "t", start_ms: 500, end_ms: 400 }] }),
    /end_ms/,
  );
  assert.throws(() => validateJob({ ...base(), markers: { bad: -1 } }), /markers\["bad"\]/);
  assert.throws(() => validateJob({ ...base(), palette: { bg: "not-hex" } }), /palette\.bg/);
  assert.throws(
    () => validateJob({ ...base(), cues: [{ start_ms: 0, end_ms: 10, text: "" }] }),
    /cues\[0\]\.text/,
  );
});

test("readJobInput hashes every input file and is stable across calls", () => {
  const spool = makeSpool("hash");
  const dir = writeJob(spool, "j1", {
    scene: simpleScene(),
    duration_ms: 2000,
    assets: { "nested/a.txt": "hello", "b.txt": "world" },
  });
  const read = readJobInput(dir, "j1");
  assert.match(read.inputSha256, /^[0-9a-f]{64}$/);
  assert.equal(
    read.hashes.assets["nested/a.txt"],
    sha256File(path.join(dir, "assets/nested/a.txt")),
  );
  assert.equal(read.hashes.assets["b.txt"], sha256File(path.join(dir, "assets/b.txt")));
  assert.equal(readJobInput(dir, "j1").inputSha256, read.inputSha256);
  fs.rmSync(path.join(root, "out", "test-spool", "hash"), { recursive: true, force: true });
});

test("captions balance two-line wraps by width without orphaning the last word", () => {
  const fakeCtx = {
    font: "",
    measureText(text) {
      const size = Number(this.font.match(/(\d+)px/)?.[1] ?? 60);
      return {
        width: text.length * size * 0.5,
        actualBoundingBoxAscent: size * 0.8,
        actualBoundingBoxDescent: size * 0.2,
      };
    },
  };
  const palette = {
    bg: "#000000",
    text: "#ffffff",
    muted: "#888888",
    ink: "#111111",
    lavender: "#aaaaff",
    accent: "#ffaa00",
  };
  for (const text of [
    "Units matter: milliseconds per frame.",
    "One arrow reaches only one layer.",
    "One column can feed every layer.",
    "Row 59 fills left to right: 28 cells.",
  ]) {
    const items = layoutCaptions(fakeCtx, [{ start_ms: 0, end_ms: 2000, text }], 500, palette);
    assert.equal(items.length, 1, text);
    assert.equal(items[0].lines.length, 2, `${text} -> ${JSON.stringify(items[0].lines)}`);
    for (const line of items[0].lines) {
      assert.ok(line.split(/\s+/).length >= 2, `${text} orphan: ${JSON.stringify(items[0].lines)}`);
    }
    const widths = items[0].lines.map((line) => line.length);
    const widest = widths.reduce((a, b) => Math.max(a, b), 0);
    assert.ok(Math.abs(widths[0] - widths[1]) <= widest * 0.45, JSON.stringify(items[0].lines));
  }
});

test("a caption is fully visible while it is spoken and never overlaps the next cue", () => {
  const fakeCtx = {
    font: "",
    measureText(text) {
      const size = Number(this.font.match(/(\d+)px/)?.[1] ?? 60);
      return {
        width: text.length * size * 0.6,
        actualBoundingBoxAscent: size * 0.8,
        actualBoundingBoxDescent: size * 0.2,
      };
    },
  };
  const palette = {
    bg: "#000000",
    text: "#ffffff",
    muted: "#888888",
    ink: "#111111",
    lavender: "#aaaaff",
    accent: "#ffaa00",
  };
  const cues = [
    { start_ms: 0, end_ms: 1000, text: "first cue" },
    { start_ms: 1300, end_ms: 2000, text: "second cue" },
    { start_ms: 2000, end_ms: 2800, text: "third cue" },
  ];
  const alpha = (tMs, text) => {
    const item = layoutCaptions(fakeCtx, cues, tMs, palette).find((i) => i.text === text);
    return item ? item.alpha : 0;
  };
  assert.equal(alpha(120, "first cue"), 1);
  assert.equal(alpha(999, "first cue"), 1);
  assert.ok(alpha(1075, "first cue") < 1 && alpha(1075, "first cue") > 0);
  assert.equal(alpha(1150, "first cue"), 0);
  assert.equal(alpha(1420, "second cue"), 1);
  assert.equal(alpha(1999, "second cue"), 1);
  // a cue that follows directly replaces the text at once: no blink, no double text
  assert.equal(alpha(2000, "second cue"), 0);
  assert.equal(alpha(2000, "third cue"), 1);
  // overlapping cues: the previous cue is cut off before the fade can overlap the next
  const overlap = [
    { start_ms: 0, end_ms: 1000, text: "before overlap" },
    { start_ms: 800, end_ms: 1600, text: "after overlap" },
  ];
  const overlapItems = layoutCaptions(fakeCtx, overlap, 850, palette);
  assert.deepEqual(
    overlapItems.map((i) => i.text),
    ["after overlap"],
  );
  assert.equal(
    layoutCaptions(fakeCtx, overlap, 799, palette).map((i) => i.text)[0],
    "before overlap",
  );
});

test("CPU and wall limits grow with the length of the video and never shrink", () => {
  const limits = { cpu_seconds: 300, wall_timeout_ms: 300000, memory_mb: 3072 };
  const short = limitsForDuration(limits, 2000);
  assert.deepEqual([short.cpu_seconds, short.wall_timeout_ms], [300, 300000]);
  const long = limitsForDuration(limits, 80000);
  assert.deepEqual([long.cpu_seconds, long.wall_timeout_ms, long.memory_mb], [3000, 3000000, 3072]);
});
