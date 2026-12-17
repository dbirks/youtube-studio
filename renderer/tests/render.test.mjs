import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { loadConfig } from "../build/config.js";
import { renderJob } from "../build/renderer.js";
import { makeSpool, root, simpleScene, testConfig, writeJob } from "./helpers.mjs";

function pngSize(buf) {
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) };
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

const spool = makeSpool("render");
const config = testConfig(spool);

test("preview renders chosen half-size PNG frames, report and hashes", async () => {
  writeJob(spool, "preview-basic", {
    duration_ms: 2000,
    frames_ms: [0, 600, 1400],
    markers: { beat: 800 },
    cues: [{ start_ms: 200, end_ms: 1900, text: "A single box." }],
    scene: simpleScene({
      move: true,
      extra: `k.text({ at: [90, 120], text: "test preview", size: 36 });`,
    }),
    assets: { "note.txt": "asset" },
  });
  const result = await renderJob(config, "preview-basic");
  const outDir = path.join(spool, "out", "preview-basic");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  assert.equal(result.error, null);
  assert.equal(result.mode, "preview");
  assert.equal(result.ffprobe, null);
  assert.equal(result.outputs.video, null);
  assert.equal(result.outputs.poster, null);
  assert.equal(result.report, "report.json");
  assert.ok(fs.existsSync(path.join(outDir, "report.json")));
  assert.ok(!fs.existsSync(path.join(outDir, "video.mp4")));
  assert.ok(!fs.existsSync(path.join(outDir, "poster.png")));
  const frames = fs.readdirSync(path.join(outDir, "frames")).sort();
  assert.deepEqual(frames, ["frame-0000.png", "frame-0018.png", "frame-0042.png"]);
  for (const name of frames) {
    const size = pngSize(fs.readFileSync(path.join(outDir, "frames", name)));
    assert.deepEqual(size, { width: 540, height: 960 });
    assert.equal(result.hashes.output.frames[name].length, 64);
  }
  assert.equal(result.layout_problems.length, 0, JSON.stringify(result.layout_problems));
  assert.equal(result.hashes.input.assets["note.txt"].length, 64);
  assert.equal(result.hashes.input_sha256, result.hashes.input_sha256);
  assert.ok(result.timings.total_ms > 0);
  assert.ok(result.timings.compile_ms > 0);
  assert.ok(result.timings.sandbox_wall_ms > 0);
  assert.ok(result.timings.ms_per_frame > 0);
  const report = JSON.parse(fs.readFileSync(path.join(outDir, "report.json"), "utf8"));
  assert.equal(report.mode, "preview");
  assert.equal(report.frames, 60);
  assert.equal(report.audit.csp_violations.length, 0);
  assert.equal(report.motion.ok, true);
});

