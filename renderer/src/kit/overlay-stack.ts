// Stack-of-slabs detection and single-column label placement.
import { hexToRgb, relativeLuminance } from "../shared/colors.js";
import { clamp } from "../shared/math.js";
import type { Palette, Rect } from "../shared/types.js";
import { SAFE_AREA } from "../shared/types.js";
import type { GroupPlacement, MeasuredLabel } from "./overlay-groups.js";
import type { Block, GeometryBlock } from "./overlay-labels.js";
import { type Point2, polygonRectArea } from "./polygon.js";

export interface StackGroup {
  stackId: string;
  labels: MeasuredLabel[];
  geoms: GeometryBlock[];
}

export function areStackedSlabs(a: GeometryBlock, b: GeometryBlock): boolean {
  if (!a.worldCenter || !b.worldCenter || !a.worldSize || !b.worldSize) return false;
  const [ax, ay, az] = a.worldCenter;
  const [bx, by, bz] = b.worldCenter;
  const [asx, asy, asz] = a.worldSize;
  const [bsx, bsy, bsz] = b.worldSize;
  if (asy > Math.max(asx, asz) * 1.1 || bsy > Math.max(bsx, bsz) * 1.1) return false;
  if (Math.abs(ay - by) < (asy + bsy) * 0.45) return false;
  const sizeRatioX = Math.max(asx, bsx) / Math.max(1e-6, Math.min(asx, bsx));
  const sizeRatioZ = Math.max(asz, bsz) / Math.max(1e-6, Math.min(asz, bsz));
  if (sizeRatioX > 1.6 || sizeRatioZ > 1.6) return false;
  return Math.hypot(ax - bx, az - bz) <= 2.2 * Math.max(asx, asz, bsx, bsz);
}

function facingTip(poly: Point2[], side: "left" | "right"): { x: number; y: number } {
  if (poly.length === 0) return { x: 0, y: 0 };
  const extremeX =
    side === "right" ? Math.max(...poly.map((p) => p[0])) : Math.min(...poly.map((p) => p[0]));
  const pts = poly.filter((p) => Math.abs(p[0] - extremeX) <= 1.5);
  const avgY = pts.reduce((sum, p) => sum + p[1], 0) / Math.max(1, pts.length);
  return { x: extremeX, y: avgY };
}

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function computeHighlightedSet(stack: StackGroup, palette: Palette): Set<string> {
  const accentHex = palette.resolve("accent").toLowerCase();
  const colors = stack.geoms
    .map((g) => g.baseColor?.toLowerCase())
    .filter((c): c is string => Boolean(c));
  const counts = new Map<string, number>();
  for (const c of colors) counts.set(c, (counts.get(c) ?? 0) + 1);
  let majorityColor = "";
  let majorityCount = 0;
  for (const [c, n] of counts) {
    if (n > majorityCount) {
      majorityColor = c;
      majorityCount = n;
    }
  }
  const allAccent = colors.length > 0 && colors.every((c) => c === accentHex);
  const majLum = majorityColor ? relativeLuminance(hexToRgb(majorityColor)) : 0;
  const xs = stack.geoms.map((g) => g.worldCenter?.[0]).filter((v): v is number => v !== undefined);
  const zs = stack.geoms.map((g) => g.worldCenter?.[2]).filter((v): v is number => v !== undefined);
  const medX = xs.length > 0 ? median(xs) : 0;
  const medZ = zs.length > 0 ? median(zs) : 0;
  const maxFootprint = Math.max(
    0.1,
    ...stack.geoms.map((g) => Math.max(g.worldSize?.[0] ?? 0, g.worldSize?.[2] ?? 0)),
  );
  const hasNormalWeight = stack.labels.some((l) => l.record.weight <= 500);
  const out = new Set<string>();
  for (const l of stack.labels) {
    const labelColor = palette.resolve(l.record.color).toLowerCase();
    const geom = l.owner;
    const geomColor = geom?.baseColor?.toLowerCase();
    const colorHit =
      labelColor === accentHex ||
      (!allAccent && geomColor === accentHex) ||
      (geomColor !== undefined &&
        majorityColor !== "" &&
        geomColor !== majorityColor &&
        relativeLuminance(hexToRgb(geomColor)) > majLum + 0.03);
    const weightHit = hasNormalWeight && l.record.weight > 500;
    const movedHit =
      geom?.worldCenter !== undefined &&
      xs.length >= 2 &&
      Math.hypot(geom.worldCenter[0] - medX, geom.worldCenter[2] - medZ) > 0.25 * maxFootprint;
    if (colorHit || weightHit || movedHit) out.add(l.record.id);
  }
  return out;
}

