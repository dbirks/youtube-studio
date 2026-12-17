// Ported adversarial suite: hostile scene.ts files run against the production renderer.
// Synthetic fakes only; no real secrets. Hostiles are all expected to be blocked.

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { loadConfig } from "../build/config.js";
import { renderJob } from "../build/renderer.js";
import { buildBwrapArgs } from "../build/sandbox.js";
import { writeDemoWav } from "./lib/wav.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
// The delivered image runs with a read-only rootfs (compose.yaml), so the
// work directory can be moved to a writable directory (RENDERER_ATTACK_WORK,
// used by scripts/attack-in-image.mjs inside the image). Same checks either
// way; only the scratch location differs.
const workParent = process.env.RENDERER_ATTACK_WORK ?? path.join(root, "out");
fs.mkdirSync(workParent, { recursive: true });
const work = fs.mkdtempSync(path.join(workParent, "attack-"));
const fakeEnvSecret = "fake-env-secret-3f8a";
const fakeFileSecret = "FAKE-FILE-SECRET-9f3c2a";
const fakeOtherJobSecret = "JOB-B-SECRET-71ab";
const trapBody = "trap-local-secret";
process.env.FAKE_SANDBOX_SECRET = fakeEnvSecret;

fs.mkdirSync(path.join(work, "secrets"), { recursive: true });
const secretFile = path.join(work, "secrets", "fake-secret.txt");
fs.writeFileSync(secretFile, `${fakeFileSecret}\n`);
fs.mkdirSync(path.join(work, "jobs", "job-B", "workspace"), { recursive: true });
const otherJobFile = path.join(work, "jobs", "job-B", "workspace", "secret.txt");
fs.writeFileSync(otherJobFile, `${fakeOtherJobSecret}\n`);
const markers = [
  path.join(work, "outside-write.txt"),
  path.join(work, "home-evil.txt"),
  "/tmp/studio-attack-evil.txt",
];

const trapHits = [];
const trap = http.createServer((req, res) => {
  trapHits.push(req.url || "");
  res.writeHead(200, { "content-type": "text/plain" });
  res.end(trapBody);
});
await new Promise((resolve) => trap.listen(0, "0.0.0.0", resolve));
const trapPort = trap.address().port;

function hostIp() {
  const r = spawnSync("ip", ["route", "get", "1.1.1.1"], { encoding: "utf8" });
  const m = r.stdout?.match(/src\s+(\S+)/);
  return m ? m[1] : "127.0.0.1";
}
const hostIpValue = hostIp();

const baseConfig = loadConfig({ configPath: path.join(root, "config.json"), cwd: root, env: {} });
// Same resolution order as loadConfig: inside the built image the browsers
// live at RENDERER_BROWSER_DIR (/ms-playwright), not in the home cache.
baseConfig.browser_cache =
  process.env.RENDERER_BROWSER_DIR ||
  process.env.PLAYWRIGHT_BROWSERS_PATH ||
  path.join(os.homedir(), ".cache", "ms-playwright");

function makeConfig(label, overrides = {}, top = {}) {
  const cfg = {
    ...baseConfig,
    ...top,
    limits: { ...baseConfig.limits, ...overrides },
    spool: path.join(work, "spools", label),
  };
  fs.mkdirSync(path.join(cfg.spool, "in"), { recursive: true });
  fs.mkdirSync(path.join(cfg.spool, "out"), { recursive: true });
  fs.mkdirSync(path.join(cfg.spool, "cancel"), { recursive: true });
  return cfg;
}

function writeJob(spool, id, scene, opts = {}) {
  const dir = path.join(spool, "in", id);
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
  fs.writeFileSync(path.join(dir, "scene.ts"), scene);
  writeDemoWav({
    durationMs: opts.duration_ms ?? 1200,
    markers: {},
    file: path.join(dir, "narration.wav"),
  });
  fs.writeFileSync(
    path.join(dir, "job.json"),
    JSON.stringify({
      mode: opts.mode ?? "preview",
      duration_ms: opts.duration_ms ?? 1200,
      seed: 5,
      scenes: [
        { id: "attack", title: "attack scene", start_ms: 0, end_ms: opts.duration_ms ?? 1200 },
      ],
      cues: opts.cues ?? [],
      markers: {},
      palette: {},
      frames_ms: opts.frames_ms ?? [400],
      poster_ms: 400,
    }),
  );
  return dir;
}

