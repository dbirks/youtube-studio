// Higher-level shape helpers built on boxes: stacks of rows, small tables and real-data bars.
import * as THREE from "three";
import { clamp01 } from "../shared/math.js";
import { type ColorInput, SAFE_AREA, type Vec3 } from "../shared/types.js";
import { type BoxHandleImpl, buildBox, isTreeVisible } from "./box.js";
import type { KitContext } from "./context.js";
import { boxAnchors, GONE, resolvePosition, setTreeOpacity } from "./drawable.js";
import { fontString } from "./overlay-panels.js";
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

/**
 * World bounds of a composite handle's whole group (rows, table): correct for slabs or cells
 * moved one by one, so the group is one object for the cut-at-edge layout check even when its
 * parts no longer sit where the handle was built.
 */
function groupBounds(group: THREE.Group): THREE.Box3 {
  group.updateMatrixWorld(true);
  return new THREE.Box3().setFromObject(group);
}

/** A group counts as visible while it is in the tree and not faded out. */
function groupIsVisible(group: THREE.Group, firstMaterial: THREE.Material): boolean {
  return isTreeVisible(group) && firstMaterial.opacity > GONE;
}

export interface RowsHandleImpl extends RowsHandle {
  readonly object: THREE.Group;
}

export function buildRows(ctx: KitContext, options: RowsOptions): RowsHandleImpl {
  const count = Math.floor(options.count);
  if (!Number.isFinite(count) || count < 1)
    throw new Error(
      "k.rows: count must be a number >= 1; write: k.rows({ at: [0, 0, 0], count: 4 })",
    );
  const width = options.width ?? 1;
  const depth = options.depth ?? 1;
  const thickness = options.thickness ?? 0.32;
  const gap = options.gap ?? 0.12;
  const at: Vec3 = [...options.at];
  const group = new THREE.Group();
  ctx.addObject(group);
  const stackId = ctx.nextId("stack");
  const slabs: BoxHandleImpl[] = [];
  const alpha = options.alpha ?? options.opacity ?? 1;
  for (let i = 0; i < count; i++) {
    const perIndex = typeof options.colors === "function" ? options.colors(i) : options.colors?.[i];
    const color = perIndex ?? options.color ?? "lavender";
    slabs.push(
      buildBox(
        ctx,
        {
          at: [at[0], at[1] + i * (thickness + gap), at[2]],
          size: [width, thickness, depth],
          color,
          ink: options.ink,
          alpha,
        },
        group,
        { stackId, stackIndex: i },
      ),
    );
  }
  if (options.visible === false) group.visible = false;
  // The whole stack is one object for the cut-at-edge layout check; its slabs stay the
  // individual geometry they already are.
  ctx.registerGeometry(ctx.nextId("rows"), "rows", group, () => groupBounds(group), {
    layoutOnly: true,
    isVisible: () => groupIsVisible(group, slabs[0].frontMaterial),
  });
  const anchors = boxAnchors(group);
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
    setVisible(next: boolean) {
      group.visible = next;
      return handle;
    },
    setOpacity(opacity: number) {
      setTreeOpacity(group, opacity);
      return handle;
    },
    setAlpha(next: number) {
      return handle.setOpacity(next);
    },
    isVisible() {
      return group.visible;
    },
    setColor(color: ColorInput) {
      for (const slab of slabs) slab.setColor(color);
      return handle;
    },
    setPosition(a: number | Vec3, b?: number, c?: number) {
      const [x, y, z] = resolvePosition(a, b, c);
      group.position.set(x - at[0], y - at[1], z - at[2]);
      return handle;
    },
    center() {
      return anchors.center();
    },
    edge(side) {
      return anchors.edge(side);
    },
  };
  return handle;
}

