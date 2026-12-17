// 2D convex hull and rectangle intersection area for screen-space label occlusion checks.
import type { Rect } from "../shared/types.js";

export type Point2 = [number, number];

function cross(o: Point2, a: Point2, b: Point2): number {
  return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
}

export function convexHull(points: Point2[]): Point2[] {
  const pts = [...points].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const unique: Point2[] = [];
  for (const p of pts) {
    if (
      unique.length === 0 ||
      p[0] !== unique[unique.length - 1][0] ||
      p[1] !== unique[unique.length - 1][1]
    ) {
      unique.push(p);
    }
  }
  if (unique.length <= 2) return unique;
  const lower: Point2[] = [];
  for (const p of unique) {
    while (
      lower.length >= 2 &&
      cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 1e-9
    ) {
      lower.pop();
    }
    lower.push(p);
  }
  const upper: Point2[] = [];
  for (let i = unique.length - 1; i >= 0; i--) {
    const p = unique[i];
    while (
      upper.length >= 2 &&
      cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 1e-9
    ) {
      upper.pop();
    }
    upper.push(p);
  }
  lower.pop();
  upper.pop();
  return [...lower, ...upper];
}

function clipHalfPlane(poly: Point2[], keepGreater: boolean, bound: number, axis: 0 | 1): Point2[] {
  if (poly.length === 0) return [];
  const out: Point2[] = [];
  const inside = (p: Point2): boolean => (keepGreater ? p[axis] >= bound : p[axis] <= bound);
  for (let i = 0; i < poly.length; i++) {
    const cur = poly[i];
    const prev = poly[(i - 1 + poly.length) % poly.length];
    const curIn = inside(cur);
    const prevIn = inside(prev);
    if (curIn !== prevIn) {
      const denom = cur[axis] - prev[axis];
      const t = denom === 0 ? 0 : (bound - prev[axis]) / denom;
      const other = axis === 0 ? 1 : 0;
      const p: Point2 = [0, 0];
      p[axis] = bound;
      p[other] = prev[other] + (cur[other] - prev[other]) * t;
      out.push(p);
    }
    if (curIn) out.push(cur);
  }
  return out;
}

function polygonArea(poly: Point2[]): number {
  if (poly.length < 3) return 0;
  let sum = 0;
  for (let i = 0; i < poly.length; i++) {
    const a = poly[i];
    const b = poly[(i + 1) % poly.length];
    sum += a[0] * b[1] - b[0] * a[1];
  }
  return Math.abs(sum) / 2;
}

export function polygonRectArea(poly: Point2[], rect: Rect): number {
  let clipped = poly;
  clipped = clipHalfPlane(clipped, true, rect.x1, 0);
  clipped = clipHalfPlane(clipped, false, rect.x2, 0);
  clipped = clipHalfPlane(clipped, true, rect.y1, 1);
  clipped = clipHalfPlane(clipped, false, rect.y2, 1);
  return polygonArea(clipped);
}
