// Three.js connectors and arrows with world-space thickness and deterministic reveal.
import * as THREE from "three";
import { clamp01 } from "../shared/math.js";
import type { ColorInput, Vec3 } from "../shared/types.js";
import type { ArrowEntry, ArrowWorldSegment, KitContext } from "./context.js";
import { boxAnchors, resolveAnchor, resolvePosition, setMaterialOpacity } from "./drawable.js";
import type { Anchor, ArrowHandle, ArrowOptions } from "./types.js";

interface Segment {
  mesh: THREE.Mesh;
  start: THREE.Vector3;
  end: THREE.Vector3;
  length: number;
  startCum: number;
  material: THREE.MeshBasicMaterial;
}

export interface ArrowHandleImpl extends ArrowHandle {
  readonly object: THREE.Group;
}

function orientCylinder(
  mesh: THREE.Mesh,
  from: THREE.Vector3,
  to: THREE.Vector3,
  length: number,
): void {
  const dir = to.clone().sub(from).normalize();
  mesh.position.copy(from).addScaledVector(dir, length / 2);
  mesh.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir);
}

export function buildArrow(
  ctx: KitContext,
  points: Anchor[],
  options: ArrowOptions = {},
  apiName = "k.arrow",
): ArrowHandleImpl {
  const density = ctx.resources;
  const group = new THREE.Group();
  ctx.addObject(group);
  const color = ctx.palette.resolve(options.color ?? "lavender");
  const radius = options.radius ?? 0.045;
  const headRadius = options.headRadius ?? 0.14;
  const headLength = options.headLength ?? 0.34;
  const opacity = options.alpha ?? options.opacity ?? 1;
  if (options.visible === false) group.visible = false;
  const baseMat = density.trackMaterial(
    new THREE.MeshBasicMaterial({ color, transparent: opacity < 1, opacity }),
  );
  const headMat = density.trackMaterial(
    new THREE.MeshBasicMaterial({ color, transparent: opacity < 1, opacity }),
  );
  const cylGeo = density.trackGeometry(new THREE.CylinderGeometry(1, 1, 1, 12, 1, false));
  const coneGeo = density.trackGeometry(new THREE.ConeGeometry(1, 1, 14, 1, false));
  const segments: Segment[] = [];
  const rawPoints: Anchor[] = points.map((p) => (typeof p === "function" ? p : [...p]));
  const hasDynamic = rawPoints.some((p) => typeof p === "function");
  if (rawPoints.length < 2)
    throw new Error(
      apiName === "k.arrow"
        ? "k.arrow: at least two points are required; write: k.arrow([0, 0, 0], [1, 1, 1])"
        : "k.connector: at least two points are required; write: k.connector([[0, 0, 0], [1, 1, 0], [2, 1, 1]])",
    );
  const resolveVecs = (): THREE.Vector3[] =>
    rawPoints.map((p) => {
      const v = resolveAnchor(p);
      return new THREE.Vector3(v[0], v[1], v[2]);
    });
  const vecs = resolveVecs();
  let cum = 0;
  for (let i = 0; i < vecs.length - 1; i++) {
    const from = vecs[i];
    const to = vecs[i + 1];
    const length = from.distanceTo(to);
    if (!hasDynamic && length < 1e-6) continue;
    const mesh = new THREE.Mesh(cylGeo, baseMat);
    mesh.frustumCulled = false;
    const seg: Segment = { mesh, start: from, end: to, length, startCum: cum, material: baseMat };
    if (length >= 1e-6) {
      orientCylinder(mesh, from, to, length);
      mesh.scale.set(radius, length, radius);
    } else {
      mesh.visible = false;
    }
    group.add(mesh);
    segments.push(seg);
    cum += length;
  }
  let totalLength =
    segments.length > 0
      ? segments[segments.length - 1].startCum + segments[segments.length - 1].length
      : 0;
  const hasHead = options.head ?? true;
  let head: THREE.Mesh | null = null;
  let headLengthActual = headLength;
  if (hasHead && segments.length > 0) {
    headLengthActual = Math.min(headLength, totalLength * 0.35);
    head = new THREE.Mesh(coneGeo, headMat);
    head.frustumCulled = false;
    group.add(head);
  }

  function placeHeadAt(end: THREE.Vector3, dir: THREE.Vector3): void {
    if (!head) return;
    head.position.copy(end).addScaledVector(dir, -headLengthActual / 2);
    head.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir);
    head.scale.set(headRadius, headLengthActual, headRadius);
  }

  let progress = 1;
  function applyProgress(): void {
    const limit = totalLength * clamp01(progress);
    let lastVisibleEnd: THREE.Vector3 | null = null;
    let lastDir: THREE.Vector3 | null = null;
    for (const seg of segments) {
      if (seg.length < 1e-6) {
        seg.mesh.visible = false;
        continue;
      }
      const segEnd = seg.startCum + seg.length;
      const visibleLen = Math.max(0, Math.min(limit, segEnd) - seg.startCum);
      if (visibleLen <= 1e-6) {
        seg.mesh.visible = false;
        continue;
      }
      seg.mesh.visible = true;
      const dir = seg.end.clone().sub(seg.start).normalize();
      const clippedEnd = seg.start.clone().addScaledVector(dir, visibleLen);
      orientCylinder(seg.mesh, seg.start, clippedEnd, visibleLen);
      seg.mesh.scale.set(radius, visibleLen, radius);
      lastVisibleEnd = clippedEnd;
      lastDir = dir;
    }
    if (head) {
      const showHead =
        lastVisibleEnd !== null &&
        lastDir !== null &&
        totalLength >= 1e-6 &&
        progress * totalLength >= totalLength - 1e-6;
      head.visible = showHead;
      if (showHead && lastVisibleEnd && lastDir) {
        const end = lastVisibleEnd.clone();
        if (segments.length > 0) {
          const lastSeg = segments[segments.length - 1];
          const lastSegVisible =
            Math.min(limit, lastSeg.startCum + lastSeg.length) - lastSeg.startCum;
          if (lastSegVisible > headLengthActual) {
            const clipped = lastSeg.start
              .clone()
              .addScaledVector(lastDir, lastSegVisible - headLengthActual);
            orientCylinder(lastSeg.mesh, lastSeg.start, clipped, lastSegVisible - headLengthActual);
            lastSeg.mesh.scale.set(radius, lastSegVisible - headLengthActual, radius);
          }
        }
        placeHeadAt(end, lastDir);
      }
    }
  }
  applyProgress();

  function syncDynamic(): void {
    if (!hasDynamic) return;
    const nextVecs = resolveVecs();
    let nextCum = 0;
    for (let i = 0; i < segments.length; i++) {
      const seg = segments[i];
      seg.start = nextVecs[i];
      seg.end = nextVecs[i + 1];
      seg.length = seg.start.distanceTo(seg.end);
      seg.startCum = nextCum;
      nextCum += seg.length;
    }
    totalLength = nextCum;
    headLengthActual = Math.min(headLength, totalLength * 0.35);
    applyProgress();
  }

  function worldSegments(): ArrowWorldSegment[] {
    if (!group.visible) return [];
    const limit = totalLength * clamp01(progress);
    const out: ArrowWorldSegment[] = [];
    for (const seg of segments) {
      const visibleLen = Math.max(0, Math.min(limit, seg.startCum + seg.length) - seg.startCum);
      if (visibleLen <= 1e-6) continue;
      const dir = seg.end.clone().sub(seg.start).normalize();
      const end = seg.start.clone().addScaledVector(dir, visibleLen);
      out.push({
        from: [seg.start.x, seg.start.y, seg.start.z],
        to: [end.x, end.y, end.z],
        radius,
      });
    }
    if (head?.visible && segments.length > 0) {
      const last = segments[segments.length - 1];
      if (last.length >= 1e-6) {
        const lastVisibleEnd = last.end;
        const dir = last.end.clone().sub(last.start).normalize();
        const base = lastVisibleEnd.clone().addScaledVector(dir, -headLengthActual);
        // Approximate the cone head as a thicker segment ending at the tip.
        out.push({
          from: [base.x, base.y, base.z],
          to: [lastVisibleEnd.x, lastVisibleEnd.y, lastVisibleEnd.z],
          radius: headRadius,
        });
      }
    }
    return out;
  }

  const anchors = boxAnchors(group);
  const handle: ArrowHandleImpl = {
    object: group,
    setProgress(next: number) {
      progress = next;
      applyProgress();
      return handle;
    },
    setOpacity(alpha: number) {
      const a = clamp01(alpha);
      for (const mat of [baseMat, headMat]) {
        setMaterialOpacity(mat, a);
      }
      return handle;
    },
    setAlpha(next: number) {
      return handle.setOpacity(next);
    },
    isVisible() {
      return group.visible;
    },
    setColor(next: ColorInput) {
      const resolved = ctx.palette.resolve(next);
      baseMat.color.set(resolved);
      headMat.color.set(resolved);
      return handle;
    },
    setVisible(next: boolean) {
      group.visible = next;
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
  const id = ctx.nextId("arrow");
  const entry: ArrowEntry = {
    id,
    object: group,
    worldSegments,
    sync: hasDynamic ? syncDynamic : undefined,
  };
  ctx.arrowEntries.push(entry);
  return handle;
}
