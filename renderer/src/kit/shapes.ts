// Higher-level shape helpers built on boxes: stacks of rows, small tables and real-data bars.
import * as THREE from "three";
import { clamp01 } from "../shared/math.js";
import type { ColorInput, Vec3 } from "../shared/types.js";
import { type BoxHandleImpl, buildBox } from "./box.js";
import type { KitContext } from "./context.js";
import type {
  BarsHandle,
  BarsOptions,
  RowsHandle,
  RowsOptions,
  TableHandle,
  TableOptions,
} from "./types.js";

function firstColor(value: ColorInput | undefined, fallback: ColorInput): ColorInput {
  return value ?? fallback;
}

export interface RowsHandleImpl extends RowsHandle {
  readonly object: THREE.Group;
}

export function buildRows(ctx: KitContext, options: RowsOptions): RowsHandleImpl {
  const count = Math.floor(options.count);
  if (count < 1) throw new Error("k.rows: count must be at least 1");
  const width = options.width ?? 1;
  const depth = options.depth ?? 1;
  const thickness = options.thickness ?? 0.32;
  const gap = options.gap ?? 0.12;
  const at: Vec3 = [...options.at];
  const group = new THREE.Group();
  ctx.addObject(group);
  const slabs: BoxHandleImpl[] = [];
  for (let i = 0; i < count; i++) {
    const color = options.colors?.[i] ?? options.color ?? "lavender";
    slabs.push(
      buildBox(
        ctx,
        {
          at: [at[0], at[1] + i * (thickness + gap), at[2]],
          size: [width, thickness, depth],
          color,
          ink: options.ink,
          opacity: options.opacity,
        },
        group,
      ),
    );
  }
  const handle: RowsHandleImpl = {
    object: group,
    slabs,
    slab(index: number) {
      const slab = slabs[Math.max(0, Math.min(slabs.length - 1, Math.floor(index)))];
      return slab;
    },
    top(): Vec3 {
      return slabs[slabs.length - 1].top();
    },
  };
  return handle;
}

export function buildTable(ctx: KitContext, options: TableOptions): TableHandle {
  const rows = Math.floor(options.rows);
  const cols = Math.floor(options.cols);
  if (rows < 1 || cols < 1) throw new Error("k.table: rows and cols must be at least 1");
  if (rows * cols > 1600)
    throw new Error("k.table: too many cells; use k.cells() for large tables");
  const cellWidth = options.cellWidth ?? 1;
  const cellDepth = options.cellDepth ?? 1;
  const height = options.height ?? 0.22;
  const gap = options.gap ?? 0.06;
  const at: Vec3 = [...options.at];
  const group = new THREE.Group();
  ctx.addObject(group);
  const baseColor = options.color ?? "lavender";
  const highlight = new Set(options.highlightRows ?? []);
  const highlightColor = options.highlightColor ?? "accent";
  const boxes: BoxHandleImpl[][] = [];
  for (let r = 0; r < rows; r++) {
    const row: BoxHandleImpl[] = [];
    for (let c = 0; c < cols; c++) {
      const explicit = options.cellColor?.(r, c);
      const color = firstColor(
        explicit,
        highlight.has(r) ? highlightColor : (options.rowColor ?? baseColor),
      );
      row.push(
        buildBox(
          ctx,
          {
            at: [at[0] + c * cellWidth + gap / 2, at[1], at[2] + r * cellDepth + gap / 2],
            size: [cellWidth - gap, height, cellDepth - gap],
            color,
            ink: true,
            edges: false,
            opacity: options.opacity,
          },
          group,
        ),
      );
    }
    boxes.push(row);
  }
  return {
    object: group,
    boxes,
    cell(row: number, col: number) {
      return boxes[Math.max(0, Math.min(rows - 1, Math.floor(row)))][
        Math.max(0, Math.min(cols - 1, Math.floor(col)))
      ];
    },
    row(row: number) {
      return boxes[Math.max(0, Math.min(rows - 1, Math.floor(row)))];
    },
  };
}

export interface BarsHandleImpl extends BarsHandle {
  readonly object: THREE.Group;
}

export function buildBars(ctx: KitContext, options: BarsOptions): BarsHandleImpl {
  const items = options.items;
  if (!items || items.length === 0) throw new Error("k.bars: items must not be empty");
  const spacing = options.spacing ?? 2;
  const barWidth = options.barWidth ?? 1;
  const barDepth = options.barDepth ?? 1;
  const maxHeight = options.maxHeight ?? 4;
  const maxValue = Math.max(...items.map((it) => Math.max(0, it.value)), 1e-9);
  const at: Vec3 = [...options.at];
  const group = new THREE.Group();
  ctx.addObject(group);
  const baseline = options.baseline ?? true;
  if (baseline) {
    buildBox(
      ctx,
      {
        at: [at[0] - 0.1, at[1] - 0.08, at[2] - 0.1],
        size: [(items.length - 1) * spacing + barWidth + 0.2, 0.08, barDepth + 0.2],
        color: "muted",
        ink: true,
        edges: false,
      },
      group,
    );
  }
  const bars: BoxHandleImpl[] = [];
  const valueLabels: import("./types.js").LabelHandle[] = [];
  const labelSize = options.labelSize ?? 36;
  for (let i = 0; i < items.length; i++) {
    const item = items[i];
    const h = Math.max(0.001, (Math.max(0, item.value) / maxValue) * maxHeight);
    const color = item.color ?? "lavender";
    const bar = buildBox(
      ctx,
      {
        at: [at[0] + i * spacing, at[1], at[2]],
        size: [barWidth, h, barDepth],
        color,
        ink: true,
      },
      group,
    );
    bars.push(bar);
    const valueText = options.valueFormat
      ? options.valueFormat(item)
      : `${item.value} ${item.unit}`;
    valueLabels.push(
      ctx.overlay.addLabel({
        at: () => bar.top(),
        text: valueText,
        size: labelSize,
        color: "text",
        prefer: "above",
        leader: false,
      }),
    );
    // Anchor directly under the bar centre so the 2D label sits centered below its bar.
    ctx.overlay.addLabel({
      at: [at[0] + i * spacing + barWidth / 2, at[1] - 0.2, at[2] + barDepth / 2],
      text: item.label,
      size: labelSize,
      color: "text",
      prefer: "below",
      leader: false,
    });
  }
  if (options.title) {
    ctx.overlay.addText({
      at: [90, 120],
      text: options.title,
      size: 36,
      font: "sans",
      weight: 600,
      color: "text",
    });
  }
  if (options.note) {
    ctx.overlay.addText({
      at: [90, options.title ? 168 : 120],
      text: options.note,
      size: 34,
      font: "mono",
      weight: 500,
      color: "muted",
    });
  }
  const maxValuesByIndex = bars.map((b) => b.mesh.scale.y);
  const handle: BarsHandleImpl = {
    object: group,
    bars,
    valueLabels,
    setReveal(progress: number) {
      const p = clamp01(progress);
      maxValuesByIndex.forEach((h, idx) => {
        bars[idx].setHeight(h * p);
      });
      return handle;
    },
  };
  return handle;
}
