import * as THREE from "three";
import { clamp } from "../shared/math.js";
import { SAFE_AREA } from "../shared/types.js";
import type { FitCameraOptions, FitTarget } from "./types.js";

const ISO_ELEVATION_DEG = 35.264;

function flatten(targets: FitTarget | FitTarget[], out: FitTarget[]): void {
  if (Array.isArray(targets)) {
    for (const t of targets) flatten(t as FitTarget, out);
    return;
  }
  out.push(targets);
}

/** The Object3D a fit target or exit argument stands for: the object itself, or the
 *  `object`/`mesh`/`group` of a handle that wraps one. */
export function objectOf(target: FitTarget | unknown): THREE.Object3D | null {
  if ((target as THREE.Object3D)?.isObject3D) return target as THREE.Object3D;
  const t = target as { object?: THREE.Object3D; mesh?: THREE.Object3D; group?: THREE.Object3D };
  return t.object ?? t.mesh ?? t.group ?? null;
}

export function boundsOf(targets: FitTarget | FitTarget[]): THREE.Box3 {
  const list: FitTarget[] = [];
  flatten(targets, list);
  const box = new THREE.Box3();
  const tmp = new THREE.Box3();
  let hasAny = false;
  for (const target of list) {
    const explicit = target as { bounds?: () => THREE.Box3 };
    if (typeof explicit.bounds === "function") {
      tmp.copy(explicit.bounds());
      if (!tmp.isEmpty()) {
        if (hasAny) box.union(tmp);
        else box.copy(tmp);
        hasAny = true;
      }
      continue;
    }
    const obj = objectOf(target);
    if (!obj) continue;
    obj.updateMatrixWorld(true);
    tmp.setFromObject(obj);
    if (!tmp.isEmpty()) {
      if (hasAny) box.union(tmp);
      else box.copy(tmp);
      hasAny = true;
    }
  }
  if (!hasAny) box.setFromCenterAndSize(new THREE.Vector3(0, 0, 0), new THREE.Vector3(1, 1, 1));
  return box;
}

export interface CameraFitter {
  fit(): void;
  refit(): void;
  setTargets(targets: FitTarget | FitTarget[], options?: FitCameraOptions): void;
  isDynamic(): boolean;
  allowedWidthPx(): number;
  getTargets(): FitTarget | FitTarget[] | null;
}

export function createCameraFitter(
  camera: THREE.OrthographicCamera,
  width: number,
  height: number,
): CameraFitter {
  let targets: FitTarget | FitTarget[] | null = null;
  let options: FitCameraOptions = {};
  let dynamic = true;
  let settled = false;
  let allowedWidth = 900;

  camera.near = 0.1;
  camera.far = 400;
  camera.left = -4;
  camera.right = 4;
  camera.top = 4;
  camera.bottom = -4;
  camera.position.set(8, 8, 8);
  camera.lookAt(0, 0, 0);
  camera.updateProjectionMatrix();
  camera.updateMatrixWorld(true);

  function apply(): void {
    if (targets === null) return;
    const box = boundsOf(targets);
    const az = ((options.azimuth ?? 45) * Math.PI) / 180;
    const el = ((options.elevation ?? ISO_ELEVATION_DEG) * Math.PI) / 180;
    const pad = clamp(options.padding ?? 0.06, 0, 0.35);
    const dir = new THREE.Vector3(
      Math.sin(az) * Math.cos(el),
      Math.sin(el),
      Math.cos(az) * Math.cos(el),
    );
    const right = new THREE.Vector3(Math.cos(az), 0, -Math.sin(az));
    const up = new THREE.Vector3(
      dir.y * right.z - dir.z * right.y,
      dir.z * right.x - dir.x * right.z,
      dir.x * right.y - dir.y * right.x,
    ).normalize();

    let uMin = Infinity;
    let uMax = -Infinity;
    let vMin = Infinity;
    let vMax = -Infinity;
    const p = new THREE.Vector3();
    for (const cx of [box.min.x, box.max.x]) {
      for (const cy of [box.min.y, box.max.y]) {
        for (const cz of [box.min.z, box.max.z]) {
          p.set(cx, cy, cz);
          const u = p.dot(right);
          const v = p.dot(up);
          uMin = Math.min(uMin, u);
          uMax = Math.max(uMax, u);
          vMin = Math.min(vMin, v);
          vMax = Math.max(vMax, v);
        }
      }
    }
    const uCenter = (uMin + uMax) / 2;
    const vCenter = (vMin + vMax) / 2;
    const halfU = Math.max((uMax - uMin) / 2, 1e-3);
    const halfV = Math.max((vMax - vMin) / 2, 1e-3);
    const safeW = SAFE_AREA.x2 - SAFE_AREA.x1;
    const safeH = SAFE_AREA.y2 - SAFE_AREA.y1;
    const allowedHalfW = Math.max((safeW / 2) * (1 - pad), 1);
    const allowedHalfH = Math.max((safeH / 2) * (1 - pad), 1);
    allowedWidth = allowedHalfW * 2;
    // Keep the orthographic aspect fixed (halfW/halfH = width/height): one pixel density
    // fits the projected world bounds into the safe-area box without distorting the scene.
    const fitK = Math.max(
      (halfU * (height / 2)) / allowedHalfW,
      (halfV * (height / 2)) / allowedHalfH,
    );
    const halfW = fitK * (width / height);
    const halfH = fitK;
    const safeCenterX = (SAFE_AREA.x1 + SAFE_AREA.x2) / 2;
    const safeCenterY = (SAFE_AREA.y1 + SAFE_AREA.y2) / 2;
    const dxPx = safeCenterX - width / 2;
    const dyPx = safeCenterY - height / 2;
    const target = new THREE.Vector3()
      .addScaledVector(right, uCenter - (dxPx * fitK) / (height / 2))
      .addScaledVector(up, vCenter + (dyPx * fitK) / (height / 2));
    const dist = 120;
    camera.left = -halfW;
    camera.right = halfW;
    camera.top = halfH;
    camera.bottom = -halfH;
    camera.near = 0.1;
    camera.far = dist * 2 + 60;
    camera.position.copy(target).addScaledVector(dir, dist);
    camera.up.set(0, 1, 0);
    camera.lookAt(target);
    camera.updateProjectionMatrix();
    camera.updateMatrixWorld(true);
  }

  return {
    fit(): void {
      if (settled && !dynamic) return;
      apply();
      settled = true;
    },
    refit(): void {
      apply();
      settled = true;
    },
    setTargets(nextTargets: FitTarget | FitTarget[], nextOptions: FitCameraOptions = {}): void {
      targets = nextTargets;
      options = nextOptions;
      dynamic = options.dynamic ?? true;
      settled = false;
    },
    isDynamic(): boolean {
      return dynamic;
    },
    allowedWidthPx(): number {
      return allowedWidth;
    },
    getTargets(): FitTarget | FitTarget[] | null {
      return targets;
    },
  };
}
