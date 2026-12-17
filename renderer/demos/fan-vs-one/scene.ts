// Demo: one source column fanning into every layer vs one arrow into one layer.
import { defineScene } from "@studio/kit";

const LAYERS = 4;
const SOURCE = { x: -2.9, z: 0, width: 1.25, height: 3.8, depth: 1.2 };
const STACK = { x: 0.6, z: 0, width: 2.6, depth: 1.5, thickness: 0.45, gap: 0.22 };
const GROUP_B_Z = 9.0;
const BASE_DIM_A = "#493f5e";
const BASE_DIM_B = "#403751";

export default defineScene((k) => {
  k.text({
    at: [90, 120],
    text: "demo - fan-out vs one link",
    size: 36,
    font: "sans",
    weight: 600,
    color: "text",
  });
  k.dottedGround({ center: [0, 4.6], radius: 15, near: 4, far: 22, size: 6, opacity: 0.55 });

  const sourceA = k.box({
    at: [SOURCE.x, 0, SOURCE.z],
    size: [SOURCE.width, SOURCE.height, SOURCE.depth],
    color: "accent",
  });
  const stackA = k.rows({
    at: [STACK.x, 0, STACK.z],
    count: LAYERS,
    width: STACK.width,
    depth: STACK.depth,
    thickness: STACK.thickness,
    gap: STACK.gap,
    color: "lavender",
  });
  const sourceB = k.box({
    at: [SOURCE.x, 0, GROUP_B_Z],
    size: [SOURCE.width, SOURCE.height, SOURCE.depth],
    color: "accent",
  });
  const stackB = k.rows({
    at: [STACK.x, 0, GROUP_B_Z],
    count: LAYERS,
    width: STACK.width,
    depth: STACK.depth,
    thickness: STACK.thickness,
    gap: STACK.gap,
    colors: Array.from({ length: LAYERS }, (_, i) =>
      i === 2 ? "lavender" : i % 2 === 0 ? BASE_DIM_B : BASE_DIM_A,
    ),
  });

  const fromPoint = [SOURCE.x + SOURCE.width + 0.05, 1.8, SOURCE.z + SOURCE.depth / 2] as [
    number,
    number,
    number,
  ];
  const fanArrows = stackA.slabs.map((slab) => {
    return k.arrow(fromPoint, slab.edge("left"), {
      color: "lavender",
      radius: 0.042,
      headRadius: 0.125,
      headLength: 0.29,
    });
  });
  const targetB = stackB.slab(2);
  const bFrom = [SOURCE.x + SOURCE.width + 0.05, 1.8, GROUP_B_Z + SOURCE.depth / 2] as [
    number,
    number,
    number,
  ];
  const bTo = targetB.edge("left");
  const singleArrow = k.arrow(bFrom, bTo, {
    color: "accent",
    radius: 0.042,
    headRadius: 0.125,
    headLength: 0.29,
  });
  const midB = (): [number, number, number] => [
    bFrom[0] + (bTo[0] - bFrom[0]) * 0.53,
    bFrom[1] + (bTo[1] - bFrom[1]) * 0.53,
    bFrom[2] + (bTo[2] - bFrom[2]) * 0.53,
  ];

  k.label({ at: () => sourceA.top(), text: "one column", size: 36, color: "text" });
  k.label({ at: () => stackA.top(), text: "every layer", size: 36, color: "text" });
  k.label({ at: () => sourceB.top(), text: "one column", size: 36, color: "text" });
  k.label({
    at: () => targetB.edge("right"),
    text: "one layer",
    size: 36,
    color: "text",
    prefer: "right",
  });
  const arrowLabel = k.label({
    at: midB,
    text: "arrow",
    size: 34,
    color: "text",
    prefer: "above",
    alpha: 0,
  });

  k.fitCamera([sourceA, stackA, sourceB, stackB], {
    azimuth: 10,
    elevation: 35.264,
    padding: 0.12,
    dynamic: false,
  });

  return () => {
    const fan = k.marker("fan");
    const fanDone = k.marker("fan_done");
    fanArrows.forEach((arrow, i) => {
      const start = fan + i * 160;
      const end = Math.min(fanDone, start + 1100);
      arrow.setProgress(k.ease(k.between(start, end)));
    });
    const one = k.marker("one");
    const oneProgress = k.between(one, one + 150);
    singleArrow.setProgress(k.ease(k.between(one, one + 1400)));
    arrowLabel.setAlpha(k.clamp01(oneProgress));
  };
});
