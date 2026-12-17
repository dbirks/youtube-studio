// Box/slab primitive: three-band flat shading, ink silhouette and edge lines.
import * as THREE from "three";
import { bandsFor, createPalette } from "../shared/colors.js";
import type { ColorInput, Palette, Vec3 } from "../shared/types.js";
import type { KitContext } from "./context.js";
import type { BoxHandle, BoxOptions } from "./types.js";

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

export function buildBox(
  ctx: KitContext,
  options: BoxOptions,
  parent?: THREE.Object3D,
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
  ctx.registerGeometry(id, "box", mesh);
  if (options.opacity !== undefined && options.opacity < 1) {
    for (const m of [
      topMaterial,
      frontMaterial,
      sideMaterial,
      bottomMaterial,
      outlineMaterial,
      edgeMaterial,
    ]) {
      m.transparent = true;
      m.opacity = options.opacity;
    }
  }

  const resolveColor = (color: ColorInput) => palette.resolve(color);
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
        m.transparent = clamped < 1;
        m.opacity = clamped;
      }
      return handle;
    },
    setVisible(next: boolean) {
      visible = next;
      mesh.visible = next;
      return handle;
    },
    setPosition(x: number, y: number, z: number) {
      mesh.position.set(x, y, z);
      return handle;
    },
    setSize(w: number, h: number, d: number) {
      mesh.scale.set(w, h, d);
      return handle;
    },
    setHeight(h: number) {
      mesh.scale.y = h;
      return handle;
    },
    center(): Vec3 {
      return [
        mesh.position.x + mesh.scale.x / 2,
        mesh.position.y + mesh.scale.y / 2,
        mesh.position.z + mesh.scale.z / 2,
      ];
    },
    top(): Vec3 {
      return [
        mesh.position.x + mesh.scale.x / 2,
        mesh.position.y + mesh.scale.y,
        mesh.position.z + mesh.scale.z / 2,
      ];
    },
  };
  void visible;
  return handle;
}
