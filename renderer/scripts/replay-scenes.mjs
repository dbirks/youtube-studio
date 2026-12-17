#!/usr/bin/env node
// Replays a scenes root through the renderer's pre-draw checks: the same import
// scan and TypeScript check that compileScene() runs before any browser starts
// (src/compile.ts). No browser, no sandbox, no rendering.
//
//   node scripts/replay-scenes.mjs <root dir> [--json]
//
// <root dir> holds scene jobs as <...>/in/job-*/scene.ts beside
// <...>/out/job-*/result.json. Every scene found is compiled; the report says
// how many pass and groups the remaining errors by shape. --json prints one
// machine-readable object instead. Run `pnpm build` first.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const compilePath = path.join(here, "..", "build", "compile.js");
if (!fs.existsSync(compilePath)) {
  console.error("build/compile.js missing; run `pnpm build` first");
  process.exit(1);
}
const { compileScene } = await import(path.join(compilePath));

const args = process.argv.slice(2);
const asJson = args.includes("--json");
const rootArg = args.find((a) => !a.startsWith("--"));
if (!rootArg) {
  console.error("usage: node scripts/replay-scenes.mjs <root dir> [--json]");
  process.exit(1);
}
const root = path.resolve(rootArg);

function findResultFiles(dir, out) {
  let entries;
  try {
    entries = fs.readdirSync(dir, { withFileTypes: true });
  } catch {
    return out;
  }
  for (const entry of entries) {
    if (entry.name.startsWith(".")) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === "out") {
        for (const job of fs.readdirSync(full, { withFileTypes: true })) {
          if (job.isDirectory() && job.name.startsWith("job-")) {
            const result = path.join(full, job.name, "result.json");
            if (fs.existsSync(result)) out.push(result);
          }
        }
      } else {
        findResultFiles(full, out);
      }
    }
  }
  return out;
}

/** Group key for an error: code plus its message shape (position and literals removed). */
function groupKey(error) {
  const message = error.message
    .replace(/^scene\.ts:\d+:\d+: /, "")
    .replace(/0x[0-9a-f]+/gi, "N")
    .replace(/\d+(\.\d+)?/g, "N")
    .replace(/'[^']*'/g, "'S'")
    .replace(/"[^"]*"/g, '"S"')
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 100);
  return `${error.code} :: ${message}`;
}

const results = [];
for (const resultPath of findResultFiles(root, []).sort()) {
  const outDir = path.dirname(resultPath); // <X>/out/job-<id>
  const jobDir = path.basename(outDir);
  const xDir = path.dirname(path.dirname(outDir)); // <X>
  const scenePath = path.join(xDir, "in", jobDir, "scene.ts");
  let previous = null;
  try {
    previous = JSON.parse(fs.readFileSync(resultPath, "utf8"));
  } catch {
    previous = null;
  }
  if (!fs.existsSync(scenePath)) {
    results.push({
      scene: scenePath,
      job: jobDir,
      mode: previous?.mode ?? null,
      prevState: previous?.state ?? "no-result",
      prevCode: previous?.error?.code ?? null,
      ok: false,
      missing: true,
      errors: [],
    });
    continue;
  }
  const source = fs.readFileSync(scenePath, "utf8");
  let compiled;
  try {
    compiled = compileScene(source, jobDir);
  } catch (error) {
    compiled = { ok: false, errors: [{ code: "compile_crash", message: String(error) }] };
  }
  results.push({
    scene: path.relative(root, scenePath),
    job: jobDir,
    mode: previous?.mode ?? null,
    prevState: previous?.state ?? "no-result",
    prevCode: previous?.error?.code ?? null,
    ok: compiled.ok === true,
    errors: compiled.ok === true ? [] : compiled.errors,
  });
}

const okScenes = results.filter((r) => r.ok);
const failedScenes = results.filter((r) => !r.ok);
const groups = new Map();
for (const scene of failedScenes) {
  for (const error of scene.errors) {
    const key = groupKey(error);
    if (!groups.has(key)) groups.set(key, { count: 0, example: error.message, scenes: [] });
    const group = groups.get(key);
    group.count += 1;
    if (group.scenes.length < 6) group.scenes.push(scene.scene);
  }
}
const sortedGroups = [...groups.entries()].sort((a, b) => b[1].count - a[1].count);

if (asJson) {
  const report = {
    root,
    totals: {
      scenes: results.length,
      ok: okScenes.length,
      failed: failedScenes.length,
      byPrevState: results.reduce((acc, r) => {
        acc[`${r.mode ?? "?"}/${r.prevState}`] = (acc[`${r.mode ?? "?"}/${r.prevState}`] ?? 0) + 1;
        return acc;
      }, {}),
    },
    groups: sortedGroups.map(([key, g]) => ({ key, count: g.count, example: g.example })),
    scenes: results.map((r) => ({
      scene: r.scene,
      mode: r.mode,
      prevState: r.prevState,
      prevCode: r.prevCode,
      ok: r.ok,
      errors: r.errors.map((e) => e.message),
    })),
  };
  console.log(JSON.stringify(report, null, 2));
} else {
  const byMode = {};
  for (const r of results) {
    const key = `${r.mode ?? "?"}/${r.prevState}`;
    byMode[key] ??= { total: 0, ok: 0 };
    byMode[key].total += 1;
    if (r.ok) byMode[key].ok += 1;
  }
  console.log(`scenes under ${root}: ${results.length}`);
  for (const [key, v] of Object.entries(byMode).sort()) {
    console.log(`  ${key}: ${v.total} scenes, ${v.ok} pass the import+type check now`);
  }
  console.log(`pass: ${okScenes.length}/${results.length}, failed: ${failedScenes.length}`);
  console.log(`\nremaining errors, grouped (${sortedGroups.length} shapes):`);
  for (const [, group] of sortedGroups) {
    console.log(`  ${String(group.count).padStart(3)}x  ${group.example}`);
    for (const scene of group.scenes) console.log(`        ${scene}`);
  }
  console.log("\nfailed scenes:");
  for (const scene of failedScenes) {
    const first = scene.errors[0]?.message ?? "(no scene.ts)";
    console.log(
      `  ${scene.scene} [${scene.mode}/${scene.prevState} ${scene.prevCode ?? ""}] ${first}`,
    );
  }
}
