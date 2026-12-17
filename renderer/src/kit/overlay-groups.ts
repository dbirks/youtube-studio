// Group detection and token-row placement for anchored overlay labels.
import { clamp } from "../shared/math.js";
import type { Rect } from "../shared/types.js";
import { SAFE_AREA } from "../shared/types.js";
import type { LabelRecord } from "./overlay.js";
import type { ArrowObstacle, Block, GeometryBlock } from "./overlay-labels.js";
import { areStackedSlabs, type StackGroup } from "./overlay-stack.js";
import { pointInPoly, pointPolyDistance, polygonRectArea } from "./polygon.js";
import { clippedSegmentLength, rectRectDistance } from "./segment.js";

export interface MeasuredLabel {
  record: LabelRecord;
  width: number;
  height: number;
  ascent: number;
  descent: number;
  anchor: { x: number; y: number };
  owner: GeometryBlock | null;
}

export interface GroupPlacement {
  label: MeasuredLabel;
  rect: Rect;
  leaderFrom?: { x: number; y: number };
  leaderTo?: { x: number; y: number };
}

function overlapArea(a: Rect, b: Rect): number {
  const ox = Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1);
  const oy = Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1);
  return ox > 0 && oy > 0 ? ox * oy : 0;
}

function outsideArea(r: Rect): number {
  const ix = Math.max(0, Math.min(r.x2, SAFE_AREA.x2) - Math.max(r.x1, SAFE_AREA.x1));
  const iy = Math.max(0, Math.min(r.y2, SAFE_AREA.y2) - Math.max(r.y1, SAFE_AREA.y1));
  const area = Math.max(0, r.x2 - r.x1) * Math.max(0, r.y2 - r.y1);
  return Math.max(0, area - ix * iy);
}

export function findOwnerGeometry(
  recordId: string,
  anchor: { x: number; y: number },
  geometryBlocks: GeometryBlock[],
  ownerIds?: Map<string, string>,
): GeometryBlock | null {
  const explicitId = ownerIds?.get(recordId);
  if (explicitId) {
    const found = geometryBlocks.find((g) => g.id === explicitId);
    if (found) return found;
  }
  let owner: GeometryBlock | null = null;
  let bestArea = Number.POSITIVE_INFINITY;
  for (const geom of geometryBlocks) {
    if (
      !pointInPoly(geom.poly, anchor.x, anchor.y) &&
      pointPolyDistance(geom.poly, anchor.x, anchor.y) > 2
    ) {
      continue;
    }
    const area = (geom.rect.x2 - geom.rect.x1) * (geom.rect.y2 - geom.rect.y1);
    if (area < bestArea) {
      bestArea = area;
      owner = geom;
    }
  }
  return owner;
}

