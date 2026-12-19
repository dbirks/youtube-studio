// Label placement with leader lines and deterministic collision avoidance.
import { mixHex } from "../shared/colors.js";
import type { Palette, Rect, Vec3 } from "../shared/types.js";
import { SAFE_AREA } from "../shared/types.js";
import { resolveAnchor } from "./drawable.js";
import type { LabelRecord, OverlayItem } from "./overlay.js";
import {
  detectLabelGroups,
  findOwnerGeometry,
  type GroupPlacement,
  type MeasuredLabel,
  placeTokenRow,
} from "./overlay-groups.js";
import { fontString, readableOn } from "./overlay-panels.js";
import { placeStackColumn } from "./overlay-stack.js";
import { type Point2, pointInPoly, polygonRectArea } from "./polygon.js";
import { clippedSegmentLength } from "./segment.js";

export interface GeometryBlock {
  id: string;
  kind: string;
  rect: Rect;
  poly: Point2[];
  stackId?: string;
  stackIndex?: number;
  worldCenter?: Vec3;
  worldSize?: Vec3;
  baseColor?: string;
  /** The scene declared this object as leaving the frame (k.exit): the cut-at-edge check
   *  skips it; every other check still measures against it. */
  exitsFrame?: boolean;
}

export interface ArrowObstacleSegment {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  thickness: number;
}

export interface ArrowObstacle {
  id: string;
  segments: ArrowObstacleSegment[];
}

export interface Block {
  id: string;
  rect: Rect;
}

export type ProjectFn = (p: Vec3) => { x: number; y: number };

function overlapArea(a: Rect, b: Rect): number {
  const ox = Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1);
  const oy = Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1);
  return ox > 0 && oy > 0 ? ox * oy : 0;
}

function outsideArea(r: Rect, safe: { x1: number; y1: number; x2: number; y2: number }): number {
  const ix = Math.max(0, Math.min(r.x2, safe.x2) - Math.max(r.x1, safe.x1));
  const iy = Math.max(0, Math.min(r.y2, safe.y2) - Math.max(r.y1, safe.y1));
  const area = Math.max(0, r.x2 - r.x1) * Math.max(0, r.y2 - r.y1);
  return Math.max(0, area - ix * iy);
}

function candidateOffsets(
  w: number,
  h: number,
  preferred: [number, number] | null,
  prefer: "auto" | "above" | "below" | "left" | "right",
): [number, number][] {
  const gaps = [14, 28, 40, 42, 58, 76, 96, 120, 148, 180, 214];
  const above = gaps.map((g): [number, number] => [-w / 2, -h - g]);
  const below = gaps.map((g): [number, number] => [-w / 2, g]);
  const left = gaps.map((g): [number, number] => [-w - g, -h / 2]);
  const right = gaps.map((g): [number, number] => [g, -h / 2]);
  const diag = gaps.flatMap((g): [number, number][] => [
    [g, -h - 12],
    [-w - g, -h - 12],
    [g, 12],
    [-w - g, 12],
  ]);
  let groups: [number, number][][];
  if (prefer === "below") groups = [below, above, right, left, diag];
  else if (prefer === "above") groups = [above, below, left, right, diag];
  else if (prefer === "left") groups = [left, right, above, below, diag];
  else if (prefer === "right") groups = [right, left, above, below, diag];
  else groups = [above, below, left, right, diag];
  const list: [number, number][] = groups.flat();
  if (preferred) {
    list.unshift([preferred[0], preferred[1]]);
  }
  return list;
}
function lockedOffset(
  w: number,
  h: number,
  preferred: [number, number] | null,
  prefer: "auto" | "above" | "below" | "left" | "right",
): [number, number] {
  if (preferred) return [preferred[0], preferred[1]];
  const gap = 14;
  if (prefer === "below") return [-w / 2, gap];
  if (prefer === "left") return [-w - gap, -h / 2];
  if (prefer === "right") return [gap, -h / 2];
  return [-w / 2, -h - gap];
}

function nearestOnRect(anchor: { x: number; y: number }, rect: Rect): { x: number; y: number } {
  return {
    x: Math.min(Math.max(anchor.x, rect.x1), rect.x2),
    y: Math.min(Math.max(anchor.y, rect.y1), rect.y2),
  };
}

