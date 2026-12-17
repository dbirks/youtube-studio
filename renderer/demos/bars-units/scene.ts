// Demo: bar comparison of measured capture cost with real units (ms/frame).
import { defineScene } from "@studio/kit";

const ITEMS = [
  { label: "baseline", value: 67.3, unit: "ms/frame", color: "muted" as const },
  { label: "bwrap", value: 71.0, unit: "ms/frame", color: "lavender" as const },
  { label: "container", value: 78.3, unit: "ms/frame", color: "accent" as const },
];

export default defineScene((k) => {
  k.dottedGround({ center: [0, 0], radius: 14, near: 4, far: 20, size: 6, opacity: 0.55 });
  const bars = k.bars({
    at: [-2.4, 0, -0.5],
    items: ITEMS,
    maxHeight: 4.6,
    spacing: 2.2,
    barWidth: 1,
    barDepth: 1,
    title: "demo - capture cost per frame",
    note: "source: docs/research/\n2026-12-16-spike-sandbox.md\n4 frames, 1080x1920, SwiftShader\ncapture ms/frame; lower is better",
    labelSize: 36,
    valueFormat: (item: { value: number; unit: string }) => `${item.value.toFixed(1)} ${item.unit}`,
  });
  const targets = bars.bars.map((bar) => bar.mesh.scale.y);

  k.fitCamera([bars], { padding: 0.29, dynamic: false });

  return () => {
    const marks = ["baseline", "bwrap", "container"];
    bars.bars.forEach((bar, i) => {
      const start = k.marker(marks[i]);
      const p = k.easeOut(k.between(start, start + 1300));
      bar.setHeight(Math.max(0.001, targets[i] * p));
      bars.valueLabels[i].setVisible(p >= 0.55);
    });
  };
});