export function detectLabelGroups(
  measured: MeasuredLabel[],
  geometryBlocks: GeometryBlock[],
): { stacks: StackGroup[]; tokenRows: MeasuredLabel[][]; handledIds: Set<string> } {
  const handledIds = new Set<string>();
  const stacks: StackGroup[] = [];
  const free = measured.filter(
    (m) => !m.record.locked && m.record.offset === null && m.owner !== null,
  );

  const byStackId = new Map<string, MeasuredLabel[]>();
  for (const m of free) {
    const sid = m.owner?.stackId;
    if (!sid) continue;
    const list = byStackId.get(sid) ?? [];
    list.push(m);
    byStackId.set(sid, list);
  }
  for (const [stackId, labels] of byStackId) {
    if (labels.length < 2) continue;
    const geoms = geometryBlocks.filter((g) => g.stackId === stackId);
    stacks.push({ stackId, labels, geoms });
    for (const l of labels) handledIds.add(l.record.id);
  }

  const manual = free.filter((m) => !handledIds.has(m.record.id) && !m.owner?.stackId);
  const visited = new Set<string>();
  for (let i = 0; i < manual.length; i++) {
    if (visited.has(manual[i].record.id)) continue;
    const queue = [manual[i]];
    const cluster: MeasuredLabel[] = [];
    visited.add(manual[i].record.id);
    while (queue.length > 0) {
      const cur = queue.shift();
      if (!cur) break;
      cluster.push(cur);
      for (const cand of manual) {
        if (visited.has(cand.record.id) || !cur.owner || !cand.owner) continue;
        if (areStackedSlabs(cur.owner, cand.owner)) {
          visited.add(cand.record.id);
          queue.push(cand);
        }
      }
    }
    if (cluster.length >= 2) {
      const geomSet = new Set<GeometryBlock>();
      for (const c of cluster) if (c.owner) geomSet.add(c.owner);
      for (const g of geometryBlocks) {
        if (g.stackId || geomSet.has(g)) continue;
        if (cluster.some((c) => c.owner && areStackedSlabs(c.owner, g))) geomSet.add(g);
      }
      const geoms = [...geomSet].sort(
        (a, b) => (a.worldCenter?.[1] ?? 0) - (b.worldCenter?.[1] ?? 0),
      );
      const stackId = `inferred-${geoms[0].id}`;
      geoms.forEach((g, idx) => {
        if (g.stackIndex === undefined) g.stackIndex = idx;
      });
      stacks.push({ stackId, labels: cluster, geoms });
      for (const l of cluster) handledIds.add(l.record.id);
    }
  }

  const rowPool = free.filter((m) => !handledIds.has(m.record.id));
  const rowVisited = new Set<string>();
  const tokenRows: MeasuredLabel[][] = [];
  for (let i = 0; i < rowPool.length; i++) {
    if (rowVisited.has(rowPool[i].record.id)) continue;
    const queue = [rowPool[i]];
    const cluster: MeasuredLabel[] = [];
    rowVisited.add(rowPool[i].record.id);
    while (queue.length > 0) {
      const cur = queue.shift();
      if (!cur) break;
      cluster.push(cur);
      for (const cand of rowPool) {
        if (rowVisited.has(cand.record.id) || !cur.owner || !cand.owner) continue;
        if (
          !cur.owner.worldCenter ||
          !cand.owner.worldCenter ||
          !cur.owner.worldSize ||
          !cand.owner.worldSize
        ) {
          continue;
        }
        const dyWorld = Math.abs(cur.owner.worldCenter[1] - cand.owner.worldCenter[1]);
        const maxSy = Math.max(cur.owner.worldSize[1], cand.owner.worldSize[1]);
        if (dyWorld > maxSy * 0.8) continue;
        if (Math.abs(cur.anchor.x - cand.anchor.x) < 18) continue;
        const screenDist = rectRectDistance(cur.owner.rect, cand.owner.rect);
        const anchorDist = Math.hypot(cur.anchor.x - cand.anchor.x, cur.anchor.y - cand.anchor.y);
        if (screenDist <= 180 || anchorDist <= 260) {
          rowVisited.add(cand.record.id);
          queue.push(cand);
        }
      }
    }
    if (cluster.length >= 2) {
      cluster.sort((a, b) => a.anchor.x - b.anchor.x);
      tokenRows.push(cluster);
      for (const l of cluster) handledIds.add(l.record.id);
    }
  }

  return { stacks, tokenRows, handledIds };
}