function leaderEnd(
  from: { x: number; y: number },
  anchor: { x: number; y: number },
  geometryBlocks: GeometryBlock[],
): { x: number; y: number } | null {
  let bestT = 1;
  for (const geom of geometryBlocks) {
    if (pointInPoly(geom.poly, from.x, from.y)) return null;
    if (!pointInPoly(geom.poly, anchor.x, anchor.y)) continue;
    let lo = 0;
    let hi = 1;
    let entered = false;
    for (let i = 1; i <= 48; i++) {
      const t = i / 48;
      const x = from.x + (anchor.x - from.x) * t;
      const y = from.y + (anchor.y - from.y) * t;
      if (pointInPoly(geom.poly, x, y)) {
        lo = (i - 1) / 48;
        hi = t;
        entered = true;
        break;
      }
    }
    if (!entered) continue;
    for (let i = 0; i < 16; i++) {
      const mid = (lo + hi) / 2;
      const x = from.x + (anchor.x - from.x) * mid;
      const y = from.y + (anchor.y - from.y) * mid;
      if (pointInPoly(geom.poly, x, y)) hi = mid;
      else lo = mid;
    }
    const entryT = hi;
    if (entryT < bestT) bestT = entryT;
  }
  if (bestT >= 1) return anchor;
  return {
    x: from.x + (anchor.x - from.x) * bestT,
    y: from.y + (anchor.y - from.y) * bestT,
  };
}

