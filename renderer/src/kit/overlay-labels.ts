// Label placement with leader lines and deterministic collision avoidance.
import type { Palette, Rect, Vec3 } from "../shared/types.js";
import { SAFE_AREA } from "../shared/types.js";
import type { LabelRecord, OverlayItem } from "./overlay.js";
import { fontString } from "./overlay-panels.js";
import { type Point2, polygonRectArea } from "./polygon.js";

export interface GeometryBlock {
  id: string;
  rect: Rect;
  poly: Point2[];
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
  const gaps = [14, 28, 42, 58, 76, 96, 120, 148, 180, 214];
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
function nearestOnRect(anchor: { x: number; y: number }, rect: Rect): { x: number; y: number } {
  return {
    x: Math.min(Math.max(anchor.x, rect.x1), rect.x2),
    y: Math.min(Math.max(anchor.y, rect.y1), rect.y2),
  };
}

export function drawLabels(
  ctx: CanvasRenderingContext2D,
  records: LabelRecord[],
  fixedBlocks: Block[],
  geometryBlocks: GeometryBlock[],
  captionBlocks: Block[],
  project: ProjectFn,
  palette: Palette,
  opts: { measureOnly?: boolean; skipDraw?: boolean } = {},
): { items: OverlayItem[]; labelBlocks: Block[] } {
  const items: OverlayItem[] = [];
  const textBlocks: Block[] = [...fixedBlocks, ...captionBlocks];
  const labelBlocks: Block[] = [];
  for (const record of records) {
    if (!record.visible || record.alpha <= 0.01) continue;
    ctx.font = fontString(record.font, record.weight, record.size);
    const metrics = ctx.measureText(record.text);
    const ascent = metrics.actualBoundingBoxAscent;
    const descent = metrics.actualBoundingBoxDescent;
    const width = metrics.width;
    const height = ascent + descent;
    const anchorWorld = typeof record.at === "function" ? record.at() : record.at;
    const anchor = project([anchorWorld[0], anchorWorld[1], anchorWorld[2]] as Vec3);
    if (!Number.isFinite(anchor.x) || !Number.isFinite(anchor.y)) continue;
    const offsets = candidateOffsets(width, height, record.offset, record.prefer);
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
      if (score < bestScore) {
        bestScore = score;
        best = rect;
      }
    }
    const color = palette.resolve(record.color);
    if (!opts.skipDraw) {
      ctx.save();
      ctx.globalAlpha = record.alpha;
      if (record.leader) {
        const target = nearestOnRect(anchor, best);
        const dist = Math.hypot(target.x - anchor.x, target.y - anchor.y);
        if (dist > 4) {
          ctx.strokeStyle = palette.resolve("muted");
          ctx.lineWidth = 2.2;
          ctx.beginPath();
          ctx.moveTo(anchor.x, anchor.y);
          ctx.lineTo(target.x, target.y);
          ctx.stroke();
        }
        ctx.fillStyle = palette.resolve("lavender");
        ctx.beginPath();
        ctx.arc(anchor.x, anchor.y, 3.2, 0, Math.PI * 2);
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
      text: record.text,
      bounds: best,
      fontSize: record.size,
      color,
      alpha: record.alpha,
    };
    items.push(item);
    const block: Block = { id: record.id, rect: best };
    labelBlocks.push(block);
    textBlocks.push(block);
  }
  return { items, labelBlocks };
}
