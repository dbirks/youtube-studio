// Deterministic state fingerprints used to skip re-rendering frames whose picture
// cannot change: a hash over the whole Three.js scene graph + camera, over the
// overlay registry state and over the caption layout. If all three match the
// previous frame, the composited pixels are identical to the previous frame's,
// so the worker can reuse the previous frame's bytes instead of drawing, encoding
// and transferring a new picture. Hashes are only compared within one page
// session; a collision would mean two different states hashing equal, which is
// ~2^-64 per pair for this 64-bit FNV construction.
import * as THREE from "three";
import type { OverlayRegistry } from "../kit/overlay.js";
import type { CaptionItem } from "../shared/captions.js";

const F64 = new Float64Array(1);
const U32 = new Uint32Array(F64.buffer);
/** Hashed separately in hashObject. */
const OBJECT3D_KEYS = new Set(Object.keys(new THREE.Object3D()));

export class Fnv64 {
  private h1 = 0x811c9dc5;
  private h2 = 0x01000193;

  f64(value: number): void {
    F64[0] = value;
    this.h1 = Math.imul(this.h1 ^ U32[0], 0x01000193);
    this.h1 = Math.imul(this.h1 ^ U32[1], 0x01000193);
    this.h2 = Math.imul(this.h2 ^ U32[0], 0x811c9dc5);
    this.h2 = Math.imul(this.h2 ^ U32[1], 0x811c9dc5);
  }

  i32(value: number): void {
    this.h1 = Math.imul(this.h1 ^ (value | 0), 0x01000193);
    this.h2 = Math.imul(this.h2 ^ (value | 0), 0x811c9dc5);
  }

  boolean(value: boolean): void {
    this.i32(value ? 1 : 0);
  }

  str(value: string): void {
    this.i32(value.length);
    for (let i = 0; i < value.length; i++) {
      const c = value.charCodeAt(i);
      this.h1 = Math.imul(this.h1 ^ c, 0x01000193);
      this.h2 = Math.imul(this.h2 ^ (c + 0x9e3779b9), 0x811c9dc5);
    }
  }

  done(): string {
    return (
      `00000000${(this.h1 >>> 0).toString(16)}`.slice(-8) +
      `00000000${(this.h2 >>> 0).toString(16)}`.slice(-8)
    );
  }
}

type AnyMat = THREE.Material & Record<string, unknown>;

function hashColor(h: Fnv64, color: { r: number; g: number; b: number } | undefined): void {
  if (!color) {
    h.i32(-1);
    return;
  }
  h.f64(color.r);
  h.f64(color.g);
  h.f64(color.b);
}

function hashAttribute(h: Fnv64, attribute: unknown): void {
  const attr = attribute as
    | { version?: number; count?: number; itemSize?: number }
    | null
    | undefined;
  if (!attr || typeof attr.version !== "number") {
    h.i32(-3);
    return;
  }
  h.i32(attr.version);
  h.i32(attr.count ?? 0);
  h.i32(attr.itemSize ?? 0);
}

function hashTexture(h: Fnv64, texture: unknown): void {
  const t = texture as { id?: number; version?: number } | null | undefined;
  if (!t || typeof t.id !== "number") {
    h.i32(0);
    return;
  }
  h.i32(t.id);
  h.i32(t.version ?? 0);
  const placed = t as Partial<THREE.Texture>;
  for (const pair of [placed.offset, placed.repeat, placed.center]) {
    h.f64(pair?.x ?? 0);
    h.f64(pair?.y ?? 0);
  }
  h.f64(placed.rotation ?? 0);
  if (placed.matrixAutoUpdate === false) for (const e of placed.matrix?.elements ?? []) h.f64(e);
}

/**
 * Hash every own property of a material or light. Scenes may use plain three.js, so a
 * hand-picked list would freeze the picture whenever it misses a property.
 */
function hashOwnProperties(h: Fnv64, object: object, except?: Set<string>): void {
  const record = object as Record<string, unknown>;
  for (const key of Object.keys(record)) {
    if (except?.has(key) || key === "userData") continue;
    const value = record[key];
    if (typeof value === "function") continue;
    h.str(key);
    if (value !== null && typeof value === "object" && (value as THREE.Object3D).isObject3D) {
      // A light's target need not be in the scene graph.
      for (const e of (value as THREE.Object3D).matrixWorld.elements) h.f64(e);
    } else hashUniformValue(h, value, 0);
  }
}

