// Screen-space segment/rectangle intersection helpers for layout checks and avoidance.
import type { Rect } from "../shared/types.js";

/** Length (px) of the part of segment A-B inside the rectangle expanded by `inflate` per side. */
export function clippedSegmentLength(
  ax: number,
  ay: number,
  bx: number,
  by: number,
  rect: Rect,
  inflate = 0,
): number {
  const x1 = rect.x1 - inflate;
  const x2 = rect.x2 + inflate;
  const y1 = rect.y1 - inflate;
  const y2 = rect.y2 + inflate;
  const dx = bx - ax;
  const dy = by - ay;
  let t0 = 0;
  let t1 = 1;
  const p = [-dx, dx, -dy, dy];
  const q = [ax - x1, x2 - ax, ay - y1, y2 - ay];
  for (let i = 0; i < 4; i++) {
    const pi = p[i];
    const qi = q[i];
    if (Math.abs(pi) < 1e-9) {
      if (qi < 0) return 0;
      continue;
    }
    const t = qi / pi;
    if (pi < 0) {
      if (t > t0) t0 = t;
    } else {
      if (t < t1) t1 = t;
    }
    if (t0 > t1) return 0;
  }
  return (t1 - t0) * Math.hypot(dx, dy);
}

/** Shortest distance between point P and rectangle R (0 when inside). */
export function pointRectDistance(px: number, py: number, rect: Rect): number {
  const dx = Math.max(rect.x1 - px, 0, px - rect.x2);
  const dy = Math.max(rect.y1 - py, 0, py - rect.y2);
  return Math.hypot(dx, dy);
}

/** Shortest distance between rectangles R and S (0 when overlapping or touching). */
export function rectRectDistance(a: Rect, b: Rect): number {
  const dx = Math.max(a.x1 - b.x2, b.x1 - a.x2, 0);
  const dy = Math.max(a.y1 - b.y2, b.y1 - a.y2, 0);
  return Math.hypot(dx, dy);
}
