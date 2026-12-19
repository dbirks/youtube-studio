// Newly added raw three.js slabs never render as a flat white blob: palette tokens resolve in
// raw materials, plain-colour meshes get the kit's shading and edges, and an unparseable colour
// fails loudly instead of silently becoming white.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { renderJob } from "../build/renderer.js";
import { makeSpool, testConfig, writeJob } from "./helpers.mjs";

const spool = makeSpool("blown-slab");
const config = testConfig(spool);

/** Decode a PNG to raw rgb24 bytes through ffmpeg (the repo has no image library). */
function decodePngRgb(file) {
  const proc = spawnSync(
    "ffmpeg",
    ["-nostdin", "-v", "error", "-i", file, "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
    { maxBuffer: 32 * 1024 * 1024 },
  );
  assert.equal(proc.status, 0, `ffmpeg decode failed: ${String(proc.stderr).slice(0, 200)}`);
  return proc.stdout;
}

function pixelStats(file) {
  const width = fs.readFileSync(file).readUInt32BE(16);
  const height = fs.readFileSync(file).readUInt32BE(20);
  const rgb = decodePngRgb(file);
  assert.equal(rgb.length, width * height * 3);
  let nearWhite = 0;
  let orange = 0;
  const colors = new Set();
  for (let i = 0; i < rgb.length; i += 3) {
    const r = rgb[i];
    const g = rgb[i + 1];
    const b = rgb[i + 2];
    if (Math.min(r, g, b) >= 240) nearWhite += 1;
    if (r >= 180 && g >= 100 && g <= 215 && b <= 150 && r - b >= 60) orange += 1;
    colors.add((r << 16) | (g << 8) | b);
  }
  return { width, height, nearWhite, orange, distinctColors: colors.size, pixels: width * height };
}

test("a raw three.js slab with palette tokens renders shaded, never pure white", async () => {
  // The incident shape: the growing lookup table added raw meshes with MeshBasicMaterial and a
  // palette token colour. three.js does not know the tokens; before the fix they rendered as
  // flat pure-white hexagons with no shading or edges.
  const scene = `import * as THREE from "three";
import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const slab = new THREE.Mesh(
    new THREE.BoxGeometry(2.4, 0.3, 2.4),
    new THREE.MeshBasicMaterial({ color: "muted" })
  );
  slab.position.set(0, 0, 0);
  k.scene.add(slab);
  const knob = new THREE.Mesh(
    new THREE.BoxGeometry(0.5, 1.5, 0.5),
    new THREE.MeshBasicMaterial({ color: "accent" })
  );
  knob.position.set(4, 0.75, 0);
  k.scene.add(knob);
  k.fitCamera([slab, knob], { padding: 0.2, dynamic: false });
  return () => {};
});
`;
  writeJob(spool, "raw-token-slab", {
    duration_ms: 2000,
    frames_ms: [1000],
    scene,
  });
  const result = await renderJob(config, "raw-token-slab");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  const frame = path.join(spool, "out", "raw-token-slab", "frames", "frame-0030.png");
  assert.ok(fs.existsSync(frame));
  const stats = pixelStats(frame);
  // No blown-out region: nothing near-pure-white anywhere in the frame.
  assert.equal(stats.nearWhite, 0, `${stats.nearWhite} near-white pixels of ${stats.pixels}`);
  // The "accent" token resolved to the palette orange, not white.
  assert.ok(stats.orange > 50, `expected orange accent pixels, got ${stats.orange}`);
  // Shading is present: background + three bands per box + ink outline/edges.
  assert.ok(stats.distinctColors >= 6, `expected shaded faces, got ${stats.distinctColors} colors`);
});

test("an unparseable colour string fails the render instead of becoming white", async () => {
  const scene = `import * as THREE from "three";
import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const bad = new THREE.Mesh(
    new THREE.BoxGeometry(1, 1, 1),
    new THREE.MeshBasicMaterial({ color: "highlight" })
  );
  k.scene.add(bad);
  k.fitCamera([bad], { padding: 0.3, dynamic: false });
  return () => {};
});
`;
  writeJob(spool, "bad-color", {
    duration_ms: 2000,
    frames_ms: [1000],
    scene,
  });
  const result = await renderJob(config, "bad-color");
  assert.equal(result.state, "failed");
  assert.equal(result.error?.code, "scene_boot_error");
  assert.match(result.error?.message ?? "", /highlight/);
  assert.match(result.error?.message ?? "", /palette token/);
});

test("a raw mesh with a hex colour and a texture keeps its own look", async () => {
  // The toolkit only rewrites plain-colour unlit meshes; textures, lit materials and shaders
  // stay the author's explicit choice (the frame-skipping contract test relies on this).
  const scene = `import * as THREE from "three";
import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const dots = new THREE.DataTexture(new Uint8Array([255, 255, 255, 255, 0, 0, 0, 255]), 2, 1);
  dots.needsUpdate = true;
  const mapped = new THREE.Mesh(
    new THREE.BoxGeometry(1, 1, 1),
    new THREE.MeshBasicMaterial({ map: dots })
  );
  mapped.position.set(0, 0, 0);
  k.scene.add(mapped);
  const lit = new THREE.Mesh(
    new THREE.BoxGeometry(1, 1, 1),
    new THREE.MeshStandardMaterial({ color: 0x222222 })
  );
  lit.position.set(3, 0, 0);
  k.scene.add(lit);
  k.fitCamera([mapped, lit], { padding: 0.2, dynamic: false });
  return () => {};
});
`;
  writeJob(spool, "raw-kept", {
    duration_ms: 2000,
    frames_ms: [1000],
    scene,
  });
  const result = await renderJob(config, "raw-kept");
  assert.equal(result.state, "done", JSON.stringify(result.error));
});
