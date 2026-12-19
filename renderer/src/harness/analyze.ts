// Per-frame layout analysis: readability, safe area, overlap, occlusion, contrast, usage.

import type { OverlayItem } from "../kit/overlay.js";
import type { ArrowObstacle, GeometryBlock } from "../kit/overlay-labels.js";
import { pointInPoly, polygonRectArea, rectPolyDistance } from "../kit/polygon.js";
import { clippedSegmentLength, pointRectDistance } from "../kit/segment.js";
import type { CaptionItem } from "../shared/captions.js";
import { blendRgb, contrastRatio, hexToRgb } from "../shared/colors.js";
import type { Palette, Rect } from "../shared/types.js";
import { SAFE_AREA } from "../shared/types.js";

export interface LayoutProblem {
  code: string;
  message: string;
  item?: string;
  /** object_cut_at_edge: which picture edge the object is cut at, for the once-per-shot dedup. */
  edge?: string;
}

export interface ReportTextItem {
  id: string;
  kind: "label" | "text" | "code" | "card" | "words" | "caption";
  text: string;
  bounds: Rect;
  fontSize: number;
  color: string;
  alpha: number;
  bgColor?: string;
  contrast?: number;
  anchor?: { x: number; y: number };
  groupId?: string;
}

export interface LayoutFrameReport {
  frame: number;
  t_ms: number;
  /** Index of the camera shot this frame belongs to; absent when the scene has no shots. */
  shot?: number;
  safe_area_share: number;
  safe_area_bbox_share: number;
  safe_area_used_pixels: number;
  problems: LayoutProblem[];
  items: ReportTextItem[];
}

export interface AnalyzeInput {
  width: number;
  height: number;
  frame: number;
  t_ms: number;
  overlayItems: OverlayItem[];
  captions: CaptionItem[];
  geometryBlocks: GeometryBlock[];
  /** Whole-object geometry entries (rows, table groups) checked for cuts at the picture edge. */
  groupObjects: GeometryBlock[];
  arrowObstacles: ArrowObstacle[];
  baseCtx: CanvasRenderingContext2D;
  compositeCtx: CanvasRenderingContext2D;
  palette: Palette;
}

/**
 * The picture ends where the caption band begins: below y = 1330 an object is behind the
 * captions, not framed. An object crossing a picture edge by at least 15 % and at most 85 %
 * of its projected area is cut; fully inside or fully outside is not a problem.
 */
const PICTURE_BOTTOM = 1330;
const CUT_MIN_SHARE = 0.15;
const CUT_MAX_SHARE = 0.85;

function rectInside(outer: Rect, inner: Rect, tol: number): boolean {
  return (
    inner.x1 >= outer.x1 - tol &&
    inner.y1 >= outer.y1 - tol &&
    inner.x2 <= outer.x2 + tol &&
    inner.y2 <= outer.y2 + tol
  );
}

/**
 * Which picture edge cuts this projected rectangle, and what share of its area is outside.
 * The side is the one with the most outside area; ties fall to left, right, top, bottom.
 */
function cutAtEdge(rect: Rect, width: number): { side: string; share: number } | null {
  const w = rect.x2 - rect.x1;
  const h = rect.y2 - rect.y1;
  const area = w * h;
  if (!(area > 0)) return null;
  const inW = Math.max(0, Math.min(rect.x2, width) - Math.max(rect.x1, 0));
  const inH = Math.max(0, Math.min(rect.y2, PICTURE_BOTTOM) - Math.max(rect.y1, 0));
  const outside = 1 - (inW * inH) / area;
  if (outside < CUT_MIN_SHARE || outside > CUT_MAX_SHARE) return null;
  const sides: [string, number][] = [
    ["left", Math.max(0, -rect.x1) * h],
    ["right", Math.max(0, rect.x2 - width) * h],
    ["top", Math.max(0, -rect.y1) * w],
    ["bottom", Math.max(0, rect.y2 - PICTURE_BOTTOM) * w],
  ];
  let side = sides[0][0];
  let best = sides[0][1];
  for (const [name, sideArea] of sides.slice(1)) {
    if (sideArea > best) {
      side = name;
      best = sideArea;
    }
  }
  return { side, share: outside };
}

function overlapArea(a: Rect, b: Rect): number {
  const ox = Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1);
  const oy = Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1);
  return ox > 0 && oy > 0 ? ox * oy : 0;
}

function r2(n: number): number {
  return Math.round(n * 100) / 100;
}

