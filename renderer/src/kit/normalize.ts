// Guarantee: every plain-colour mesh a scene adds to the kit's scene renders with the kit's
// shading and edges.
//
// Scenes may use three.js directly (k.scene.add / k.add), and a raw
// `new THREE.Mesh(new THREE.BoxGeometry(...), new THREE.MeshBasicMaterial({ color }))` would
// otherwise render as a flat, unshaded, edgeless blob — and, before color-tokens.ts, a palette
// token as pure white. Adding an object walks it and gives every plain-colour, untextured
// MeshBasicMaterial mesh the kit's three-band treatment plus an ink outline and edge lines,
// the same look k.box and k.rows produce.
//
// Deliberately left untouched — the author's explicit choice, and shapes the flat-band rewrite
// cannot honour: lit materials (MeshStandard/Lambert/...), textures, vertex colours, custom
// shaders, morph targets, sprites, points, lines, lights and instanced meshes. Kit-built
// objects are marked and their subtrees are skipped, so handles keep working.
import * as THREE from "three";
import { bandsFor } from "../shared/colors.js";
import type { KitContext } from "./context.js";

const kitBuilt = new WeakSet<THREE.Object3D>();

/** Mark an object the kit built itself; normalization never rewrites a marked subtree. */
export function markKitBuilt(object: THREE.Object3D): void {
  kitBuilt.add(object);
}

const edgesCache = new WeakMap<THREE.BufferGeometry, THREE.EdgesGeometry>();

function isPlainBasicMesh(mesh: THREE.Object3D): mesh is THREE.Mesh {
  if (!(mesh as THREE.Mesh).isMesh || (mesh as THREE.InstancedMesh).isInstancedMesh) return false;
  const material = (mesh as THREE.Mesh).material;
  if (Array.isArray(material) || !material) return false;
  const basic = material as THREE.MeshBasicMaterial;
  if (!basic.isMeshBasicMaterial || basic.map || basic.alphaMap || basic.vertexColors) return false;
  const geometry = (mesh as THREE.Mesh).geometry as THREE.BufferGeometry;
  const morphs = geometry.morphAttributes?.position;
  return !morphs || morphs.length === 0;
}

function shadeRawMesh(ctx: KitContext, mesh: THREE.Mesh): void {
  const material = mesh.material as THREE.MeshBasicMaterial;
  const geometry = mesh.geometry as THREE.BufferGeometry;
  const baseHex = `#${material.color.getHexString()}`;
  const bands = bandsFor(baseHex);
  const ink = ctx.palette.resolve("ink");
  const opacity = material.opacity;
  const transparent = material.transparent;
  const bandMaterial = (hex: string): THREE.MeshBasicMaterial =>
    ctx.resources.trackMaterial(new THREE.MeshBasicMaterial({ color: hex, transparent, opacity }));
  const top = bandMaterial(bands.top);
  const front = bandMaterial(bands.front);
  const side = bandMaterial(bands.side);
  const bottom = bandMaterial(ink);
  // Mark before adding children: the walk must not shade the outline and edges themselves.
  markKitBuilt(mesh);
  const isBox = geometry.type === "BoxGeometry";
  mesh.material = isBox ? [side, side, top, bottom, front, front] : front;
  const outlineMaterial = ctx.resources.trackMaterial(
    new THREE.MeshBasicMaterial({ color: ink, side: THREE.BackSide, transparent, opacity }),
  );
  const outline = new THREE.Mesh(geometry, outlineMaterial);
  outline.scale.setScalar(1.014);
  markKitBuilt(outline);
  mesh.add(outline);
  let edges = edgesCache.get(geometry);
  if (!edges) {
    edges = new THREE.EdgesGeometry(geometry);
    edgesCache.set(geometry, edges);
    ctx.resources.trackGeometry(edges);
  }
  const edgeMaterial = ctx.resources.trackMaterial(
    new THREE.LineBasicMaterial({ color: ink, transparent, opacity }),
  );
  const lines = new THREE.LineSegments(edges, edgeMaterial);
  lines.scale.set(1.003, 1.002, 1.003);
  markKitBuilt(lines);
  mesh.add(lines);
}

/**
 * Normalize one object added to the scene: every plain-colour untextured MeshBasicMaterial
 * mesh in its (unmarked) subtree gets three-band shading, an ink outline and edge lines.
 */
export function normalizeAdded(ctx: KitContext, object: THREE.Object3D): void {
  const stack: THREE.Object3D[] = [object];
  while (stack.length > 0) {
    const node = stack.pop();
    if (!node || kitBuilt.has(node)) continue;
    if (isPlainBasicMesh(node)) shadeRawMesh(ctx, node);
    for (const child of node.children) stack.push(child);
  }
}