export function placeStackColumn(
  stack: StackGroup,
  textBlocks: Block[],
  captionBlocks: Block[],
  palette: Palette,
  stackSides?: Record<string, "left" | "right">,
): GroupPlacement[] {
  const geoms = stack.geoms;
  const stackRect: Rect = {
    x1: Math.min(...geoms.map((g) => g.rect.x1)),
    y1: Math.min(...geoms.map((g) => g.rect.y1)),
    x2: Math.max(...geoms.map((g) => g.rect.x2)),
    y2: Math.max(...geoms.map((g) => g.rect.y2)),
  };
  let side: "left" | "right" = stackSides?.[stack.stackId] ?? "right";
  const explicitSide = stack.labels.find(
    (l) => l.record.prefer === "left" || l.record.prefer === "right",
  )?.record.prefer;
  if (explicitSide === "left" || explicitSide === "right") {
    side = explicitSide;
  } else if (!stackSides?.[stack.stackId]) {
    const maxW = Math.max(...stack.labels.map((l) => l.width));
    const rightAvail = SAFE_AREA.x2 - (stackRect.x2 + 16);
    const leftAvail = stackRect.x1 - 16 - SAFE_AREA.x1;
    if (rightAvail < maxW && leftAvail > rightAvail + 60) side = "left";
  }

  const ordered = [...stack.labels].sort((a, b) => {
    if (a.owner?.stackIndex !== undefined && b.owner?.stackIndex !== undefined) {
      return b.owner.stackIndex - a.owner.stackIndex;
    }
    return a.anchor.y - b.anchor.y;
  });
  const highlighted = computeHighlightedSet(stack, palette);
  const tips = ordered.map((l) =>
    l.owner ? facingTip(l.owner.poly, side) : { x: l.anchor.x, y: l.anchor.y },
  );

  const GAP = 16;
  const maxW = Math.max(...ordered.map((l) => l.width));
  const xFor = (w: number): number => {
    if (side === "right") {
      const ideal = stackRect.x2 + GAP;
      if (ideal + maxW <= SAFE_AREA.x2) return ideal;
      return Math.max(SAFE_AREA.x1, Math.min(ideal, SAFE_AREA.x2 - w));
    }
    const idealX2 = stackRect.x1 - GAP;
    if (idealX2 - maxW >= SAFE_AREA.x1) return idealX2 - w;
    return Math.min(SAFE_AREA.x2 - w, Math.max(SAFE_AREA.x1, idealX2 - w));
  };

  const colX1 = Math.min(...ordered.map((l) => xFor(l.width)));
  const colX2 = Math.max(...ordered.map((l) => xFor(l.width) + l.width));
  const stackMidY = (stackRect.y1 + stackRect.y2) / 2;
  let minY: number = SAFE_AREA.y1;
  let maxY: number = SAFE_AREA.y2;
  for (const b of [...textBlocks, ...captionBlocks]) {
    if (Math.min(colX2, b.rect.x2) <= Math.max(colX1, b.rect.x1)) continue;
    const bMid = (b.rect.y1 + b.rect.y2) / 2;
    if (bMid > stackMidY) maxY = Math.min(maxY, b.rect.y1 - 10);
    else minY = Math.max(minY, b.rect.y2 + 10);
  }
  const availH = Math.max(40, maxY - minY);
  const MIN_GAP = 6;
  const stackH = Math.max(0, tips[tips.length - 1].y - tips[0].y);
  const maxReachH = Math.min(availH, Math.max(stackH + 280, stackH * 3.0));
  const sumAllH = ordered.reduce((s, l) => s + l.height, 0);
  const neededAll = sumAllH + (ordered.length - 1) * MIN_GAP;

  let activeIndices = ordered.map((_, idx) => idx);
  if (neededAll > maxReachH) {
    const hlIndices = activeIndices.filter((i) => highlighted.has(ordered[i].record.id));
    if (hlIndices.length > 0) {
      activeIndices = hlIndices;
    } else {
      const avgH = sumAllH / ordered.length + MIN_GAP;
      const keep = Math.max(2, Math.floor((maxReachH + MIN_GAP) / avgH));
      if (keep < ordered.length) {
        const picked = new Set<number>([0, ordered.length - 1]);
        for (let k = 1; k < keep - 1; k++) {
          picked.add(Math.round((k * (ordered.length - 1)) / (keep - 1)));
        }
        activeIndices = [...picked].sort((a, b) => a - b);
      }
    }
  }

  const active = activeIndices.map((idx) => ({ label: ordered[idx], tip: tips[idx] }));
  const idealYs = active.map(({ label, tip }) =>
    clamp(tip.y - label.height / 2, minY, maxY - label.height),
  );
  let fitsAtSlab = true;
  for (let i = 0; i < active.length - 1; i++) {
    if (idealYs[i] + active[i].label.height + MIN_GAP > idealYs[i + 1]) {
      fitsAtSlab = false;
      break;
    }
  }
  let finalYs = idealYs;
  if (!fitsAtSlab && active.length > 1) {
    const sumH = active.reduce((s, a) => s + a.label.height, 0);
    const centerY = (active[0].tip.y + active[active.length - 1].tip.y) / 2;
    const idealSpan =
      active[active.length - 1].tip.y +
      active[active.length - 1].label.height / 2 -
      (active[0].tip.y - active[0].label.height / 2);
    const maxGap = Math.max(MIN_GAP, (availH - sumH) / (active.length - 1));
    const gap = Math.min(
      maxGap,
      idealSpan > sumH ? Math.max(MIN_GAP, (idealSpan - sumH) / (active.length - 1)) : 8,
    );
    const colH = sumH + (active.length - 1) * gap;
    let y = clamp(centerY - colH / 2, minY, Math.max(minY, maxY - colH));
    finalYs = active.map(({ label }) => {
      const cur = y;
      y += label.height + gap;
      return cur;
    });
  }

  return active.map(({ label, tip }, idx) => {
    const x1 = xFor(label.width);
    const y1 = finalYs[idx];
    const rect: Rect = { x1, y1, x2: x1 + label.width, y2: y1 + label.height };
    const midY = (rect.y1 + rect.y2) / 2;
    const fromX = side === "right" ? rect.x1 - 4 : rect.x2 + 4;
    const dist = Math.hypot(tip.x - fromX, tip.y - midY);
    const onOwn = label.owner ? polygonRectArea(label.owner.poly, rect) > 0.5 : false;
    const needLeader = label.record.leader && !onOwn && dist > 22;
    return {
      label,
      rect,
      leaderFrom: needLeader ? { x: fromX, y: midY } : undefined,
      leaderTo: needLeader ? tip : undefined,
    };
  });
}