let drawCallbacks = 0;

/** A draw callback can change anything after the hash, so such a frame is never skipped. */
function hashDrawCallbacks(h: Fnv64, object: object): void {
  for (const key of ["onBeforeRender", "onAfterRender", "onBeforeCompile"]) {
    if (Object.hasOwn(object, key)) h.i32(++drawCallbacks);
  }
}

function hashUniformValue(h: Fnv64, value: unknown, depth: number): void {
  if (value === null || value === undefined) {
    h.i32(0);
    return;
  }
  const t = typeof value;
  if (t === "number") {
    h.i32(1);
    h.f64(value as number);
    return;
  }
  if (t === "boolean") {
    h.i32(2);
    h.boolean(value as boolean);
    return;
  }
  if (t === "string") {
    h.i32(3);
    h.str(value as string);
    return;
  }
  const obj = value as Record<string, unknown>;
  if (obj.isColor) {
    h.i32(4);
    hashColor(h, obj as unknown as { r: number; g: number; b: number });
    return;
  }
  if (depth >= 6) {
    h.i32(9);
    return;
  }
  if (ArrayBuffer.isView(obj)) {
    h.i32(5);
    const view = obj as unknown as ArrayLike<number>;
    h.i32(view.length);
    for (let i = 0; i < view.length; i++) h.f64(view[i]);
    return;
  }
  if (Array.isArray(obj)) {
    h.i32(6);
    h.i32(obj.length);
    for (const item of obj) hashUniformValue(h, item, depth + 1);
    return;
  }
  if (
    typeof obj.isVector2 === "boolean" ||
    typeof obj.isVector3 === "boolean" ||
    typeof obj.isVector4 === "boolean"
  ) {
    h.i32(7);
    const v = obj as { x?: number; y?: number; z?: number; w?: number };
    h.f64(v.x ?? 0);
    h.f64(v.y ?? 0);
    h.f64(v.z ?? 0);
    h.f64(v.w ?? 0);
    return;
  }
  if (typeof obj.isMatrix3 === "boolean" || typeof obj.isMatrix4 === "boolean") {
    h.i32(8);
    const m = obj as { elements?: number[] };
    const els = m.elements ?? [];
    for (const e of els) h.f64(e);
    return;
  }
  if (obj.isTexture) {
    h.i32(10);
    hashTexture(h, value);
    return;
  }
  // Anything else by its own values: shader uniforms ({ name: { value } }), Euler, Quaternion.
  h.i32(11);
  for (const key of Object.keys(obj)) {
    if (typeof obj[key] === "function") continue;
    h.str(key);
    hashUniformValue(h, obj[key], depth + 1);
  }
}

function hashMaterial(h: Fnv64, material: AnyMat): void {
  h.str(material.type);
  h.i32(material.version ?? 0);
  hashOwnProperties(h, material);
  hashDrawCallbacks(h, material);
}

function hashGeometry(h: Fnv64, geometry: THREE.BufferGeometry | undefined): void {
  if (!geometry) {
    h.i32(0);
    return;
  }
  h.i32(geometry.id);
  const attributes = geometry.attributes as Record<string, THREE.BufferAttribute> | undefined;
  if (attributes) {
    const names = Object.keys(attributes).sort();
    h.i32(names.length);
    for (const name of names) {
      const attr = attributes[name];
      h.str(name);
      h.i32(attr.version);
      h.i32(attr.count);
      h.i32(attr.itemSize);
    }
  }
  h.i32(geometry.drawRange?.start ?? 0);
  h.i32(geometry.drawRange?.count ?? 0);
  const groups = geometry.groups ?? [];
  h.i32(groups.length);
  for (const g of groups) {
    h.i32(g.start);
    h.i32(g.count);
  }
}