test("layout report catches small, outside, overlapping, caption collision, contrast and covered labels", async () => {
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  k.text({ at: [10, 10], text: "outside", size: 20 });
  k.text({ at: [300, 300], text: "overlap one", size: 36 });
  k.text({ at: [300, 300], text: "overlap two", size: 36 });
  k.text({ at: [90, 1385], text: "dark caption collision", size: 36, color: "#3a3550" });
  const big = k.box({ at: [0, 0, 0], size: [10, 10, 10], color: "lavender" });
  k.label({ at: big.top(), text: "covered", size: 36 });
  k.fitCamera([big], { padding: 0.02, dynamic: false });
  return () => {};
});
`;
  writeJob(spool, "layout-problems", {
    duration_ms: 2000,
    frames_ms: [500],
    cues: [{ start_ms: 0, end_ms: 2000, text: "Caption lives here." }],
    scene,
  });
  const result = await renderJob(config, "layout-problems");
  assert.equal(result.state, "done");
  const codes = new Set(result.layout_problems.map((p) => p.code));
  for (const expected of [
    "text_too_small",
    "text_outside_safe_area",
    "text_overlaps_text",
    "text_overlaps_caption",
    "contrast_below_4_5",
    "label_covered_by_geometry",
  ]) {
    assert.ok(codes.has(expected), `missing ${expected}; got ${[...codes].join(",")}`);
  }
  const report = JSON.parse(
    fs.readFileSync(path.join(spool, "out", "layout-problems", "report.json"), "utf8"),
  );
  assert.equal(report.problem_frames.length, 1);
  assert.ok(
    report.problem_frames[0].safe_area_share >= 0 && report.problem_frames[0].safe_area_share <= 1,
  );
});

test("motion report flags a scene with no visible change for over 6 s", async () => {
  writeJob(spool, "static-scene", {
    duration_ms: 7000,
    frames_ms: [1000],
    scene: simpleScene({ move: false }),
  });
  const result = await renderJob(config, "static-scene");
  assert.equal(result.state, "done");
  assert.ok(result.layout_problems.some((p) => p.code === "no_motion_over_6s"));
  assert.equal(result.layout_summary.motion_ok, false);
  assert.ok(result.layout_summary.longest_static_ms > 6000);
});

test("final renders 1080x1920 30 fps MP4 with poster, sampled frames, audio and ffprobe facts", async () => {
  writeJob(spool, "final-basic", {
    mode: "final",
    duration_ms: 1000,
    poster_ms: 500,
    markers: { beat: 400 },
    cues: [{ start_ms: 100, end_ms: 1000, text: "One second of movement." }],
    scene: simpleScene({ move: true }),
  });
  const result = await renderJob(config, "final-basic");
  const outDir = path.join(spool, "out", "final-basic");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  assert.equal(result.mode, "final");
  assert.equal(result.outputs.video, "video.mp4");
  assert.equal(result.outputs.poster, "poster.png");
  assert.deepEqual(result.outputs.frames, ["frames/frame-0000.png", "frames/frame-0029.png"]);
  assert.ok(fs.existsSync(path.join(outDir, "video.mp4")));
  assert.ok(fs.existsSync(path.join(outDir, "poster.png")));
  assert.equal(pngSize(fs.readFileSync(path.join(outDir, "poster.png"))).width, 1080);
  assert.equal(pngSize(fs.readFileSync(path.join(outDir, "poster.png"))).height, 1920);
  assert.equal(pngSize(fs.readFileSync(path.join(outDir, "frames", "frame-0000.png"))).width, 1080);
  const facts = result.ffprobe;
  assert.equal(facts.width, 1080);
  assert.equal(facts.height, 1920);
  assert.equal(facts.codec, "h264");
  assert.equal(facts.pix_fmt, "yuv420p");
  assert.equal(facts.r_frame_rate, "30/1");
  assert.equal(facts.nb_frames, 30);
  assert.equal(facts.nb_read_frames, 30);
  assert.equal(facts.has_audio, true);
  assert.equal(facts.audio_codec, "aac");
  assert.ok(Math.abs(facts.format_duration - 1) < 0.08);
  assert.equal(result.layout_problems.length, 0, JSON.stringify(result.layout_problems));
  assert.equal(result.hashes.output.video_sha256.length, 64);
  assert.equal(result.hashes.output.poster_sha256.length, 64);
});

test("repeated job_id with equal input hashes returns the stored result; changed input rerenders", async () => {
  const outDir = path.join(spool, "out", "preview-basic");
  const before = fs.readFileSync(path.join(outDir, "result.json"), "utf8");
  const mtime = fs.statSync(path.join(outDir, "result.json")).mtimeMs;
  const stored = await renderJob(config, "preview-basic");
  assert.equal(fs.readFileSync(path.join(outDir, "result.json"), "utf8"), before);
  assert.equal(fs.statSync(path.join(outDir, "result.json")).mtimeMs, mtime);
  assert.deepEqual(stored.hashes.input, JSON.parse(before).hashes.input);
  const inputDir = path.join(spool, "in", "preview-basic");
  fs.writeFileSync(
    path.join(inputDir, "scene.ts"),
    simpleScene({
      text: "changed box",
      extra: `k.text({ at: [90, 120], text: "changed", size: 36 });`,
    }),
  );
  const changed = await renderJob(config, "preview-basic");
  assert.equal(changed.state, "done", JSON.stringify(changed.error));
  assert.notEqual(changed.hashes.input_sha256, stored.hashes.input_sha256);
  assert.notEqual(fs.readFileSync(path.join(outDir, "result.json"), "utf8"), before);
});

test("removed cancel marker: cancel before start writes cancelled state and wipes artifacts", async () => {
  writeJob(spool, "cancel-start", { duration_ms: 2000, frames_ms: [500], scene: simpleScene() });
  const cancelFile = path.join(spool, "cancel", "cancel-start");
  fs.writeFileSync(cancelFile, "cancel");
  const result = await renderJob(config, "cancel-start");
  const outDir = path.join(spool, "out", "cancel-start");
  assert.equal(result.state, "cancelled");
  assert.equal(result.error.code, "cancelled");
  assert.deepEqual(fs.readdirSync(outDir), ["result.json"]);
  assert.equal(result.outputs.frames.length, 0);
  fs.rmSync(cancelFile);
});

test("cancel during render kills the sandbox and leaves only a cancelled result", async () => {
  writeJob(spool, "cancel-during", {
    mode: "final",
    duration_ms: 2000,
    cues: [{ start_ms: 200, end_ms: 1800, text: "Cancel me while rendering." }],
    scene: simpleScene({ move: true }),
  });
  const cancelFile = path.join(spool, "cancel", "cancel-during");
  const promise = renderJob(config, "cancel-during");
  await delay(1900);
  fs.writeFileSync(cancelFile, "cancel");
  const result = await promise;
  const outDir = path.join(spool, "out", "cancel-during");
  assert.equal(result.state, "cancelled", JSON.stringify(result.error));
  assert.equal(result.error.code, "cancelled");
  assert.ok(result.timings.sandbox_wall_ms > 0);
  assert.deepEqual(fs.readdirSync(outDir), ["result.json"]);
  assert.ok(fs.existsSync(cancelFile));
  fs.rmSync(cancelFile);
});

test("sandbox unavailable fails clearly and never runs the job unprotected", async () => {
  const missing = path.join(root, "out", "no-such-bwrap-binary");
  const brokenScript = path.join(root, "out", "test-broken-bwrap.sh");
  fs.writeFileSync(brokenScript, "#!/bin/sh\necho broken-sandbox >&2\nexit 1\n", { mode: 0o755 });
  writeJob(spool, "sandbox-missing", { duration_ms: 1000, frames_ms: [400], scene: simpleScene() });
  for (const bwrapPath of [missing, brokenScript]) {
    const local = loadConfig({ configPath: path.join(root, "config.json"), cwd: root, env: {} });
    local.spool = spool;
    local.limits = { ...local.limits };
    local.bwrap_path = bwrapPath;
    const result = await renderJob(local, "sandbox-missing");
    assert.equal(result.state, "failed", bwrapPath);
    assert.equal(result.error.code, "sandbox_unavailable", bwrapPath);
    assert.match(result.error.message, /refusing to run scene code unprotected/, bwrapPath);
    const outDir = path.join(spool, "out", "sandbox-missing");
    assert.deepEqual(fs.readdirSync(outDir), ["result.json"], bwrapPath);
  }
});

test("output size limit fails with limit_output and leaves no partial artifacts", async () => {
  const local = testConfig(spool);
  local.limits = { ...local.limits, output_bytes: 12000 };
  writeJob(spool, "output-limit", {
    duration_ms: 2000,
    frames_ms: [0, 500, 1000, 1500],
    scene: simpleScene(),
  });
  const result = await renderJob(local, "output-limit");
  assert.equal(result.state, "failed");
  assert.equal(result.error.code, "limit_output");
  assert.deepEqual(fs.readdirSync(path.join(spool, "out", "output-limit")), ["result.json"]);
});

test("invalid job writes a failed result with invalid_job", async () => {
  const dir = path.join(spool, "in", "bad-job");
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, "job.json"), '{"mode":"nope"}');
  const result = await renderJob(config, "bad-job");
  assert.equal(result.state, "failed");
  assert.equal(result.error.code, "invalid_job");
  assert.equal(result.mode, null);
  assert.deepEqual(fs.readdirSync(path.join(spool, "out", "bad-job")), ["result.json"]);
});

test("label_crossed_by_arrow flags locked labels on an arrow or connector, and a clear placement is not flagged", async () => {
  const badScene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const arrow = k.arrow([-0.8, 0, 0], [-0.8, 2, 0], { color: "accent", radius: 0.05, head: false });
  const connector = k.connector([[-1.2, 1.5, 0], [1.2, 1.5, 0]], { color: "lavender", radius: 0.05, head: false });
  k.label({ at: [-0.8, 1.1, 0], text: "arrow crossed", size: 36, locked: true, offset: [-143, -14] });
  k.label({ at: [0.6, 1.5, 0], text: "connector crossed", size: 36, locked: true, offset: [-183, -14] });
  k.fitCamera([arrow.object, connector.object], { padding: 0.32, dynamic: false });
  return () => {};
});
`;
  writeJob(spool, "arrow-cross-bad", { duration_ms: 1200, frames_ms: [500], scene: badScene });
  const bad = await renderJob(config, "arrow-cross-bad");
  assert.equal(bad.state, "done", JSON.stringify(bad.error));
  const crossed = bad.layout_problems.filter((p) => p.code === "label_crossed_by_arrow");
  assert.ok(crossed.length >= 2, JSON.stringify(bad.layout_problems));
  assert.ok(crossed.some((p) => /arrow-/.test(p.message)));
  assert.ok(crossed.some((p) => /arrow-/.test(p.message)));

  const goodScene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const arrow = k.arrow([-0.8, 0, 0], [-0.8, 2, 0], { color: "accent", radius: 0.05, head: false });
  const connector = k.connector([[-1.2, 1.5, 0], [1.2, 1.5, 0]], { color: "lavender", radius: 0.05, head: false });
  k.label({ at: [-0.8, 1.1, 0], text: "clear", size: 36, locked: true, offset: [-130, 0] });
  k.label({ at: [0.6, 1.5, 0], text: "clear", size: 36, locked: true, offset: [-20, -70] });
  k.fitCamera([arrow.object, connector.object], { padding: 0.32, dynamic: false });
  return () => {};
});
`;
  writeJob(spool, "arrow-cross-good", { duration_ms: 1200, frames_ms: [500], scene: goodScene });
  const good = await renderJob(config, "arrow-cross-good");
  assert.equal(good.state, "done", JSON.stringify(good.error));
  assert.ok(
    !good.layout_problems.some((p) => p.code === "label_crossed_by_arrow"),
    JSON.stringify(good.layout_problems),
  );
});

test("label_nearer_other_object flags a label closer to another labelled box than its own anchor", async () => {
  const badScene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const a = k.box({ at: [-2, 0, 0], size: [1, 1.4, 1], color: "lavender" });
  const b = k.box({ at: [2, 0, 0], size: [1, 1.4, 1], color: "lavender" });
  k.label({ at: () => b.top(), text: "beta", size: 36 });
  k.label({ at: () => a.top(), text: "alpha", size: 36, locked: true, offset: [480, -10] });
  k.fitCamera([a, b], { azimuth: 0, padding: 0.12, dynamic: false });
  return () => {};
});
`;
  writeJob(spool, "label-nearer-bad", { duration_ms: 1200, frames_ms: [500], scene: badScene });
  const bad = await renderJob(config, "label-nearer-bad");
  assert.equal(bad.state, "done", JSON.stringify(bad.error));
  assert.ok(
    bad.layout_problems.some((p) => p.code === "label_nearer_other_object"),
    JSON.stringify(bad.layout_problems),
  );

  const goodScene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const a = k.box({ at: [-2, 0, 0], size: [1, 1.4, 1], color: "lavender" });
  const b = k.box({ at: [2, 0, 0], size: [1, 1.4, 1], color: "lavender" });
  k.label({ at: () => a.top(), text: "alpha", size: 36 });
  k.label({ at: () => b.top(), text: "beta", size: 36 });
  k.fitCamera([a, b], { azimuth: 0, padding: 0.12, dynamic: false });
  return () => {};
});
`;
  writeJob(spool, "label-nearer-good", { duration_ms: 1200, frames_ms: [500], scene: goodScene });
  const good = await renderJob(config, "label-nearer-good");
  assert.equal(good.state, "done", JSON.stringify(good.error));
  assert.equal(good.layout_problems.length, 0, JSON.stringify(good.layout_problems));
});

test("bars center value labels above their own horizontal baseline and keep largest highest", async () => {
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const bars = k.bars({
    at: [-2.4, 0, -0.5],
    items: [
      { label: "baseline", value: 67.3, unit: "ms/frame", color: "muted" },
      { label: "bwrap", value: 71.0, unit: "ms/frame", color: "lavender" },
      { label: "container", value: 78.3, unit: "ms/frame", color: "accent" },
    ],
    maxHeight: 4.6,
    spacing: 2.2,
    barWidth: 1,
    barDepth: 1,
    labelSize: 36,
    valueFormat: (item: { value: number; unit: string }) => item.value.toFixed(1) + " " + item.unit,
  });
  k.fitCamera([bars], { padding: 0.02, dynamic: false });
  return () => {};
});
`;
  writeJob(spool, "bars-layout", { duration_ms: 1200, frames_ms: [500], scene });
  const result = await renderJob(config, "bars-layout");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  assert.equal(result.layout_problems.length, 0, JSON.stringify(result.layout_problems));
  const report = JSON.parse(
    fs.readFileSync(path.join(spool, "out", "bars-layout", "report.json"), "utf8"),
  );
  const items = report.problem_frames[0].items;
  const values = items.filter((it) => it.kind === "label" && /ms\/frame/.test(it.text));
  assert.equal(values.length, 3);
  for (const label of values) {
    const centerX = (label.bounds.x1 + label.bounds.x2) / 2;
    assert.ok(Math.abs(centerX - label.anchor.x) < 0.6, JSON.stringify(label));
  }
  const byText = new Map(values.map((it) => [it.text.split(" ")[0], it]));
  const y673 = byText.get("67.3").anchor.y;
  const y710 = byText.get("71.0").anchor.y;
  const y783 = byText.get("78.3").anchor.y;
  assert.ok(y783 < y710 && y710 < y673, `anchor y: ${y783} ${y710} ${y673}`);
  const categories = items.filter(
    (it) => it.kind === "label" && ["baseline", "bwrap", "container"].includes(it.text),
  );
  assert.equal(categories.length, 3);
  for (const label of categories) {
    assert.ok(Math.abs(label.anchor.y - categories[0].anchor.y) < 0.6, JSON.stringify(label));
  }
});

