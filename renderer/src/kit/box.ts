// Box/slab primitive: three-band flat shading, ink silhouette and edge lines.
import * as THREE from "three";
import { bandsFor, createPalette } from "../shared/colors.js";
import type { ColorInput, Palette, Vec3 } from "../shared/types.js";
import type { KitContext, StackMeta } from "./context.js";
import { GONE, resolvePosition, setMaterialOpacity } from "./drawable.js";
import { markKitBuilt } from "./normalize.js";
import type { BoxEdge, BoxHandle, BoxOptions } from "./types.js";

export interface BoxHandleImpl extends BoxHandle {
  readonly object: THREE.Mesh;
  readonly mesh: THREE.Mesh;
  readonly topMaterial: THREE.MeshBasicMaterial;
  readonly frontMaterial: THREE.MeshBasicMaterial;
  readonly sideMaterial: THREE.MeshBasicMaterial;
  readonly outlineMaterial: THREE.MeshBasicMaterial;
  readonly edgeMaterial: THREE.LineBasicMaterial;
}

function applyBands(
  baseHex: string,
  top: THREE.MeshBasicMaterial,
  front: THREE.MeshBasicMaterial,
  side: THREE.MeshBasicMaterial,
): void {
  const bands = bandsFor(baseHex);
  top.color.set(bands.top);
  front.color.set(bands.front);
  side.color.set(bands.side);
}

export function isTreeVisible(object: THREE.Object3D): boolean {
  let cur: THREE.Object3D | null = object;
  while (cur) {
    if (!cur.visible) return false;
    cur = cur.parent;
  }
  return true;
}

export function buildBox(
  ctx: KitContext,
  options: BoxOptions,
  parent?: THREE.Object3D,
  stackMeta?: StackMeta,
): BoxHandleImpl {
  const size: [number, number, number] = options.size ? [...options.size] : [1, 1, 1];
  const at: Vec3 = [...options.at];
  const palette: Palette = ctx.palette ?? createPalette();
  const base = palette.resolve(options.color ?? "lavender");
  const bands = bandsFor(base);
  const topMaterial = ctx.resources.trackMaterial(
    new THREE.MeshBasicMaterial({ color: bands.top }),
  );
  const frontMaterial = ctx.resources.trackMaterial(
    new THREE.MeshBasicMaterial({ color: bands.front }),
  );
  const sideMaterial = ctx.resources.trackMaterial(
    new THREE.MeshBasicMaterial({ color: bands.side }),
  );
  const bottomMaterial = ctx.resources.trackMaterial(
    new THREE.MeshBasicMaterial({ color: palette.resolve("ink") }),
  );
  const outlineMaterial = ctx.resources.trackMaterial(
    new THREE.MeshBasicMaterial({ color: palette.resolve("ink"), side: THREE.BackSide }),
  );
  const edgeMaterial = ctx.resources.trackMaterial(
    new THREE.LineBasicMaterial({ color: palette.resolve("ink") }),
  );
  const materials = [
    sideMaterial,
    sideMaterial,
    topMaterial,
    bottomMaterial,
    frontMaterial,
    frontMaterial,
  ];
  const mesh = new THREE.Mesh(ctx.resources.unitBox, materials);
  mesh.position.set(at[0], at[1], at[2]);
  mesh.scale.set(size[0], size[1], size[2]);
  markKitBuilt(mesh);
  if (options.ink !== false) {
    const outline = new THREE.Mesh(ctx.resources.unitBox, outlineMaterial);
    outline.scale.setScalar(1.014);
    mesh.add(outline);
  }
  if (options.edges !== false) {
    const edges = new THREE.LineSegments(ctx.resources.edgeGeo, edgeMaterial);
    edges.scale.set(1.003, 1.002, 1.003);
    mesh.add(edges);
  }
  ctx.addObject(mesh, parent);
  const id = ctx.nextId("box");
  const alpha = options.alpha ?? options.opacity ?? 1;
  if (options.visible === false) mesh.visible = false;
  if (alpha < 1) {
    for (const m of [
      topMaterial,
      frontMaterial,
      sideMaterial,
      bottomMaterial,
      outlineMaterial,
      edgeMaterial,
    ]) {
      setMaterialOpacity(m, alpha);
    }
  }
  ctx.registerGeometry(id, "box", mesh, undefined, {
    stackId: stackMeta?.stackId,
    stackIndex: stackMeta?.stackIndex,
    baseColor: () => `#${frontMaterial.color.getHexString()}`,
    isVisible: () => isTreeVisible(mesh) && frontMaterial.opacity > GONE,
  });

  const resolveColor = (color: ColorInput) => palette.resolve(color);
  const localPoint = (x: number, y: number, z: number): Vec3 => {
    mesh.updateMatrixWorld(true);
    const p = new THREE.Vector3(x, y, z).applyMatrix4(mesh.matrixWorld);
    return [p.x, p.y, p.z];
  };
  let visible = true;
  const handle: BoxHandleImpl = {
    object: mesh,
    mesh,
    topMaterial,
    frontMaterial,
    sideMaterial,
    outlineMaterial,
    edgeMaterial,
    setColor(color: ColorInput) {
      applyBands(resolveColor(color), topMaterial, frontMaterial, sideMaterial);
      return handle;
    },
    setOpacity(alpha: number) {
      const clamped = Math.max(0, Math.min(1, alpha));
      for (const m of [
        topMaterial,
        frontMaterial,
        sideMaterial,
        bottomMaterial,
        outlineMaterial,
        edgeMaterial,
      ]) {
        setMaterialOpacity(m, clamped);
      }
      return handle;
    },
    setAlpha(next: number) {
      return handle.setOpacity(next);
    },
    isVisible() {
      return mesh.visible;
    },
    setVisible(next: boolean) {
      visible = next;
      mesh.visible = next;
      return handle;
    },
    setPosition(a: number | Vec3, b?: number, c?: number) {
      const [x, y, z] = resolvePosition(a, b, c);
      mesh.position.set(x, y, z);
      return handle;
    },
    setSize(a: number | [number, number, number], b?: number, c?: number) {
      const [w, h, d] = resolvePosition(a, b, c);
      mesh.scale.set(w, h, d);
      return handle;
    },
    setHeight(h: number) {
      mesh.scale.y = h;
      return handle;
    },
    center(): Vec3 {
      return localPoint(0.5, 0.5, 0.5);
    },
    top(): Vec3 {
      return localPoint(0.5, 1, 0.5);
    },
    edge(side: BoxEdge): Vec3 {
      // Visible faces on the front (+z) side; left/right are the front-face vertical edges.
      if (side === "front") return localPoint(0.5, 0.5, 1);
      if (side === "bottom") return localPoint(0.5, 0, 1);
      if (side === "left") return localPoint(0, 0.5, 1);
      return localPoint(1, 0.5, 1);
    },
  };
  void visible;
  return handle;
}