function hashObject(h: Fnv64, object: THREE.Object3D): void {
  const o = object as THREE.Object3D & Record<string, unknown>;
  h.str(o.uuid);
  h.str(o.type);
  h.boolean(o.visible);
  h.i32(o.renderOrder);
  h.i32(o.layers.mask);
  h.boolean(o.matrixAutoUpdate);
  h.boolean(o.frustumCulled);
  const elements = o.matrix.elements;
  for (let i = 0; i < 16; i++) h.f64(elements[i]);
  hashDrawCallbacks(h, o);
  if (o.isLight) hashOwnProperties(h, o, OBJECT3D_KEYS);
  if (typeof o.isSprite === "boolean" && o.isSprite) {
    const sprite = o as unknown as THREE.Sprite;
    h.f64(sprite.center.x);
    h.f64(sprite.center.y);
  }
  const meshLike =
    typeof o.isMesh === "boolean" ||
    typeof o.isPoints === "boolean" ||
    typeof o.isLine === "boolean" ||
    typeof o.isSprite === "boolean" ||
    typeof o.isInstancedMesh === "boolean";
  if (meshLike) {
    hashGeometry(h, o.geometry as THREE.BufferGeometry | undefined);
    const material = o.material as THREE.Material | THREE.Material[] | undefined;
    if (Array.isArray(material)) {
      h.i32(material.length);
      for (const m of material) hashMaterial(h, m as AnyMat);
    } else if (material) {
      h.i32(-1);
      hashMaterial(h, material as AnyMat);
    } else {
      h.i32(-2);
    }
    for (const influence of (o as unknown as THREE.Mesh).morphTargetInfluences ?? []) {
      h.f64(influence);
    }
    const instanced = o as unknown as THREE.InstancedMesh;
    if (typeof o.isInstancedMesh === "boolean" && o.isInstancedMesh) {
      h.i32(instanced.count);
      hashAttribute(h, instanced.instanceMatrix);
      hashAttribute(h, instanced.instanceColor);
    }
  }
}

/** Hash of everything in the scene graph and camera that can affect rendered pixels. */
export function hashSceneState(scene: THREE.Scene, camera: THREE.Camera): string {
  const h = new Fnv64();
  scene.updateMatrixWorld(true);
  camera.updateMatrixWorld(true);
  h.str(scene.type);
  const sceneFlags = scene as unknown as { autoUpdate?: boolean; matrixWorldAutoUpdate?: boolean };
  h.boolean(sceneFlags.autoUpdate !== false);
  h.boolean(sceneFlags.matrixWorldAutoUpdate !== false);
  const background = scene.background as unknown as {
    id?: number;
    version?: number;
    r?: number;
  } | null;
  if (!background) h.i32(0);
  else if (typeof background.r === "number") {
    h.i32(1);
    h.f64(background.r);
    h.f64((background as unknown as { g: number }).g);
    h.f64((background as unknown as { b: number }).b);
  } else {
    h.i32(2);
    hashTexture(h, background);
  }
  hashTexture(h, scene.environment);
  const fog = scene.fog;
  if (!fog) h.i32(0);
  else {
    const f = fog as unknown as {
      isFogExp2?: boolean;
      color?: { r: number; g: number; b: number };
      near?: number;
      far?: number;
      density?: number;
    };
    h.i32(f.isFogExp2 ? 2 : 1);
    hashColor(h, f.color);
    h.f64(f.isFogExp2 ? (f.density ?? 0) : (f.near ?? 0));
    if (!f.isFogExp2) h.f64(f.far ?? 0);
  }
  h.i32(scene.overrideMaterial ? (scene.overrideMaterial as THREE.Material).id : 0);
  scene.traverse((object) => hashObject(h, object));
  const cam = camera as unknown as Record<string, unknown>;
  h.str(camera.type);
  h.i32((camera as THREE.OrthographicCamera).isOrthographicCamera ? 1 : 2);
  const proj = (camera as THREE.Camera).projectionMatrix.elements;
  for (let i = 0; i < 16; i++) h.f64(proj[i]);
  const world = (camera as THREE.Camera).matrixWorld.elements;
  for (let i = 0; i < 16; i++) h.f64(world[i]);
  h.i32((camera as THREE.Camera).layers.mask);
  h.boolean(!!cam.matrixAutoUpdate);
  h.f64((camera as THREE.OrthographicCamera).zoom ?? 1);
  return h.done();
}