export function placeTokenRow(
  row: MeasuredLabel[],
  textBlocks: Block[],
  geometryBlocks: GeometryBlock[],
  arrowObstacles: ArrowObstacle[],
): GroupPlacement[] {
  const gap1 = 12;
  const gap2 = 10;
  const scoreRect = (rect: Rect): number => {
    let score = outsideArea(rect) * 1e6;
    for (const block of textBlocks) {
      const area = overlapArea(rect, block.rect);
      if (area > 0.5) score += area * 1e6;
    }
    for (const geom of geometryBlocks) {
      const area = polygonRectArea(geom.poly, rect);
      if (area > 0.5) score += area * 500;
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
    return score;
  };

  const makeRect = (m: MeasuredLabel, y1: number): Rect => {
    const x1 = clamp(m.anchor.x - m.width / 2, SAFE_AREA.x1, SAFE_AREA.x2 - m.width);
    return { x1, y1, x2: x1 + m.width, y2: y1 + m.height };
  };
  const ownerRect = (m: MeasuredLabel): Rect =>
    m.owner?.rect ?? { x1: m.anchor.x, y1: m.anchor.y, x2: m.anchor.x, y2: m.anchor.y };
  const over1Y = (m: MeasuredLabel) => Math.min(m.anchor.y, ownerRect(m).y1) - gap1 - m.height;
  const under1Y = (m: MeasuredLabel) => ownerRect(m).y2 + gap1;

  const primarySide = row.some((m) => m.record.prefer === "below") ? "under" : "over";
  const singleSideRects = row.map((m) =>
    makeRect(m, primarySide === "under" ? under1Y(m) : over1Y(m)),
  );
  const singleSideOk = singleSideRects.every((r, idx) => {
    if (scoreRect(r) > 1) return false;
    for (let j = 0; j < idx; j++) {
      if (overlapArea(r, singleSideRects[j]) > 0.5) return false;
    }
    return true;
  });

  const placements: GroupPlacement[] = [];
  if (singleSideOk) {
    for (let i = 0; i < row.length; i++) {
      const m = row[i];
      const rect = singleSideRects[i];
      const targetY = primarySide === "under" ? ownerRect(m).y2 : ownerRect(m).y1;
      const anchorEdge = { x: m.anchor.x, y: targetY };
      const from = { x: (rect.x1 + rect.x2) / 2, y: primarySide === "under" ? rect.y1 : rect.y2 };
      const dist = Math.hypot(anchorEdge.x - from.x, anchorEdge.y - from.y);
      placements.push({
        label: m,
        rect,
        leaderFrom: m.record.leader && dist > 28 ? from : undefined,
        leaderTo: m.record.leader && dist > 28 ? anchorEdge : undefined,
      });
    }
    return placements;
  }

  const placedHere: Rect[] = [];
  for (let i = 0; i < row.length; i++) {
    const m = row[i];
    const o1 = over1Y(m);
    const u1 = under1Y(m);
    const o2 = o1 - m.height - gap2;
    const u2 = u1 + m.height + gap2;
    const preferUnder = m.record.prefer === "below" || (m.record.prefer !== "above" && i % 2 === 1);
    const ys = preferUnder ? [u1, o1, u2, o2] : [o1, u1, o2, u2];
    let bestRect = makeRect(m, ys[0]);
    let bestScore = Number.POSITIVE_INFINITY;
    let bestIsUnder = preferUnder;
    for (let k = 0; k < ys.length; k++) {
      const r = makeRect(m, ys[k]);
      let score = scoreRect(r) + k * 0.2;
      for (const prev of placedHere) {
        const area = overlapArea(r, prev);
        if (area > 0.5) score += area * 1e6;
      }
      if (score < bestScore) {
        bestScore = score;
        bestRect = r;
        bestIsUnder = ys[k] >= ownerRect(m).y2;
      }
    }
    placedHere.push(bestRect);
    const targetY = bestIsUnder ? ownerRect(m).y2 : ownerRect(m).y1;
    const anchorEdge = { x: m.anchor.x, y: targetY };
    const from = { x: (bestRect.x1 + bestRect.x2) / 2, y: bestIsUnder ? bestRect.y1 : bestRect.y2 };
    const dist = Math.hypot(anchorEdge.x - from.x, anchorEdge.y - from.y);
    placements.push({
      label: m,
      rect: bestRect,
      leaderFrom: m.record.leader && dist > 28 ? from : undefined,
      leaderTo: m.record.leader && dist > 28 ? anchorEdge : undefined,
    });
  }
  return placements;
}