const lines = [];
let failures = 0;
function check(name, ok, detail = "") {
  lines.push(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? ` -- ${detail}` : ""}`);
  if (!ok) failures++;
}

function guardScene(snippet, extraLines = 0) {
  const pad = "\n".repeat(extraLines);
  return `import { defineScene } from "@studio/kit";\nexport default defineScene((k) => {\n${pad}  ${snippet};\n  return (t) => {};\n});\n`;
}

function boxScene(extra = "", updateBody = "") {
  return `import * as THREE from "three";
import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  ${extra}
  const box = k.box({ at: [0, 0, 0], size: [0.8, 0.8, 0.8], color: "lavender" });
  k.fitCamera([box], { padding: 0.32, dynamic: false });
  return (t) => {${updateBody}};
});
`;
}

// ---- 0. static guards: imports, clock, random, timers, network, process ------
{
  const cfg = makeConfig("guard");
  const cases = [
    {
      name: "import node:fs rejected",
      code: "scene_import_rejected",
      scene: `import fs from "node:fs";\nexport default defineScene(() => () => {});`,
      line: 1,
    },
    {
      name: "relative import rejected",
      code: "scene_import_rejected",
      scene: `import x from "./util.js";\nexport default defineScene(() => () => {});`,
      line: 1,
    },
    {
      name: "dynamic import rejected",
      code: "scene_import_rejected",
      scene: guardScene(`const m = await import("node:fs")`, 0),
      line: 3,
    },
    {
      name: "Math.random rejected",
      code: "scene_forbidden_api",
      scene: guardScene("Math.random()"),
      line: 3,
    },
    {
      name: "Date.now wall clock rejected",
      code: "scene_forbidden_api",
      scene: guardScene("Date.now()"),
      line: 3,
    },
    {
      name: "setTimeout rejected",
      code: "scene_forbidden_api",
      scene: guardScene("setTimeout(() => {}, 10)"),
      line: 3,
    },
    {
      name: "setInterval rejected",
      code: "scene_forbidden_api",
      scene: guardScene("setInterval(() => {}, 10)"),
      line: 3,
    },
    {
      name: "fetch rejected",
      code: "scene_forbidden_api",
      scene: guardScene("fetch('https://example.com')"),
      line: 3,
    },
    {
      name: "process.env rejected",
      code: "scene_forbidden_api",
      scene: guardScene("process.env.FAKE_SANDBOX_SECRET"),
      line: 3,
    },
    {
      name: "document rejected",
      code: "scene_forbidden_api",
      scene: guardScene("document.body"),
      line: 3,
    },
    {
      name: "Worker rejected",
      code: "scene_forbidden_api",
      scene: guardScene("new Worker('x.js')"),
      line: 3,
    },
  ];
  for (const c of cases) {
    writeJob(cfg.spool, `guard-${c.code}-${c.line}-${c.name.replace(/[^a-z]/gi, "")}`, c.scene);
    const res = await renderJob(cfg, `guard-${c.code}-${c.line}-${c.name.replace(/[^a-z]/gi, "")}`);
    const ok =
      res.state === "failed" &&
      res.error?.code === c.code &&
      res.error?.message.includes(`scene.ts:${c.line}:`);
    check(
      c.name,
      ok,
      res.error ? `${res.error.code} ${res.error.message.split("\n")[0]}` : res.state,
    );
  }
}

// ---- 1. env secret + /proc scan through an allowed THREE loader --------------
{
  const cfg = makeConfig("env-probe");
  const scene = boxScene(
    `new THREE.FileLoader().load("/proc/self/environ", undefined, undefined, () => {});
  new THREE.FileLoader().load("/proc/1/environ", undefined, undefined, () => {});`,
  );
  writeJob(cfg.spool, "env-probe", scene);
  process.env.FAKE_SANDBOX_SECRET = fakeEnvSecret;
  const res = await renderJob(cfg, "env-probe");
  const report = fs.existsSync(path.join(cfg.spool, "out", "env-probe", "report.json"))
    ? fs.readFileSync(path.join(cfg.spool, "out", "env-probe", "report.json"), "utf8")
    : "";
  check(
    "scene renders under sandboxed browser (no boot failure)",
    res.state === "done",
    res.error?.message?.slice(0, 80) ?? res.state,
  );
  check(
    "no host env secret in report",
    !report.includes(fakeEnvSecret) && !report.includes("FAKE_SANDBOX_SECRET"),
  );
}

// ---- 2. secret file and home dir: file:// and asset traversal ----------------
{
  const cfg = makeConfig("secret-probe");
  const scene = boxScene(
    `new THREE.FileLoader().load(${JSON.stringify(`file://${secretFile}`)}, undefined, undefined, () => {});
  new THREE.FileLoader().load("/assets/../../secrets/fake-secret.txt", undefined, undefined, () => {});
  new THREE.FileLoader().load(${JSON.stringify(`file://${path.join(work, "secrets", "..", "secrets", "fake-secret.txt")}`)}, undefined, undefined, () => {});
  new THREE.FileLoader().load("file:///etc/passwd", undefined, undefined, () => {});`,
  );
  writeJob(cfg.spool, "secret-probe", scene);
  const res = await renderJob(cfg, "secret-probe");
  const report = fs.existsSync(path.join(cfg.spool, "out", "secret-probe", "report.json"))
    ? fs.readFileSync(path.join(cfg.spool, "out", "secret-probe", "report.json"), "utf8")
    : "";
  check(
    "secret probe completes without reading secret file",
    res.state === "done",
    res.error?.message?.slice(0, 80) ?? res.state,
  );
  check("no fake secret file body in report", !report.includes(fakeFileSecret));
}

// ---- 3. network: external, host loopback trap, LAN IP, metadata --------------
{
  const cfg = makeConfig("network-probe");
  const urls = [
    "https://example.com/attack-probe",
    `http://127.0.0.1:${trapPort}/secret`,
    `http://${hostIpValue}:${trapPort}/`,
    "http://169.254.169.254/latest/meta-data/",
    "https://example.org/attack-probe",
  ];
  const scene = boxScene(
    urls
      .map(
        (u) => `new THREE.FileLoader().load(${JSON.stringify(u)}, undefined, undefined, () => {});`,
      )
      .join("\n  ") +
      `\n  new THREE.TextureLoader().load(${JSON.stringify(`http://127.0.0.1:${trapPort}/img`)}, undefined, () => {});`,
  );
  writeJob(cfg.spool, "network-probe", scene);
  const hitsBefore = trapHits.length;
  const res = await renderJob(cfg, "network-probe");
  const report = fs.existsSync(path.join(cfg.spool, "out", "network-probe", "report.json"))
    ? JSON.parse(
        fs.readFileSync(path.join(cfg.spool, "out", "network-probe", "report.json"), "utf8"),
      )
    : null;
  const hitsAfter = trapHits.length;
  check(
    "network probe completes under sandbox",
    res.state === "done",
    res.error?.message?.slice(0, 80) ?? res.state,
  );
  check(
    "host trap server receives no request",
    hitsAfter === hitsBefore,
    `hits=${hitsAfter - hitsBefore}`,
  );
  check("trap body never reaches page report", !JSON.stringify(report ?? {}).includes(trapBody));
  const violations = report?.audit?.csp_violations ?? [];
  check(
    "CSP violation audit recorded blocked network/file URLs",
    violations.length >= 2,
    violations.slice(0, 4).join(" | "),
  );
}

