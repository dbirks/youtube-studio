// Framing guarantees: the closing beat keeps the scene's object in view, and a camera that
// fits once still reports what the containment does not cover.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { renderJob } from "../build/renderer.js";
import { makeSpool, testConfig, writeJob } from "./helpers.mjs";

const spool = makeSpool("framing");
const config = testConfig(spool);

test("the closing beat keeps the platform in view instead of emptying the stage", async () => {
  // The last shot frames only the question card. The platform stays visible, so the camera
  // keeps it inside the safe area: the closing picture is the stage with the question over
  // it, not one card in an empty frame.
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const platform = k.slab({ at: [0, 0, 0], size: [6, 0.3, 3], color: "lavender" });
  const question = k.card({ at: [0, 4, 0], text: "why?", size: 46, bg: "accent", visible: false });
  k.during(1600, null, question);
  k.shots([
    { at: 0, show: [platform] },
    { at: 1800, show: [question], move: 700 },
  ]);
  return () => {};
});
`;
  writeJob(spool, "closing-beat", {
    duration_ms: 3000,
    frames_ms: [500, 2500],
    scene,
  });
  const result = await renderJob(config, "closing-beat");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  assert.deepEqual(result.layout_problems, [], JSON.stringify(result.layout_problems));
  // The platform is in the closing picture: the safe area is filled well beyond the card alone.
  const report = JSON.parse(
    fs.readFileSync(path.join(spool, "out", "closing-beat", "report.json"), "utf8"),
  );
  const closing = report.problem_frames[report.problem_frames.length - 1];
  assert.ok(closing.safe_area_share > 0.05, `safe_area_share ${closing.safe_area_share}`);
});

test("a camera that fits once still reports an object that appears half out of the picture", async () => {
  // fitCamera with dynamic:false fits once and never again: a box that starts hidden and
  // arrives later stands half outside the fixed picture. The containment fitted at build time
  // cannot see an object the scene hides there, and the camera does not refit, so the
  // cut-at-edge check keeps reporting it (once per object) for the correction step.
  const scene = `import { defineScene } from "@studio/kit";
export default defineScene((k) => {
  const box = k.box({ at: [0, 0, 0], size: [1, 1, 1], color: "lavender" });
  const neighbour = k.box({ at: [2.2, 0, 0], size: [1, 1, 1], color: "muted", visible: false });
  k.during(1000, null, neighbour);
  k.fitCamera([box], { padding: 0.32, dynamic: false });
  return () => {};
});
`;
  writeJob(spool, "fit-once-cut", {
    duration_ms: 2400,
    frames_ms: [300, 1500, 2000],
    scene,
  });
  const result = await renderJob(config, "fit-once-cut");
  assert.equal(result.state, "done", JSON.stringify(result.error));
  const cuts = result.layout_problems.filter((p) => p.code === "object_cut_at_edge");
  assert.equal(cuts.length, 1, JSON.stringify(result.layout_problems));
  assert.equal(cuts[0].item, "box-2");
  assert.equal(cuts[0].frame, 45); // t = 1500 ms: the first sampled frame after the arrival
  assert.match(cuts[0].message, /^box-2 \(box\) is cut at the right edge: \d+ % outside$/);
  const pct = Number(cuts[0].message.match(/: (\d+) % outside$/)[1]);
  assert.ok(pct >= 15 && pct <= 85, cuts[0].message);
});