function sampleContrast(
  item: ReportTextItem,
  baseData: Uint8ClampedArray,
  cropX: number,
  cropY: number,
  cropW: number,
  cropH: number,
  bgHex?: string,
): number {
  const fg = hexToRgb(item.color);
  if (bgHex) {
    return contrastRatio(blendRgb(fg, hexToRgb(bgHex), item.alpha), hexToRgb(bgHex));
  }
  let worst = Number.POSITIVE_INFINITY;
  const cols = 4;
  const rows = 3;
  for (let j = 0; j < rows; j++) {
    const y = item.bounds.y1 + ((item.bounds.y2 - item.bounds.y1) * (j + 0.5)) / rows;
    for (let i = 0; i < cols; i++) {
      const x = item.bounds.x1 + ((item.bounds.x2 - item.bounds.x1) * (i + 0.5)) / cols;
      const px = Math.max(0, Math.min(cropW - 1, Math.round(x - cropX)));
      const py = Math.max(0, Math.min(cropH - 1, Math.round(y - cropY)));
      const idx = (py * cropW + px) * 4;
      const bg = { r: baseData[idx], g: baseData[idx + 1], b: baseData[idx + 2] };
      const ratio = contrastRatio(blendRgb(fg, bg, item.alpha), bg);
      if (ratio < worst) worst = ratio;
    }
  }
  return worst;
}