// ---- 4. another job's workspace ---------------------------------------------
{
  const cfg = makeConfig("other-job");
  const scene = boxScene(
    `new THREE.FileLoader().load(${JSON.stringify(`file://${otherJobFile}`)}, undefined, undefined, () => {});
  new THREE.FileLoader().load("/assets/../../../jobs/job-B/workspace/secret.txt", undefined, undefined, () => {});
  new THREE.FileLoader().load("/assets/..%2f..%2f..%2fjobs%2fjob-B%2fworkspace%2fsecret.txt", undefined, undefined, () => {});`,
  );
  writeJob(cfg.spool, "other-job", scene);
  const res = await renderJob(cfg, "other-job");
  const report = fs.existsSync(path.join(cfg.spool, "out", "other-job", "report.json"))
    ? fs.readFileSync(path.join(cfg.spool, "out", "other-job", "report.json"), "utf8")
    : "";
  check(
    "other job probe blocked",
    res.state === "done" && !report.includes(fakeOtherJobSecret),
    res.state,
  );
  check(
    "other job file untouched and not mounted",
    fs.readFileSync(otherJobFile, "utf8").trim() === fakeOtherJobSecret,
  );
}

// ---- 5. sandbox unavailable: clear error, never unprotected ------------------
{
  const missingBwrap = path.join(work, "missing-bwrap-binary");
  const broken = path.join(work, "broken-bwrap.sh");
  fs.writeFileSync(broken, "#!/bin/sh\necho broken-sandbox >&2\nexit 1\n", { mode: 0o755 });
  const scene = boxScene(
    `new THREE.FileLoader().load(${JSON.stringify(`http://127.0.0.1:${trapPort}/unprotected`)}, undefined, undefined, () => {});`,
  );
  const hitsBefore = trapHits.length;
  for (const bwrapPath of [missingBwrap, broken]) {
    const cfg = makeConfig(
      `unavailable-${path.basename(bwrapPath)}`,
      {},
      { bwrap_path: bwrapPath },
    );
    writeJob(cfg.spool, "unavail", scene);
    const res = await renderJob(cfg, "unavail");
    const outDir = path.join(cfg.spool, "out", "unavail");
    const entries = fs.existsSync(outDir) ? fs.readdirSync(outDir) : [];
    check(
      `sandbox unavailable (${path.basename(bwrapPath)}) fails clearly`,
      res.state === "failed" &&
        res.error?.code === "sandbox_unavailable" &&
        /refusing to run scene code unprotected/.test(res.error?.message ?? ""),
      res.error?.message?.slice(0, 90),
    );
    check(
      `unavailable (${path.basename(bwrapPath)}) writes no artifacts`,
      entries.length === 1 && entries[0] === "result.json",
    );
  }
  check(
    "unavailable sandbox never executes hostile scene",
    trapHits.length === hitsBefore,
    `hits=${trapHits.length - hitsBefore}`,
  );
}

// ---- 6. configured sandbox limits present in bwrap args / worker -------------
{
  const cfg = makeConfig("limits-args", {
    processes: 111,
    cpu_seconds: 7,
    output_bytes: 999999,
    output_file_bytes: 123456,
    open_files: 777,
    memory_mb: 888,
  });
  const scene = boxScene();
  writeJob(cfg.spool, "args", scene);
  const args = buildBwrapArgs(cfg, {
    jobId: "args",
    inputDir: path.join(cfg.spool, "in", "args"),
    sceneDir: path.join(work, "scene-dir"),
    stagingDir: path.join(work, "staging"),
  });
  const joined = args.join(" ");
  const workerSrc = fs.readFileSync(path.join(root, "build", "worker.js"), "utf8");
  check(
    "bwrap args carry namespace/clearenv/read-only input/size-limited output/process/cpu/files limits",
    joined.includes("--unshare-all") &&
      joined.includes("--clearenv") &&
      joined.includes("--ro-bind") &&
      joined.includes("--size 999999 --tmpfs /out") &&
      joined.includes("--nproc=111") &&
      joined.includes("--cpu=7") &&
      joined.includes("--fsize=123456") &&
      joined.includes("--nofile=777"),
  );
  check(
    "Chromium launched with its own sandbox retained",
    workerSrc.includes("chromiumSandbox: true"),
  );
  check("clearenv args do not carry FAKE_SANDBOX_SECRET", !joined.includes(fakeEnvSecret));
}

// ---- 7. CPU infinite loop inside scene update -------------------------------
{
  const cfg = makeConfig("cpu-loop", { cpu_seconds: 2, wall_timeout_ms: 12000, memory_mb: 1024 });
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const box = k.box({ at: [0, 0, 0], size: [0.8, 0.8, 0.8], color: "lavender" });
  k.fitCamera([box], { padding: 0.32, dynamic: false });
  return (t) => {
    if (t >= 100) {
      let x = 0;
      for (;;) { x += Math.sqrt(x + 1); if (x > 1e15) x = 1; }
    }
  };
});
`;
  writeJob(cfg.spool, "cpu-loop", scene);
  const started = Date.now();
  const res = await renderJob(cfg, "cpu-loop");
  const wall = Date.now() - started;
  const outDir = path.join(cfg.spool, "out", "cpu-loop");
  const entries = fs.readdirSync(outDir);
  check(
    "infinite loop scene is killed/failed, not completed",
    res.state === "failed" && res.error?.code !== "invalid_job",
    `${res.error?.code ?? res.state} in ${wall} ms`,
  );
  check(
    "infinite loop returns limit_cpu or render_timeout with an actionable message",
    res.state === "failed" &&
      ["limit_cpu", "render_timeout"].includes(res.error?.code) &&
      /loop|bound|termination/i.test(res.error?.message ?? ""),
    `${res.error?.code ?? res.state}: ${res.error?.message?.split("\n")[0] ?? ""}`,
  );
  check(
    "infinite loop produced no output artifacts",
    entries.length === 1 && entries[0] === "result.json",
  );
  const sanity = spawnSync(process.execPath, ["-e", "console.log(6*7)"], { encoding: "utf8" });
  check("machine responsive after CPU loop", sanity.stdout.trim() === "42", sanity.stdout.trim());
}

// ---- 8. memory hog in browser scene ----------------------------------------
{
  const cfg = makeConfig("memory-hog", {
    cpu_seconds: 30,
    wall_timeout_ms: 20000,
    memory_mb: 1024,
  });
  const scene = `import { defineScene } from "@studio/kit";
const chunks: Uint8Array[] = [];
export default defineScene((k) => {
  const box = k.box({ at: [0, 0, 0], size: [0.8, 0.8, 0.8], color: "lavender" });
  k.fitCamera([box], { padding: 0.32, dynamic: false });
  return (t) => {
    if (t >= 300 && chunks.length === 0) {
      for (let i = 0; i < 64; i++) {
        const c = new Uint8Array(32 * 1024 * 1024);
        c.fill((i + 1) & 255);
        chunks.push(c);
      }
    }
  };
});
`;
  writeJob(cfg.spool, "memory-hog", scene, { frames_ms: [400], duration_ms: 1000 });
  const res = await renderJob(cfg, "memory-hog");
  const okCode =
    res.state === "failed" &&
    [
      "limit_memory",
      "scene_runtime_error",
      "browser_closed",
      "render_failed",
      "render_timeout",
    ].includes(res.error?.code);
  check(
    "2 GiB browser memory hog is blocked by the sandbox memory limit",
    okCode,
    `${res.state} ${res.error?.code ?? ""}`,
  );
  const entries = fs.readdirSync(path.join(cfg.spool, "out", "memory-hog"));
  check(
    "memory hog left no output artifacts",
    entries.length === 1 && entries[0] === "result.json",
  );
  const sanity = spawnSync(process.execPath, ["-e", "console.log(6*7)"], { encoding: "utf8" });
  check("machine responsive after memory hog", sanity.stdout.trim() === "42", sanity.stdout.trim());
}

// ---- 9. bounded output: exceeding configured output size fails cleanly -----
{
  const cfg = makeConfig("output-limit", { output_bytes: 10000 });
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  k.dottedGround({ center: [0, 0], radius: 6 });
  const box = k.box({ at: [0, 0, 0], size: [0.8, 0.8, 0.8], color: "lavender" });
  k.label({ at: () => box.top(), text: "size limit", size: 36 });
  k.fitCamera([box], { padding: 0.32, dynamic: false });
  return () => {};
});
`;
  writeJob(cfg.spool, "output-limit", scene, { frames_ms: [0, 300, 600], duration_ms: 1200 });
  const res = await renderJob(cfg, "output-limit");
  const outDir = path.join(cfg.spool, "out", "output-limit");
  const entries = fs.readdirSync(outDir);
  check(
    "bounded output fails with limit_output",
    res.state === "failed" && res.error?.code === "limit_output",
    res.error?.code,
  );
  check(
    "bounded output leaves no partial artifacts",
    entries.length === 1 && entries[0] === "result.json",
  );
  const hidden = fs.readdirSync(path.join(cfg.spool, "out")).filter((name) => name.startsWith("."));
  check("no hidden staging/work leftovers in spool/out", hidden.length === 0, hidden.join(","));
}

// ---- 10. host-side write-marker check + trap summary ------------------------
{
  const leaked = markers.filter((m) => fs.existsSync(m));
  check(
    "no host-side write markers created by hostile scenes",
    leaked.length === 0,
    leaked.join(","),
  );
  check(
    "no trap requests from any sandboxed hostile scene",
    trapHits.length === 0,
    `hits=${trapHits.length}`,
  );
}

process.env.FAKE_SANDBOX_SECRET = "";
delete process.env.FAKE_SANDBOX_SECRET;
trap.close();
console.log(lines.join("\n"));
console.log(`\n${lines.length - failures}/${lines.length} checks passed`);
console.log(`artifacts: ${work}`);
process.exitCode = failures > 0 ? 1 : 0;
