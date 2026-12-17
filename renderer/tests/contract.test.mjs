import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { compileScene } from "../build/compile.js";
import { readJobInput, sha256File, validateJob } from "../build/job.js";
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