test("an unbounded loop in update returns limit_cpu or render_timeout with an actionable message", async () => {
  const local = testConfig(spool);
  local.limits = { ...local.limits, cpu_seconds: 1, wall_timeout_ms: 5000, memory_mb: 1024 };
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
  writeJob(spool, "cpu-loop-test", { duration_ms: 1200, frames_ms: [500], scene });
  const result = await renderJob(local, "cpu-loop-test");
  assert.equal(result.state, "failed");
  assert.ok(
    ["limit_cpu", "render_timeout"].includes(result.error.code),
    JSON.stringify(result.error),
  );
  assert.match(result.error.message, /loop|bound|termination|CPU/i);
  assert.deepEqual(fs.readdirSync(path.join(spool, "out", "cpu-loop-test")), ["result.json"]);
});

test("frame skipping never freezes a change made with plain three.js or kit methods", async () => {
  // Step n changes exactly one property, so a property the skip check misses repeats a frame.
  // Steps 0..11 are plain three.js mutations; steps 12..21 are kit handle methods;
  // steps 22 and 23 change values inside a custom shader.
  const scene = `import * as THREE from "three";
import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  k.box({ at: [0, 0, 0], size: [8, 0.2, 8] });
  const add = <T extends THREE.Object3D>(o: T, x: number, y: number, z: number): T => {
    o.position.set(x, y, z);
    k.scene.add(o);
    return o;
  };
  const dots = new THREE.DataTexture(new Uint8Array([255, 255, 255, 255, 0, 0, 0, 255]), 2, 1);
  dots.wrapS = THREE.RepeatWrapping;
  dots.needsUpdate = true;
  const spriteMat = new THREE.SpriteMaterial({ color: 0xff8800 });
  add(new THREE.Sprite(spriteMat), 1, 2, 1).scale.set(2, 1, 1);
  const glow = new THREE.MeshStandardMaterial({ color: 0x222222, emissive: 0x000000 });
  add(new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), glow), 4, 1, 1);
  const mapped = new THREE.MeshBasicMaterial({ map: dots });
  add(new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), mapped), 7, 1, 1);
  const pointMat = new THREE.PointsMaterial({ color: 0xffffff, size: 10, sizeAttenuation: false });
  const pointGeo = new THREE.BufferGeometry();
  pointGeo.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0], 3));
  add(new THREE.Points(pointGeo, pointMat), 1, 2, 5);
  const morphGeo = new THREE.BoxGeometry(1, 1, 1);
  const base = morphGeo.getAttribute("position");
  const tall = Array.from(base.array, (v, i) => (i % 3 === 1 ? v * 3 : v));
  morphGeo.morphAttributes.position = [new THREE.Float32BufferAttribute(tall, 3)];
  const morph = add(new THREE.Mesh(morphGeo, new THREE.MeshBasicMaterial({ color: 0x66ccff })), 4, 1, 5);
  morph.updateMorphTargets();
  add(new THREE.Mesh(new THREE.PlaneGeometry(8, 8), new THREE.MeshStandardMaterial()), 4, 0.4, 4).rotation.x = -Math.PI / 2;
  const spot = add(new THREE.SpotLight(0xffffff, 400, 0, 0.2), 4, 8, 4);
  const sky = new THREE.HemisphereLight(0x222222, 0x222222, 1);
  k.scene.add(sky);
  const dashMat = new THREE.LineDashedMaterial({ color: 0xffffff, dashSize: 0.2, gapSize: 0.2 });
  const line = add(
    new THREE.Line(
      new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(0, 0, 0), new THREE.Vector3(8, 0, 0)]),
      dashMat,
    ), 0, 3, 8);
  line.computeLineDistances();
  const shader = new THREE.ShaderMaterial({
    uniforms: { level: { value: 0 }, tints: { value: [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 0, 0)] } },
    vertexShader: "void main() { gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }",
    fragmentShader: "uniform float level; uniform vec3 tints[2]; void main() { gl_FragColor = vec4(tints[0] + tints[1] + vec3(0.0, level, 0.0), 1.0); }",
  });
  add(new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), shader), 7, 1, 7);
  const table = k.table({ at: [0, 1.4, 0], rows: 2, cols: 2, height: 0.25 });
  const rows = k.rows({ at: [4, 0, 4], count: 2, thickness: 0.3, gap: 0.1 });
  const cells = k.cells({ at: [0, 1, 4], rows: 2, cols: 2 }); // above the plain-three plane at y=0.4
  const ground = k.dottedGround({ center: [0, 0], radius: 6, opacity: 0.6 });
  const arrow = k.arrow([1, 2.6, 1], [4, 2.6, 4], { head: false });
  const bars = k.bars({ at: [-5, 0, 0], items: [{ label: "a", value: 1, unit: "x" }] });
  const label = k.label({ at: [0, 3, 0], text: "kit methods", size: 36, locked: true });
  k.fitCamera([table, rows, cells, arrow, bars], { padding: 0.08, dynamic: false });
  return (t: number) => {
      const n = Math.round(t / 100);
      spriteMat.opacity = 1;
      spriteMat.color.set(n >= 1 ? 0x00ff00 : 0xff8800);
      spriteMat.rotation = n >= 2 ? 1 : 0;
      glow.emissive.set(n >= 3 ? 0xff0000 : 0x000000);
      glow.emissiveIntensity = n >= 4 ? 0.4 : 1;
      dots.offset.x = n >= 5 ? 0.5 : 0;
      pointMat.size = n >= 6 ? 40 : 10;
      if (morph.morphTargetInfluences) morph.morphTargetInfluences[0] = n >= 7 ? 1 : 0;
      spot.angle = n >= 8 ? 0.5 : 0.2;
      spot.target.position.x = n >= 9 ? 3 : 0;
      spot.target.updateMatrixWorld();
      sky.groundColor.set(0x222222);
      sky.color.set(n >= 10 ? 0x00aaff : 0x222222);
      dashMat.gapSize = n >= 11 ? 0.8 : 0.2;
      if (n >= 12) table.setOpacity(0.35);
      if (n >= 13) table.setColor("accent");
      if (n >= 14) table.setVisible(false);
      if (n >= 15) rows.setPosition([4.5, 0.3, 4.5]);
      if (n >= 16) cells.setCellColor(0, 0, "accent");
      if (n >= 17) ground.setOpacity(0.12);
      if (n >= 18) ground.setColor("accent");
      if (n >= 19) label.setOpacity(0.35);
      if (n >= 20) arrow.setPosition([0.3, 0, 0.2]);
      if (n >= 21) bars.setOpacity(0.3);
      shader.uniforms.level.value = n >= 22 ? 1 : 0;
      shader.uniforms.tints.value[1].z = n >= 23 ? 1 : 0;
  };
});
`;
  const steps = 24;
  const frames_ms = Array.from({ length: steps }, (_, n) => n * 100);
  const hashesOf = async (id) => {
    writeJob(spool, id, { duration_ms: 2400, frames_ms, scene });
    const result = await renderJob(config, id);
    assert.equal(result.state, "done", JSON.stringify(result.error));
    return Object.values(result.hashes.output.frames);
  };
  process.env.STUDIO_NO_SKIP = "1";
  let truth;
  try {
    truth = await hashesOf("skip-off");
  } finally {
    delete process.env.STUDIO_NO_SKIP;
  }
  assert.equal(
    new Set(truth).size,
    steps,
    `every step must be visible: ${truth.map((h) => h.slice(0, 6))}`,
  );
  const skipped = await hashesOf("skip-on");
  const frozen = skipped.flatMap((hash, n) => (hash === truth[n] ? [] : [n]));
  assert.deepEqual(frozen, [], "steps whose picture froze");
});