export function buildTable(ctx: KitContext, options: TableOptions): TableHandle {
  const rows = Math.floor(options.rows);
  const cols = Math.floor(options.cols);
  if (!Number.isFinite(rows) || !Number.isFinite(cols) || rows < 1 || cols < 1)
    throw new Error(
      "k.table: rows and cols must be numbers >= 1; write: k.table({ at: [0, 0, 0], rows: 3, cols: 8 })",
    );
  if (rows * cols > 1600)
    throw new Error(
      `k.table: ${rows * cols} cells exceeds the 1600-cell table limit; for larger grids write: ` +
        `k.cells({ at: [0, 0, 0], rows: ${rows}, cols: ${cols} })`,
    );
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
  const cellColorOption = options.cellColor;
  const rowColorAt = (row: number): ColorInput | undefined => {
    if (typeof options.rowColors === "function") return options.rowColors(row);
    if (Array.isArray(options.rowColors)) return options.rowColors[row];
    return options.rowColors ?? options.rowColor;
  };
  const boxes: BoxHandleImpl[][] = [];
  const alpha = options.alpha ?? options.opacity ?? 1;
  for (let r = 0; r < rows; r++) {
    const row: BoxHandleImpl[] = [];
    for (let c = 0; c < cols; c++) {
      const explicit =
        typeof cellColorOption === "function" ? cellColorOption(r, c) : cellColorOption;
      const color = firstColor(
        explicit,
        highlight.has(r) ? highlightColor : (rowColorAt(r) ?? baseColor),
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
            alpha,
          },
          group,
        ),
      );
    }
    boxes.push(row);
  }
  if (options.visible === false) group.visible = false;
  // The whole table is one object for the cut-at-edge layout check; its cells stay the
  // individual geometry they already are.
  ctx.registerGeometry(ctx.nextId("table"), "table", group, () => groupBounds(group), {
    layoutOnly: true,
    isVisible: () => groupIsVisible(group, boxes[0][0].frontMaterial),
  });
  const anchors = boxAnchors(group);
  const handle: TableHandle = {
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
    setVisible(next: boolean) {
      group.visible = next;
      return handle;
    },
    setOpacity(opacity: number) {
      setTreeOpacity(group, opacity);
      return handle;
    },
    setAlpha(next: number) {
      return handle.setOpacity(next);
    },
    isVisible() {
      return group.visible;
    },
    setColor(color: ColorInput) {
      for (const row of boxes) for (const box of row) box.setColor(color);
      return handle;
    },
    setPosition(a: number | Vec3, b?: number, c?: number) {
      const [x, y, z] = resolvePosition(a, b, c);
      group.position.set(x - at[0], y - at[1], z - at[2]);
      return handle;
    },
    center() {
      return anchors.center();
    },
    top() {
      return anchors.top();
    },
    edge(side) {
      return anchors.edge(side);
    },
  };
  return handle;
}

export interface BarsHandleImpl extends BarsHandle {
  readonly object: THREE.Group;
}

let measureCanvas: HTMLCanvasElement | null = null;

function measureLabelWidth(text: string, size: number): number {
  if (typeof document !== "undefined") {
    if (!measureCanvas) {
      measureCanvas = document.createElement("canvas");
      measureCanvas.width = 8;
      measureCanvas.height = 8;
    }
    const c2d = measureCanvas.getContext("2d");
    if (c2d) {
      c2d.font = fontString("mono", 500, size);
      return c2d.measureText(text).width;
    }
  }
  return text.length * size * 0.61;
}