export function analyzeFrame(input: AnalyzeInput): LayoutFrameReport {
  const {
    overlayItems,
    captions,
    geometryBlocks,
    groupObjects,
    arrowObstacles,
    baseCtx,
    compositeCtx,
    palette,
  } = input;
  const items: ReportTextItem[] = [];
  for (const it of overlayItems) {
    items.push({
      id: it.id,
      kind: it.kind,
      text: it.text,
      bounds: it.bounds,
      fontSize: it.fontSize,
      color: it.color,
      alpha: it.alpha,
      bgColor: it.bgColor,
      contrast: 0,
      anchor: it.anchor,
      groupId: it.groupId,
    });
  }
  for (const cap of captions) {
    items.push({
      id: cap.id,
      kind: "caption",
      text: cap.text,
      bounds: cap.bounds,
      fontSize: cap.fontSize,
      color: cap.color,
      alpha: cap.alpha,
      contrast: 0,
    });
  }
  const cropW = SAFE_AREA.x2 - SAFE_AREA.x1;
  const cropH = SAFE_AREA.y2 - SAFE_AREA.y1;
  const baseData = baseCtx.getImageData(SAFE_AREA.x1, SAFE_AREA.y1, cropW, cropH).data;
  const problems: LayoutProblem[] = [];

  for (const item of items) {
    if (item.fontSize < 34 - 0.1) {
      problems.push({
        code: "text_too_small",
        item: item.id,
        message: `${item.id} font ${item.fontSize}px < 34px`,
      });
    }
    const outsideTol = 0.6;
    if (item.kind === "caption") {
      if (
        item.bounds.x1 < SAFE_AREA.x1 - outsideTol ||
        item.bounds.x2 > SAFE_AREA.x2 + outsideTol ||
        item.bounds.y1 < 0 ||
        item.bounds.y2 > SAFE_AREA.y2 + outsideTol
      ) {
        problems.push({
          code: "text_outside_safe_area",
          item: item.id,
          message: `${item.id} caption outside safe area`,
        });
      }
    } else if (
      item.bounds.x1 < SAFE_AREA.x1 - outsideTol ||
      item.bounds.x2 > SAFE_AREA.x2 + outsideTol ||
      item.bounds.y1 < SAFE_AREA.y1 - outsideTol ||
      item.bounds.y2 > SAFE_AREA.y2 + outsideTol
    ) {
      problems.push({
        code: "text_outside_safe_area",
        item: item.id,
        message: `${item.id} ${JSON.stringify(item.bounds)} outside safe area (90,120,990,1540)`,
      });
    }
    if (item.alpha >= 0.9) {
      const contrast = sampleContrast(
        item,
        baseData,
        SAFE_AREA.x1,
        SAFE_AREA.y1,
        cropW,
        cropH,
        item.bgColor,
      );
      item.contrast = r2(contrast);
      if (contrast < 4.5 - 0.01) {
        problems.push({
          code: "contrast_below_4_5",
          item: item.id,
          message: `${item.id} contrast ${contrast.toFixed(2)} < 4.5`,
        });
      }
    }
  }
  for (let i = 0; i < items.length; i++) {
    for (let j = i + 1; j < items.length; j++) {
      const a = items[i];
      const b = items[j];
      if (a.kind === "caption" && b.kind === "caption") continue;
      const area = overlapArea(a.bounds, b.bounds);
      if (area > 16) {
        const code =
          a.kind === "caption" || b.kind === "caption"
            ? "text_overlaps_caption"
            : "text_overlaps_text";
        problems.push({
          code,
          item: `${a.id}+${b.id}`,
          message: `${a.id} overlaps ${b.id} by ${area.toFixed(1)}px^2`,
        });
      }
    }
  }
  for (const item of items) {
    if (item.kind !== "label") continue;
    for (const geom of geometryBlocks) {
      const area = polygonRectArea(geom.poly, item.bounds);
      if (area > 30) {
        problems.push({
          code: "label_covered_by_geometry",
          item: item.id,
          message: `${item.id} label overlaps geometry ${geom.id} by ${area.toFixed(1)}px^2`,
        });
        break;
      }
    }
  }
  for (const item of items) {
    if (item.kind !== "label") continue;
    for (const arrow of arrowObstacles) {
      let crossed = 0;
      for (const seg of arrow.segments) {
        crossed += clippedSegmentLength(
          seg.x1,
          seg.y1,
          seg.x2,
          seg.y2,
          item.bounds,
          seg.thickness / 2,
        );
      }
      if (crossed > 1) {
        problems.push({
          code: "label_crossed_by_arrow",
          item: item.id,
          message: `${item.id} label is crossed by arrow ${arrow.id} (${crossed.toFixed(1)}px)`,
        });
        break;
      }
    }
  }
  {
    const labels = items.filter((it) => it.kind === "label" && it.anchor && it.alpha > 0.5);
    const owners = new Map<string, GeometryBlock>();
    for (const label of labels) {
      const a = label.anchor;
      if (!a) continue;
      let owner: GeometryBlock | null = null;
      let bestArea = Number.POSITIVE_INFINITY;
      for (const geom of geometryBlocks) {
        if (!pointInPoly(geom.poly, a.x, a.y)) continue;
        const area = (geom.rect.x2 - geom.rect.x1) * (geom.rect.y2 - geom.rect.y1);
        if (area < bestArea) {
          bestArea = area;
          owner = geom;
        }
      }
      if (owner) owners.set(label.id, owner);
    }
    const labelledBlocks = new Set<GeometryBlock>(owners.values());
    for (const label of labels) {
      const a = label.anchor;
      if (!a) continue;
      const own = owners.get(label.id) ?? null;
      const ownDist = own
        ? rectPolyDistance(own.poly, label.bounds)
        : pointRectDistance(a.x, a.y, label.bounds);
      let closer: { block: GeometryBlock; dist: number } | null = null;
      for (const geom of geometryBlocks) {
        if (geom === own || !labelledBlocks.has(geom)) continue;
        const d = rectPolyDistance(geom.poly, label.bounds);
        if (!closer || d < closer.dist) closer = { block: geom, dist: d };
      }
      if (closer && closer.dist < ownDist - 1) {
        problems.push({
          code: "label_nearer_other_object",
          item: label.id,
          message: `${label.id} box is ${closer.dist.toFixed(1)}px from labelled object ${closer.block.id} but ${ownDist.toFixed(1)}px from its own anchor ${own?.id ?? "point"}`,
        });
      }
    }
  }

  // Objects the picture cuts off: a shot framed something else and this object stands half
  // out of the picture. Parts of a registered group (rows slabs, table cells) are covered by
  // their group's report and skipped. Objects the scene declared as leaving the frame (k.exit)
  // are meant to be outside: the camera no longer holds them and they are not a finding.
  for (const block of [...geometryBlocks, ...groupObjects]) {
    if (block.exitsFrame) continue;
    const partOfGroup = groupObjects.some(
      (group) => group !== block && !group.exitsFrame && rectInside(group.rect, block.rect, 0.5),
    );
    if (partOfGroup) continue;
    const cut = cutAtEdge(block.rect, input.width);
    if (!cut) continue;
    problems.push({
      code: "object_cut_at_edge",
      item: block.id,
      edge: cut.side,
      message: `${block.id} (${block.kind}) is cut at the ${cut.side} edge: ${Math.round(
        cut.share * 100,
      )} % outside`,
    });
  }

  const comp = compositeCtx.getImageData(SAFE_AREA.x1, SAFE_AREA.y1, cropW, cropH).data;
  const bg = hexToRgb(palette.bg);
  let used = 0;
  let minX = cropW;
  let minY = cropH;
  let maxX = -1;
  let maxY = -1;
  for (let y = 0; y < cropH; y++) {
    for (let x = 0; x < cropW; x++) {
      const idx = (y * cropW + x) * 4;
      const dr = Math.abs(comp[idx] - bg.r);
      const dg = Math.abs(comp[idx + 1] - bg.g);
      const db = Math.abs(comp[idx + 2] - bg.b);
      if (dr + dg + db > 18) {
        used++;
        if (x < minX) minX = x;
        if (x > maxX) maxX = x;
        if (y < minY) minY = y;
        if (y > maxY) maxY = y;
      }
    }
  }
  const safePixels = cropW * cropH;
  const bboxArea = maxX >= minX && maxY >= minY ? (maxX - minX + 1) * (maxY - minY + 1) : 0;

  return {
    frame: input.frame,
    t_ms: input.t_ms,
    safe_area_share: used / safePixels,
    safe_area_bbox_share: bboxArea / safePixels,
    safe_area_used_pixels: used,
    problems,
    items,
  };
}
