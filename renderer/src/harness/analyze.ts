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
}

export interface ReportTextItem {
  id: string;
  kind: "label" | "text" | "code" | "card" | "caption";
  text: string;
  bounds: Rect;
  fontSize: number;
  color: string;
  alpha: number;
  bgColor?: string;
  contrast?: number;
  anchor?: { x: number; y: number };
}

export interface LayoutFrameReport {
  frame: number;
  t_ms: number;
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
  arrowObstacles: ArrowObstacle[];
  baseCtx: CanvasRenderingContext2D;
  compositeCtx: CanvasRenderingContext2D;
  palette: Palette;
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
  const { overlayItems, captions, geometryBlocks, arrowObstacles, baseCtx, compositeCtx, palette } =
    input;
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
        item.kind === "code" || item.kind === "card" ? item.bgColor : undefined,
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