/** Hash of overlay registry state (labels/texts/panels/cards), including evaluated anchors. */
export function hashOverlayState(
  registry: OverlayRegistry,
  project: (p: [number, number, number]) => { x: number; y: number },
): string {
  const h = new Fnv64();
  for (const rec of registry.labels) {
    h.str(rec.id);
    h.str(rec.text);
    h.f64(rec.size);
    h.str(rec.color);
    h.str(rec.font);
    h.i32(rec.weight);
    h.boolean(rec.leader);
    h.boolean(rec.locked);
    h.f64(rec.alpha);
    h.boolean(rec.visible);
    h.str(rec.prefer);
    if (rec.offset) {
      h.f64(rec.offset[0]);
      h.f64(rec.offset[1]);
    } else h.i32(-1);
    const anchor = typeof rec.at === "function" ? rec.at() : rec.at;
    h.f64(anchor[0]);
    h.f64(anchor[1]);
    h.f64(anchor[2]);
    const screen = project([anchor[0], anchor[1], anchor[2]]);
    h.f64(screen.x);
    h.f64(screen.y);
  }
  for (const rec of registry.texts) {
    h.str(rec.id);
    h.str(rec.text);
    h.f64(rec.at[0]);
    h.f64(rec.at[1]);
    h.f64(rec.size);
    h.str(rec.color);
    h.str(rec.font);
    h.i32(rec.weight);
    h.str(rec.align);
    h.f64(rec.alpha);
    h.boolean(rec.visible);
  }
  for (const rec of registry.panels) {
    h.str(rec.id);
    h.f64(rec.at[0]);
    h.f64(rec.at[1]);
    h.f64(rec.width);
    h.i32(rec.lines.length);
    for (const line of rec.lines) h.str(line);
    h.str(rec.title ?? "");
    h.boolean(rec.title !== undefined);
    h.f64(rec.size);
    h.str(rec.color);
    h.str(rec.bg);
    h.str(rec.border);
    h.f64(rec.padding);
    h.boolean(rec.lineNumbers);
    h.i32(rec.highlightLine ?? -1);
    h.f64(rec.alpha);
    h.boolean(rec.visible);
  }
  for (const rec of registry.cards) {
    h.str(rec.id);
    h.str(rec.text);
    h.f64(rec.size);
    h.str(rec.color);
    h.str(rec.bg);
    h.str(rec.border);
    h.str(rec.font);
    h.f64(rec.alpha);
    h.boolean(rec.visible);
    const at = typeof rec.at === "function" ? rec.at() : rec.at;
    const screen = project([at[0], at[1], at[2]]);
    h.f64(screen.x);
    h.f64(screen.y);
  }
  h.f64(registry.cardScale);
  for (const rec of registry.words) {
    h.str(rec.id);
    h.i32(rec.tiles.length);
    for (const tile of rec.tiles) h.str(tile);
    h.f64(rec.size);
    h.str(rec.color);
    h.str(rec.bg);
    h.str(rec.border);
    h.str(rec.font);
    h.f64(rec.alpha);
    h.boolean(rec.visible);
    h.f64(rec.gap);
    const styleIndices = [...rec.tileStyles.keys()].sort((a, b) => a - b);
    h.i32(styleIndices.length);
    for (const idx of styleIndices) {
      const s = rec.tileStyles.get(idx);
      h.i32(idx);
      h.str(s?.bg ?? "");
      h.str(s?.color ?? "");
      h.str(s?.markBg ?? "");
      h.str(s?.markColor ?? "");
      h.f64(s?.alpha ?? 1);
    }
    const at = typeof rec.at === "function" ? rec.at() : rec.at;
    const screen = project([at[0], at[1], at[2]]);
    h.f64(screen.x);
    h.f64(screen.y);
  }
  return h.done();
}

/** Hash of the caption layout result (text, wrapping, alpha, bounds). */
export function hashCaptions(items: CaptionItem[]): string {
  const h = new Fnv64();
  h.i32(items.length);
  for (const item of items) {
    h.str(item.id);
    h.str(item.text);
    h.i32(item.lines.length);
    for (const line of item.lines) h.str(line);
    h.f64(item.bounds.x1);
    h.f64(item.bounds.y1);
    h.f64(item.bounds.x2);
    h.f64(item.bounds.y2);
    h.f64(item.fontSize);
    h.str(item.color);
    h.f64(item.alpha);
    h.f64(item.lineHeight);
  }
  return h.done();
}