function emitLabel(
  ctx: CanvasRenderingContext2D,
  m: MeasuredLabel,
  best: Rect,
  textBlocks: Block[],
  geometryBlocks: GeometryBlock[],
  palette: Palette,
  items: OverlayItem[],
  labelBlocks: Block[],
  opts: {
    skipDraw?: boolean;
    isGroup?: boolean;
    leaderFrom?: { x: number; y: number };
    leaderTo?: { x: number; y: number };
  },
): void {
  const { record, width, height, ascent, anchor } = m;
  // Words that must stand on an object get a dark plate, so they are readable on any colour.
  const bg = palette.resolve("bg");
  const onObject = geometryBlocks.some((g) => polygonRectArea(g.poly, best) > 0.5);
  const color = onObject
    ? readableOn(mixHex(bg, palette.resolve(record.color), record.alpha), bg, record.alpha, palette)
    : palette.resolve(record.color);
  if (!opts.skipDraw) {
    ctx.save();
    ctx.globalAlpha = record.alpha;
    if (record.leader) {
      let target: { x: number; y: number } | null = null;
      let end: { x: number; y: number } | null = null;
      if (opts.leaderFrom && opts.leaderTo) {
        target = opts.leaderFrom;
        end = opts.leaderTo;
      } else if (!opts.isGroup) {
        const candidateTarget = nearestOnRect(anchor, best);
        const anchorInside =
          anchor.x >= best.x1 && anchor.x <= best.x2 && anchor.y >= best.y1 && anchor.y <= best.y2;
        const dist = Math.hypot(candidateTarget.x - anchor.x, candidateTarget.y - anchor.y);
        if (!anchorInside && dist > 40) {
          target = candidateTarget;
          end = leaderEnd(candidateTarget, anchor, geometryBlocks);
        }
      }
      if (target && end) {
        let blocked = false;
        for (const block of textBlocks) {
          if (clippedSegmentLength(target.x, target.y, end.x, end.y, block.rect, 0) > 0.5) {
            blocked = true;
            break;
          }
        }
        if (!blocked) {
          ctx.strokeStyle = palette.resolve("muted");
          ctx.lineWidth = 2.2;
          ctx.lineCap = "butt";
          ctx.beginPath();
          ctx.moveTo(target.x, target.y);
          ctx.lineTo(end.x, end.y);
          ctx.stroke();
          ctx.lineCap = "round";
          ctx.fillStyle = palette.resolve("lavender");
          ctx.beginPath();
          ctx.arc(end.x, end.y, 3.2, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }
    if (onObject) {
      ctx.globalAlpha = 1;
      ctx.fillStyle = bg;
      ctx.beginPath();
      ctx.roundRect(best.x1 - 10, best.y1 - 8, width + 20, height + 16, 8);
      ctx.fill();
    }
    ctx.font = fontString(record.font, record.weight, record.size);
    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    ctx.fillStyle = color;
    ctx.fillText(record.text, best.x1, best.y1 + ascent);
    ctx.restore();
  }
  const item: OverlayItem = {
    id: record.id,
    kind: "label",
    bgColor: onObject ? bg : undefined,
    text: record.text,
    bounds: best,
    fontSize: record.size,
    color,
    alpha: onObject ? 1 : record.alpha,
    anchor: { x: anchor.x, y: anchor.y },
  };
  items.push(item);
  const block: Block = { id: record.id, rect: best };
  labelBlocks.push(block);
  textBlocks.push(block);
}

export function drawLabels(
  ctx: CanvasRenderingContext2D,
  records: LabelRecord[],
  fixedBlocks: Block[],
  geometryBlocks: GeometryBlock[],
  arrowObstacles: ArrowObstacle[],
  captionBlocks: Block[],
  project: ProjectFn,
  palette: Palette,
  opts: {
    measureOnly?: boolean;
    skipDraw?: boolean;
    ownerIds?: Map<string, string>;
    stackSides?: Record<string, "left" | "right">;
  } = {},
): { items: OverlayItem[]; labelBlocks: Block[] } {
  const items: OverlayItem[] = [];
  const textBlocks: Block[] = [...fixedBlocks, ...captionBlocks];
  const labelBlocks: Block[] = [];
  const measured: MeasuredLabel[] = [];
  for (const record of records) {
    if (!record.visible || record.alpha <= 0.01) continue;
    ctx.font = fontString(record.font, record.weight, record.size);
    const metrics = ctx.measureText(record.text);
    const ascent = metrics.actualBoundingBoxAscent;
    const descent = metrics.actualBoundingBoxDescent;
    const width = metrics.width;
    const height = ascent + descent;
    const anchorWorld = resolveAnchor(record.at);
    const anchor = project([anchorWorld[0], anchorWorld[1], anchorWorld[2]] as Vec3);
    if (!Number.isFinite(anchor.x) || !Number.isFinite(anchor.y)) continue;
    const owner = findOwnerGeometry(record.id, anchor, geometryBlocks, opts.ownerIds);
    measured.push({ record, width, height, ascent, descent, anchor, owner });
  }

  const { stacks, tokenRows, handledIds } = detectLabelGroups(measured, geometryBlocks);
  const groupPlacements = new Map<string, GroupPlacement>();
  for (const stack of stacks) {
    for (const p of placeStackColumn(stack, textBlocks, captionBlocks, palette, opts.stackSides)) {
      groupPlacements.set(p.label.record.id, p);
      textBlocks.push({ id: p.label.record.id, rect: p.rect });
    }
  }
  for (const row of tokenRows) {
    for (const p of placeTokenRow(row, textBlocks, geometryBlocks, arrowObstacles)) {
      groupPlacements.set(p.label.record.id, p);
      textBlocks.push({ id: p.label.record.id, rect: p.rect });
    }
  }

  for (const m of measured) {
    const { record, width, height, anchor } = m;
    if (handledIds.has(record.id)) {
      const p = groupPlacements.get(record.id);
      if (!p) continue;
      emitLabel(ctx, m, p.rect, textBlocks, geometryBlocks, palette, items, labelBlocks, {
        skipDraw: opts.skipDraw,
        isGroup: true,
        leaderFrom: p.leaderFrom,
        leaderTo: p.leaderTo,
      });
      continue;
    }
    const offsets = record.locked
      ? [lockedOffset(width, height, record.offset, record.prefer)]
      : candidateOffsets(width, height, record.offset, record.prefer);
    let best: Rect = { x1: 0, y1: 0, x2: 0, y2: 0 };
    let bestScore = Number.POSITIVE_INFINITY;
    for (let idx = 0; idx < offsets.length; idx++) {
      const [dx, dy] = offsets[idx];
      const rect: Rect = {
        x1: anchor.x + dx,
        y1: anchor.y + dy,
        x2: anchor.x + dx + width,
        y2: anchor.y + dy + height,
      };
      let score = idx * 0.05;
      score += outsideArea(rect, SAFE_AREA) * 1e6;
      for (const block of textBlocks) {
        const area = overlapArea(rect, block.rect);
        if (area > 0.5) score += area * 1e6;
      }
      for (const geom of geometryBlocks) {
        const area = polygonRectArea(geom.poly, rect);
        if (area > 0.5) score += area * 50;
      }
      for (const arrow of arrowObstacles) {
        let crossed = 0;
        for (const seg of arrow.segments) {
          crossed += clippedSegmentLength(
            seg.x1,
            seg.y1,
            seg.x2,
            seg.y2,
            rect,
            seg.thickness / 2 + 4,
          );
        }
        if (crossed > 0.5) score += 1e6 + crossed * 100;
      }
      if (score < bestScore) {
        bestScore = score;
        best = rect;
      }
    }
    emitLabel(ctx, m, best, textBlocks, geometryBlocks, palette, items, labelBlocks, {
      skipDraw: opts.skipDraw,
    });
  }
  return { items, labelBlocks };
}
