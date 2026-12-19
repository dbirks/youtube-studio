// object_cut_at_edge: the camera keeps every visible object in the picture; an object the
// scene declared as leaving (k.exit) is neither held in frame nor reported.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { renderJob } from "../build/renderer.js";
import { makeSpool, testConfig, writeJob } from "./helpers.mjs";

const spool = makeSpool("cut-at-edge");
const config = testConfig(spool);

test("a shot framing its neighbour keeps the other box in the picture instead of cropping it", async () => {
  // Shot 1 frames the box; shot 2 frames only its neighbour. The box stays visible, so the
  // camera holds it inside the safe area: no object is cut at the edge (the old behaviour
  // framed only the neighbour and cropped the box half out at the left).
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1], color: "lavender" });
  const neighbour = k.box({ at: [1.3, 0, 0], size: [1, 1, 1], color: "muted" });
  k.during(950, null, neighbour);
  k.shots([
    { at: 0, show: [box] },
    { at: 1000, show: [neighbour], move: 400 },
  ]);
  return () => {};
});
`;
  writeJob(spool, "cut-neighbour", {
    duration_ms: 2400,
    frames_ms: [300, 1500, 2000],
    scene,
  });
  const result = await renderJob(config, "cut-neighbour");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  assert.deepEqual(result.layout_problems, [], JSON.stringify(result.layout_problems));
});

test("a scene with everything inside the picture has no cut objects", async () => {
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1], color: "lavender" });
  const other = k.box({ at: [2.2, 0, 0], size: [1, 1, 1], color: "muted" });
  k.shots([{ at: 0, show: [box, other] }]);
  return () => {};
});
`;
  writeJob(spool, "cut-inside", { duration_ms: 2000, frames_ms: [500], scene });
  const result = await renderJob(config, "cut-inside");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  assert.deepEqual(result.layout_problems, [], JSON.stringify(result.layout_problems));
});

test("an object far away that the scene did not declare leaving is held in frame, not cropped", async () => {
  // Without k.exit the camera may not zoom past a visible object: the far slab joins the
  // frame instead of standing outside it.
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1], color: "lavender" });
  const far = k.box({ at: [30, 0, 0], size: [2, 2, 2], color: "muted" });
  k.shots([{ at: 0, show: [box] }]);
  return () => {};
});
`;
  writeJob(spool, "cut-far-held", { duration_ms: 2000, frames_ms: [500, 1500], scene });
  const result = await renderJob(config, "cut-far-held");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  assert.deepEqual(result.layout_problems, [], JSON.stringify(result.layout_problems));
});

test("an object declared leaving the frame is neither held in frame nor reported", async () => {
  // k.exit: the camera frames the box alone (the far slab is not held, so the picture is not
  // tiny) and the cut-at-edge check does not report the slab.
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1], color: "lavender" });
  const far = k.box({ at: [30, 0, 0], size: [2, 2, 2], color: "muted" });
  k.exit(far);
  k.shots([{ at: 0, show: [box] }]);
  return () => {};
});
`;
  writeJob(spool, "cut-far-exit", { duration_ms: 2000, frames_ms: [500, 1500], scene });
  const result = await renderJob(config, "cut-far-exit");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  assert.deepEqual(result.layout_problems, [], JSON.stringify(result.layout_problems));
  // The camera framed the box, not the slab at x=30: the picture is full, not a far-away dot.
  const report = JSON.parse(
    fs.readFileSync(path.join(spool, "out", "cut-far-exit", "report.json"), "utf8"),
  );
  const first = report.problem_frames[0];
  assert.ok(first.safe_area_share > 0.05, `safe_area_share ${first.safe_area_share}`);
});

test("k.exit rejects things that are already kept inside the picture", async () => {
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const card = k.card({ at: [0, 0, 0], text: "x" });
  k.exit(card);
  k.shots([{ at: 0, show: [card] }]);
  return () => {};
});
`;
  writeJob(spool, "exit-card", { duration_ms: 1500, frames_ms: [500], scene });
  const result = await renderJob(config, "exit-card");
  assert.equal(result.state, "failed");
  assert.match(String(result.error?.message), /k\.exit expects geometry handles/);
});
