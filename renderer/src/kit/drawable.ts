// Shared handle behaviour: position/setSize overloads, subtree opacity and
// world-space anchors for composite handles (rows, table, cells, bars, arrows).
import * as THREE from "three";
import { clamp01 } from "../shared/math.js";
import type { Vec3 } from "../shared/types.js";
import type { Anchor, BoxEdge } from "./types.js";

/**
 * Resolve an anchor to a world point. `[x, y]` stands for `[x, y, 0]`. A function is called;
 * a function it returns is called too (`words.wordAt(i)` returns a function, and wrapping that
 * once more is a natural thing to write). Nested functions are followed up to a small depth.
 */
export function resolveAnchor(at: Anchor): Vec3 {
  let value: unknown = at;
  for (let depth = 0; typeof value === "function"; depth++) {
    if (depth >= 8) {
      throw new Error(
        "an anchor returned another function more than 8 times; " +
          "write: at: () => box.center() (a function returning a point, [x, y, z])",
      );
    }
    value = (value as () => unknown)();
  }
  if (
    Array.isArray(value) &&
    (value.length === 2 || value.length === 3) &&
    value.every((v) => typeof v === "number" && Number.isFinite(v))
  ) {
    return [value[0], value[1], value[2] ?? 0];
  }
  throw new Error(
    `an anchor must be [x, y, z], [x, y] or a function returning one; ` +
      `write: k.label({ at: [0, 2, 0], text: "..." }) (got ${JSON.stringify(value)})`,
  );
}

/** Accepts (x, y, z) or [x, y, z]; both call shapes are part of the public API. */
export function resolvePosition(a: number | Vec3, b?: number, c?: number): Vec3 {
  if (typeof a === "number") {
    const pos: Vec3 = [a, b ?? 0, c ?? 0];
    if (!pos.every(Number.isFinite)) {
      throw new Error(
        `setPosition expects finite numbers; write: handle.setPosition([x, y, z]) or ` +
          `handle.setPosition(x, y, z), e.g. handle.setPosition([1, 2, 3]) (got ${JSON.stringify(pos)})`,
      );
    }
    return pos;
  }
  if (!Array.isArray(a) || a.length !== 3 || !a.every((v) => Number.isFinite(v))) {
    throw new Error(
      `setPosition expects [x, y, z] or (x, y, z); write: handle.setPosition([1, 2, 3]) ` +
        `(got ${JSON.stringify(a)})`,
    );
  }
  return [a[0], a[1], a[2]];
}

const FADES = "solidFade";

/**
 * Half visible means darker, not see-through: the colour moves towards the background and the
 * surface stays solid. Stacked translucent slabs turn into fog, which nobody can read.
 */
export function makeFadeSolid(material: THREE.Material, background: string): void {
  const basic = material as THREE.MeshBasicMaterial & THREE.LineBasicMaterial;
  if (!basic.isMeshBasicMaterial && !basic.isLineBasicMaterial) return;
  const toward = { value: new THREE.Color(background) };
  material.userData[FADES] = true;
  material.transparent = false;
  material.visible = material.opacity > GONE;
  material.onBeforeCompile = (shader) => {
    shader.uniforms.fadeToward = toward;
    shader.fragmentShader = shader.fragmentShader
      .replace("void main() {", "uniform vec3 fadeToward;\nvoid main() {")
      .replace(
        "#include <opaque_fragment>",
        "outgoingLight = mix(fadeToward, outgoingLight, opacity);\n#include <opaque_fragment>",
      );
  };
}

/** Below this a fading thing is gone. */
export const GONE = 0.06;

/** Set transparent+opacity on one material. Three compiles transparent:false materials with an
 *  OPAQUE shader define that forces alpha 1.0, so flipping the flag needs a recompile. */
export function setMaterialOpacity(material: THREE.Material, alpha: number): void {
  if (material.userData[FADES]) {
    material.opacity = alpha;
    material.visible = alpha > GONE;
    return;
  }
  const transparent = alpha < 1;
  if (material.transparent !== transparent) {
    material.transparent = transparent;
    material.needsUpdate = true;
  }
  material.opacity = alpha;
}

/** Set transparent+opacity on every material under object (handles share materials safely). */
export function setTreeOpacity(object: THREE.Object3D, alpha: number): void {
  const a = clamp01(alpha);
  object.traverse((o) => {
    const mesh = o as THREE.Mesh;
    const material = mesh.material;
    const list = Array.isArray(material) ? material : material ? [material] : [];
    for (const m of list) setMaterialOpacity(m, a);
  });
}

export interface BoxAnchors {
  center(): Vec3;
  top(): Vec3;
  edge(side: BoxEdge): Vec3;
}

function vec(p: THREE.Vector3): Vec3 {
  return [p.x, p.y, p.z];
}

/**
 * Anchors on a world-space bounding box with BoxHandle.face semantics:
 * "front" is the +z face centre, "bottom" its bottom edge midpoint,
 * "left"/"right" the midpoints of its vertical edges.
 */
export function anchorsOfBox(box: THREE.Box3, fallback: THREE.Vector3): BoxAnchors {
  const empty = (): boolean => box.isEmpty();
  return {
    center(): Vec3 {
      if (empty()) return vec(fallback);
      return vec(box.getCenter(new THREE.Vector3()));
    },
    top(): Vec3 {
      if (empty()) return vec(fallback);
      return [(box.min.x + box.max.x) / 2, box.max.y, (box.min.z + box.max.z) / 2];
    },
    edge(side: BoxEdge): Vec3 {
      if (empty()) return vec(fallback);
      const cx = (box.min.x + box.max.x) / 2;
      const cy = (box.min.y + box.max.y) / 2;
      if (side === "front") return [cx, cy, box.max.z];
      if (side === "bottom") return [cx, box.min.y, box.max.z];
      if (side === "left") return [box.min.x, cy, box.max.z];
      return [box.max.x, cy, box.max.z];
    },
  };
}

/** World-space bounding-box anchors of a scene-graph object (matrices refreshed). */
export function boxAnchors(object: THREE.Object3D): BoxAnchors {
  const box = new THREE.Box3();
  const anchorBox = (): THREE.Box3 => {
    object.updateMatrixWorld(true);
    box.setFromObject(object);
    return box;
  };
  return {
    center() {
      return anchorsOfBox(anchorBox(), object.position).center();
    },
    top() {
      return anchorsOfBox(anchorBox(), object.position).top();
    },
    edge(side: BoxEdge) {
      return anchorsOfBox(anchorBox(), object.position).edge(side);
    },
  };
}