export function buildBars(ctx: KitContext, options: BarsOptions): BarsHandleImpl {
  const items = options.items;
  if (!items || items.length === 0)
    throw new Error(
      'k.bars: items must not be empty; write: k.bars({ at: [0, 0, 0], items: [{ label: "a", value: 1, unit: "ms" }] })',
    );
  const spacing = options.spacing ?? 2;
  const barWidth = options.barWidth ?? 1;
  const barDepth = options.barDepth ?? 1;
  const maxHeight = options.maxHeight ?? 4;
  const maxValue = Math.max(...items.map((it) => Math.max(0, it.value)), 1e-9);
  const at: Vec3 = [...options.at];
  const group = new THREE.Group();
  group.position.set(at[0], at[1], at[2]);
  ctx.addObject(group);
  const baseline = options.baseline ?? true;
  const baselineHandle: BoxHandleImpl | null = baseline
    ? buildBox(
        ctx,
        {
          at: [-0.1, -0.08, -0.1],
          size: [(items.length - 1) * spacing + barWidth + 0.2, 0.08, barDepth + 0.2],
          color: "muted",
          ink: true,
          edges: false,
        },
        group,
      )
    : null;
  const bars: BoxHandleImpl[] = [];
  const valueLabels: import("./types.js").LabelHandle[] = [];
  const labelSize = options.labelSize ?? 36;
  const valueTexts: string[] = [];
  const topAnchor = (bar: BoxHandleImpl): (() => Vec3) => {
    return () => {
      bar.mesh.updateMatrixWorld(true);
      const p = new THREE.Vector3(0.5, 1, 0).applyMatrix4(bar.mesh.matrixWorld);
      return [p.x, p.y, p.z];
    };
  };
  for (let i = 0; i < items.length; i++) {
    const item = items[i];
    const h = Math.max(0.001, (Math.max(0, item.value) / maxValue) * maxHeight);
    const color = item.color ?? "lavender";
    const bar = buildBox(
      ctx,
      {
        at: [i * spacing, 0, 0],
        size: [barWidth, h, barDepth],
        color,
        ink: true,
      },
      group,
    );
    bars.push(bar);
    const valueText =
      typeof options.valueFormat === "function"
        ? options.valueFormat(item)
        : (options.valueFormat ?? `${item.value} ${item.unit}`);
    valueTexts.push(valueText);
    valueLabels.push(
      ctx.overlay.addLabel({
        at: topAnchor(bar),
        text: valueText,
        size: labelSize,
        color: "text",
        prefer: "above",
        leader: false,
        locked: true,
      }),
    );
    const baseAnchor = (): Vec3 => {
      group.updateMatrixWorld(true);
      const localX = bar.mesh.position.x + bar.mesh.scale.x / 2;
      const p = new THREE.Vector3(localX, -0.08, barDepth + 0.1).applyMatrix4(group.matrixWorld);
      return [p.x, p.y, p.z];
    };
    ctx.overlay.addLabel({
      at: baseAnchor,
      text: item.label,
      size: labelSize,
      color: "text",
      prefer: "below",
      leader: false,
      locked: true,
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
  const maxLabelWidth = Math.max(
    ...items.map((it, i) =>
      Math.max(measureLabelWidth(valueTexts[i], labelSize), measureLabelWidth(it.label, labelSize)),
    ),
  );
  ctx.cameraHooks.push((camera, allowedWidthPx) => {
    const right = new THREE.Vector3().setFromMatrixColumn(camera.matrixWorld, 0).normalize();
    const az = Math.atan2(-right.z, right.x);
    group.rotation.y = az;
    const halfWidth = Math.max(camera.right, 1e-6);
    const pxPerWorld = ctx.width / (2 * halfWidth);
    const depthWorld = barDepth + 0.2;
    const availablePx = Math.max(
      120,
      allowedWidthPx - depthWorld * pxPerWorld * Math.abs(Math.sin(2 * az)),
    );
    const n = items.length;
    if (n === 1) {
      const widthPx = Math.min(barWidth * pxPerWorld, availablePx - 4);
      bars[0].mesh.position.x = -widthPx / pxPerWorld / 2;
      bars[0].mesh.scale.x = Math.max(0.001, widthPx / pxPerWorld);
      if (baselineHandle) {
        baselineHandle.mesh.position.x = -bars[0].mesh.scale.x / 2 - 0.1;
        baselineHandle.mesh.scale.x = bars[0].mesh.scale.x + 0.2;
      }
      return;
    }
    const safeWidth = SAFE_AREA.x2 - SAFE_AREA.x1;
    const gapPx = 8;
    const byLabels = (safeWidth - maxLabelWidth - 4) / (n - 1);
    const byChart = availablePx / (n - 1);
    const baselineMarginPx = 0.2 * pxPerWorld;
    let sepPx = Math.min(maxLabelWidth + gapPx, byLabels, byChart);
    const minBarPx = Math.min(barWidth * pxPerWorld, 4);
    if (availablePx - (n - 1) * sepPx - baselineMarginPx < minBarPx) {
      sepPx = Math.max(0, (availablePx - minBarPx - baselineMarginPx) / (n - 1));
    }
    const maxBarPx = Math.max(0.5, availablePx - (n - 1) * sepPx - baselineMarginPx);
    const barPx = Math.min(barWidth * pxPerWorld, maxBarPx);
    const spacingWorld = sepPx / pxPerWorld;
    const barWidthWorld = barPx / pxPerWorld;
    for (let i = 0; i < n; i++) {
      bars[i].mesh.position.x = (i - (n - 1) / 2) * spacingWorld - barWidthWorld / 2;
      bars[i].mesh.scale.x = barWidthWorld;
    }
    if (baselineHandle) {
      baselineHandle.mesh.position.x = -((n - 1) / 2) * spacingWorld - barWidthWorld / 2 - 0.1;
      baselineHandle.mesh.scale.x = (n - 1) * spacingWorld + barWidthWorld + 0.2;
    }
  });
  const maxValuesByIndex = bars.map((b) => b.mesh.scale.y);
  const anchors = boxAnchors(group);
  const barsAlpha = options.alpha ?? options.opacity ?? 1;
  if (options.visible === false) group.visible = false;
  if (barsAlpha < 1) setTreeOpacity(group, barsAlpha);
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
    setVisible(next: boolean) {
      group.visible = next;
      return handle;
    },
    setOpacity(opacity: number) {
      setTreeOpacity(group, opacity);
      return handle;
    },
    setAlpha(next: number) {
      return handle.setOpacity(next);
    },
    isVisible() {
      return group.visible;
    },
    setColor(color: ColorInput) {
      for (const bar of bars) bar.setColor(color);
      return handle;
    },
    setPosition(a: number | Vec3, b?: number, c?: number) {
      const [x, y, z] = resolvePosition(a, b, c);
      group.position.set(x, y, z);
      return handle;
    },
    center() {
      return anchors.center();
    },
    top() {
      return anchors.top();
    },
    edge(side) {
      return anchors.edge(side);
    },
  };
  return handle;
}
