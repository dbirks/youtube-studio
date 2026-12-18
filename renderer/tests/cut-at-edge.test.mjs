// object_cut_at_edge: an object the picture cuts off is reported once per shot, with side and share.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { renderJob } from "../build/renderer.js";
import { makeSpool, testConfig, writeJob } from "./helpers.mjs";

const spool = makeSpool("cut-at-edge");
const config = testConfig(spool);

test("a box half outside at the left in its second shot is reported once, with side and frame", async () => {
  // Shot 1 frames the box; shot 2 frames only its neighbour, so the box stands half out of
  // the picture at the left. The neighbour only exists for the second shot (k.during), so
  // the first shot's frames carry no other cut object.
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
  writeJob(spool, "cut-left", {
    duration_ms: 2400,
    frames_ms: [300, 1500, 2000],
    scene,
  });
  const result = await renderJob(config, "cut-left");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  // Exactly that problem: nothing else in the scene, and one report for the whole shot.
  assert.equal(result.layout_problems.length, 1, JSON.stringify(result.layout_problems));
  const cut = result.layout_problems[0];
  assert.equal(cut.code, "object_cut_at_edge");
  assert.equal(cut.item, "box-1");
  assert.equal(cut.frame, 45); // t = 1500 ms: the first sampled frame of the second shot
  assert.match(cut.message, /^box-1 \(box\) is cut at the left edge: \d+ % outside$/);
  const pct = Number(cut.message.match(/: (\d+) % outside$/)[1]);
  assert.ok(pct >= 15 && pct <= 85, cut.message);
  // Both sampled frames of the second shot measure the cut, but it is reported once.
  const report = JSON.parse(
    fs.readFileSync(path.join(spool, "out", "cut-left", "report.json"), "utf8"),
  );
  const framesWithCut = report.problem_frames
    .filter((f) => f.problems.some((p) => p.code === "object_cut_at_edge"))
    .map((f) => f.frame);
  assert.deepEqual(framesWithCut, [45, 60]);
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

test("an object fully outside the picture is not a cut object", async () => {
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1], color: "lavender" });
  const far = k.box({ at: [30, 0, 0], size: [2, 2, 2], color: "muted" });
  k.shots([{ at: 0, show: [box] }]);
  return () => {};
});
`;
  writeJob(spool, "cut-fully-outside", { duration_ms: 2000, frames_ms: [500, 1500], scene });
  const result = await renderJob(config, "cut-fully-outside");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  assert.deepEqual(result.layout_problems, [], JSON.stringify(result.layout_problems));
});
