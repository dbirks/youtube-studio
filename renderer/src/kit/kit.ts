// Assemble the scene toolkit: typed scene API plus the runtime used by the harness.
import * as THREE from "three";
import { hashOverlayState } from "../harness/state-hash.js";
import {
  clamp01,
  easeInCubic,
  easeInOutCubic,
  easeOutCubic,
  lerp,
  seededRandom,
  seededRandomKey,
  smoothstep,
} from "../shared/math.js";
import type { Rect, Vec3 } from "../shared/types.js";
import { buildArrow } from "./arrows.js";
import { buildBox } from "./box.js";
import { type CameraFitter, createCameraFitter, objectOf } from "./camera.js";
import { installColorTokenSupport, setActiveColorTokens } from "./color-tokens.js";
import type { ArrowEntry, GeometryEntry, KitContext } from "./context.js";
import { resolveAnchor } from "./drawable.js";
import { buildGround } from "./ground.js";
import { buildCells } from "./instanced-cells.js";
import { normalizeAdded } from "./normalize.js";
import {
  cardPlateHalfPx,
  labelPlateHalfPx,
  type OverlayItem,
  OverlayRegistry,
  type ScreenBasis,
} from "./overlay.js";
import { drawOverlay } from "./overlay-draw.js";
import type { ArrowObstacle, GeometryBlock } from "./overlay-labels.js";
import { estimateWordsSize, syncWordsLayout } from "./overlay-words.js";
import { convexHull, type Point2 } from "./polygon.js";
import { createResources, type Resources } from "./resources.js";
import { buildBars, buildRows, buildTable } from "./shapes.js";
import {
  type CardSize,
  createShots,
  type LabelHint,
  type ShotDirector,
  type ShotPlan,
} from "./shots.js";
import type {
  Anchor,
  ArrowHandle,
  ArrowOptions,
  BarsHandle,
  BarsOptions,
  BoxHandle,
  BoxOptions,
  CardHandle,
  CardOptions,
  CellsHandle,
  CellsOptions,
  FitCameraOptions,
  FitTarget,
  GroundHandle,
  GroundOptions,
  LabelHandle,
  LabelOptions,
  PanelHandle,
  PanelOptions,
  RowsHandle,
  RowsOptions,
  SceneKit,
  SceneKitOptions,
  SceneUpdate,
  ShotOptions,
  ShotShow,
  ShotTarget,
  Showable,
  TableHandle,
  TableOptions,
  TextHandle,
  TextOptions,
  Timed,
  WordsHandle,
  WordsOptions,
} from "./types.js";

export interface KitRuntime {
  setUpdate(update: SceneUpdate): void;
  beginFrame(tMs: number): OverlayItem[] | null;
  applyCamera(): void;
  usesShots(): boolean;
  /** Plan the camera; spends this kit, so the frames come from a fresh one. */
  planShots(): ShotPlan | null;
  useShotPlan(plan: ShotPlan): void;
  /** Fingerprint of overlay registry state, for identical-frame skipping. */
  hashOverlayState(): string;
  drawOverlay(
    ctx: CanvasRenderingContext2D,
    tMs: number,
    captionBounds: Rect[],
  ): {
    items: OverlayItem[];
    geometryBlocks: GeometryBlock[];
    arrowObstacles: ArrowObstacle[];
    groupObjects: GeometryBlock[];
  };
  /** Index of the shot the camera is on at tMs, or null when the scene has no shots. */
  shotIndex(tMs: number): number | null;
  project(p: Vec3): { x: number; y: number };
  currentTime(): number;
  dispose(): void;
}

export interface CreatedKit {
  kit: SceneKit;
  runtime: KitRuntime;
  dispose(): void;
}

function makeContext(options: SceneKitOptions, basis?: () => ScreenBasis | null): KitContext {
  const resources: Resources = createResources(options.palette.resolve("bg"));
  const scene = new THREE.Scene();
  scene.background = null;
  // Scenes may add raw three.js objects through k.scene.add / k.add. Teach the shared three.js
  // Color the palette tokens (an unknown name would otherwise silently render pure white) and
  // shade + edge every plain-colour mesh a scene adds, so no accepted value renders as a flat
  // unshaded blob. Kit-built objects are marked and skipped.
  installColorTokenSupport();
  setActiveColorTokens(options.palette);
  const sceneAdd = scene.add.bind(scene) as (...objects: THREE.Object3D[]) => THREE.Scene;
  scene.add = ((...objects: THREE.Object3D[]): THREE.Scene => {
    for (const object of objects) normalizeAdded(ctx, object);
    return sceneAdd(...objects);
  }) as typeof scene.add;
  let idCounter = 0;
  const geometryEntries: GeometryEntry[] = [];
  const arrowEntries: ArrowEntry[] = [];
  const cameraHooks: ((camera: THREE.OrthographicCamera, allowedWidthPx: number) => void)[] = [];
  const palette = options.palette;
  const overlay = new OverlayRegistry(palette, (prefix) => `${prefix}-${++idCounter}`, basis);
  const nextId = (prefix: string): string => `${prefix}-${++idCounter}`;
  const ctx: KitContext = {
    width: options.width,
    height: options.height,
    fps: options.fps,
    duration_ms: options.duration_ms,
    seed: options.seed,
    palette,
    scene,
    resources,
    markers: options.markers,
    cues: options.cues,
    geometryEntries,
    arrowEntries,
    cameraHooks,
    overlay,
    currentT: 0,
    nextId,
    addObject(object: THREE.Object3D, parent?: THREE.Object3D): void {
      if (parent) parent.add(object);
      else scene.add(object);
    },
    registerGeometry(
      id: string,
      kind: string,
      object: THREE.Object3D,
      bounds?: () => THREE.Box3,
      extra?: Partial<Omit<GeometryEntry, "id" | "kind" | "object" | "bounds">>,
    ): string {
      geometryEntries.push({ id, kind, object, bounds, ...extra });
      return id;
    },
  };
  return ctx;
}

/**
 * Pixels to each side that the camera keeps free for a card or a line of words. The overlay keeps
 * long text inside the picture, wherever its point is. Room for its whole width around that point
 * would push the camera far away from everything else, in every shot.
 */
const WORDS_ROOM = 160;

/** k.lerp over both numbers and points: k.lerp(0, 10, 0.5) and k.lerp([0,0,0], [2,4,6], 0.5). */
function kitLerp(a: number, b: number, t: number): number;
function kitLerp(a: Vec3, b: Vec3, t: number): Vec3;
function kitLerp(a: number | Vec3, b: number | Vec3, t: number): number | Vec3 {
  if (Array.isArray(a) && Array.isArray(b)) {
    return [lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t)];
  }
  return lerp(a as number, b as number, t);
}

export function createKit(options: SceneKitOptions): CreatedKit {
  const ctx = makeContext(options, screenBasis);
  const scene = ctx.scene;
  const camera = new THREE.OrthographicCamera(-4, 4, 4, -4, 0.1, 400);
  /**
   * The camera's screen axes and zoom, so a card/label's pixel plate can become world units
   * for center()/edge() anchors. Called only while building or rendering, never at module load.
   */
  function screenBasis(): ScreenBasis | null {
    if (!camera) return null;
    const right = new THREE.Vector3(1, 0, 0).applyQuaternion(camera.quaternion);
    const up = new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion);
    const viewHeight = (camera.top - camera.bottom) / camera.zoom;
    const pxPerWorld = options.height / Math.max(viewHeight, 1e-6);
    return {
      right: [right.x, right.y, right.z],
      up: [up.x, up.y, up.z],
      pxPerWorld,
    };
  }
  const fitter: CameraFitter = createCameraFitter(camera, options.width, options.height);
  let update: SceneUpdate = () => {};
  let autoFitInstalled = false;
  let director: ShotDirector | null = null;

  function projectPoint(p: Vec3): { x: number; y: number } {
    const v = new THREE.Vector3(p[0], p[1], p[2]).project(camera);
    return {
      x: ((v.x + 1) / 2) * options.width,
      y: ((1 - v.y) / 2) * options.height,
    };
  }

  function unprojectPoint(sx: number, sy: number, baseWorld: Vec3): Vec3 {
    camera.updateMatrixWorld(true);
    const v = new THREE.Vector3(baseWorld[0], baseWorld[1], baseWorld[2]).project(camera);
    const ndcX = (sx / options.width) * 2 - 1;
    const ndcY = 1 - (sy / options.height) * 2;
    const out = new THREE.Vector3(ndcX, ndcY, v.z).unproject(camera);
    return [out.x, out.y, out.z];
  }

  let scratchCtx: CanvasRenderingContext2D | null = null;
  function getMeasureCtx(): CanvasRenderingContext2D | null {
    if (scratchCtx) return scratchCtx;
    if (typeof document === "undefined") return null;
    const canvas = document.createElement("canvas");
    canvas.width = 1;
    canvas.height = 1;
    scratchCtx = canvas.getContext("2d");
    return scratchCtx;
  }

  function entryVisible(entry: GeometryEntry): boolean {
    if (entry.isVisible) return entry.isVisible();
    let cur: THREE.Object3D | null = entry.object;
    while (cur) {
      if (!cur.visible) return false;
      cur = cur.parent;
    }
    return true;
  }

  /** Objects the scene declared as leaving the frame (k.exit). The camera does not hold them
   *  inside the safe area and the cut-at-edge check does not report them. */
  const exiting = new Set<THREE.Object3D>();

  function isExiting(object: THREE.Object3D): boolean {
    let cur: THREE.Object3D | null = object;
    while (cur) {
      if (exiting.has(cur)) return true;
      cur = cur.parent;
    }
    return false;
  }

  /** Whether the object (or a parent) is shown right now. */
  function treeVisible(object: THREE.Object3D): boolean {
    let cur: THREE.Object3D | null = object;
    while (cur) {
      if (!cur.visible) return false;
      cur = cur.parent;
    }
    return true;
  }

  /**
   * Whether the object still renders at all: a thing faded to below GONE has every material
   * hidden, and an invisible object the camera holds in the picture is a camera held on nothing.
   */
  function objectRendered(object: THREE.Object3D): boolean {
    let seenMaterial = false;
    let anyVisible = false;
    object.traverse((child) => {
      const mesh = child as THREE.Mesh;
      const material = mesh.material as THREE.Material | THREE.Material[] | undefined;
      const list = Array.isArray(material) ? material : material ? [material] : [];
      for (const m of list) {
        seenMaterial = true;
        if (m.visible !== false) anyVisible = true;
      }
    });
    return !seenMaterial || anyVisible;
  }

  function projectGeometry(entries: GeometryEntry[]): GeometryBlock[] {
    camera.updateMatrixWorld(true);
    const blocks: GeometryBlock[] = [];
    const tmp = new THREE.Box3();
    const v = new THREE.Vector3();
    const wbox = new THREE.Box3();
    for (const entry of entries) {
      if (!entryVisible(entry)) continue;
      const corners: Point2[] = [];
      entry.object.updateMatrixWorld(true);
      const mesh = entry.object as THREE.Mesh;
      wbox.makeEmpty();
      if (!entry.bounds && mesh.geometry) {
        if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
        const bb = mesh.geometry.boundingBox;
        if (!bb || bb.isEmpty()) continue;
        for (const cx of [bb.min.x, bb.max.x]) {
          for (const cy of [bb.min.y, bb.max.y]) {
            for (const cz of [bb.min.z, bb.max.z]) {
              v.set(cx, cy, cz).applyMatrix4(mesh.matrixWorld);
              wbox.expandByPoint(v);
              const p = projectPoint([v.x, v.y, v.z] as Vec3);
              corners.push([p.x, p.y]);
            }
          }
        }
      } else {
        if (entry.bounds) tmp.copy(entry.bounds());
        else tmp.setFromObject(entry.object);
        if (tmp.isEmpty()) continue;
        wbox.copy(tmp);
        for (const cx of [tmp.min.x, tmp.max.x]) {
          for (const cy of [tmp.min.y, tmp.max.y]) {
            for (const cz of [tmp.min.z, tmp.max.z]) {
              v.set(cx, cy, cz);
              const p = projectPoint([v.x, v.y, v.z] as Vec3);
              corners.push([p.x, p.y]);
            }
          }
        }
      }
      if (corners.length === 0) continue;
      const hull = convexHull(corners);
      let x1 = Infinity;
      let y1 = Infinity;
      let x2 = -Infinity;
      let y2 = -Infinity;
      for (const p of corners) {
        x1 = Math.min(x1, p[0]);
        y1 = Math.min(y1, p[1]);
        x2 = Math.max(x2, p[0]);
        y2 = Math.max(y2, p[1]);
      }
      const center = wbox.getCenter(new THREE.Vector3());
      const size = wbox.getSize(new THREE.Vector3());
      blocks.push({
        id: entry.id,
        kind: entry.kind,
        rect: { x1, y1, x2, y2 },
        poly: hull,
        stackId: entry.stackId,
        stackIndex: entry.stackIndex,
        worldCenter: [center.x, center.y, center.z],
        worldSize: [size.x, size.y, size.z],
        baseColor: entry.baseColor?.(),
        exitsFrame: isExiting(entry.object),
      });
    }
    return blocks;
  }

  /** The geometry label placement avoids and the geometry checks measure against. */
  function geometryBlocks(): GeometryBlock[] {
    return projectGeometry(ctx.geometryEntries.filter((entry) => !entry.layoutOnly));
  }

  /** Whole-object entries (rows, table groups) for the cut-at-edge layout check only. */
  function groupGeometryBlocks(): GeometryBlock[] {
    return projectGeometry(ctx.geometryEntries.filter((entry) => entry.layoutOnly));
  }

  function matchOwnerEntry(anchorWorld: Vec3): GeometryEntry | null {
    const pt = new THREE.Vector3(anchorWorld[0], anchorWorld[1], anchorWorld[2]);
    const local = new THREE.Vector3();
    const inv = new THREE.Matrix4();
    const tmp = new THREE.Box3();
    let best: GeometryEntry | null = null;
    let bestDist = Infinity;
    for (const entry of ctx.geometryEntries) {
      if (!entryVisible(entry)) continue;
      entry.object.updateMatrixWorld(true);
      const mesh = entry.object as THREE.Mesh;
      if (!entry.bounds && mesh.geometry === ctx.resources.unitBox) {
        inv.copy(mesh.matrixWorld).invert();
        local.copy(pt).applyMatrix4(inv);
        if (
          local.x >= -0.03 &&
          local.x <= 1.03 &&
          local.y >= -0.03 &&
          local.y <= 1.03 &&
          local.z >= -0.03 &&
          local.z <= 1.03
        ) {
          const d = local.distanceToSquared(new THREE.Vector3(0.5, 0.5, 0.5));
          if (d < bestDist) {
            bestDist = d;
            best = entry;
          }
        }
      } else {
        if (entry.bounds) tmp.copy(entry.bounds());
        else tmp.setFromObject(entry.object);
        if (tmp.isEmpty()) continue;
        if (tmp.clone().expandByScalar(0.03).containsPoint(pt)) {
          const d = pt.distanceToSquared(tmp.getCenter(new THREE.Vector3()));
          if (d < bestDist) {
            bestDist = d;
            best = entry;
          }
        }
      }
    }
    return best;
  }

  /**
   * The world-space box the camera must keep inside the safe area at all times: every visible
   * object the scene has not declared as leaving the frame, with its arrows. Labels are not
   * world objects: the overlay draws them at a fixed pixel size and keeps them inside the
   * picture by placement, so they follow their object without joining the camera's box.
   * null when there is nothing to hold (every object hidden or declared leaving).
   */
  function containmentBounds(): THREE.Box3 | null {
    const box = new THREE.Box3();
    let has = false;
    const grow = (tmp: THREE.Box3): void => {
      if (tmp.isEmpty()) return;
      if (has) box.union(tmp);
      else box.copy(tmp);
      has = true;
    };
    for (const entry of ctx.geometryEntries) {
      if (!entryVisible(entry) || isExiting(entry.object)) continue;
      if (!objectRendered(entry.object)) continue;
      entry.object.updateMatrixWorld(true);
      const mesh = entry.object as THREE.Mesh;
      if (entry.bounds) {
        grow(entry.bounds());
      } else if (mesh.geometry) {
        if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
        const bb = mesh.geometry.boundingBox;
        if (bb && !bb.isEmpty()) grow(new THREE.Box3().copy(bb).applyMatrix4(mesh.matrixWorld));
      } else {
        const tmp = new THREE.Box3();
        tmp.setFromObject(entry.object);
        grow(tmp);
      }
    }
    for (const entry of ctx.arrowEntries) {
      if (isExiting(entry.object) || !treeVisible(entry.object)) continue;
      if (!objectRendered(entry.object)) continue;
      const tmp = new THREE.Box3();
      let radius = 0;
      for (const seg of entry.worldSegments()) {
        tmp.expandByPoint(new THREE.Vector3(seg.from[0], seg.from[1], seg.from[2]));
        tmp.expandByPoint(new THREE.Vector3(seg.to[0], seg.to[1], seg.to[2]));
        radius = Math.max(radius, seg.radius);
      }
      if (radius > 0) tmp.expandByScalar(radius);
      grow(tmp);
    }
    return has ? box : null;
  }

  function arrowObstacles(): ArrowObstacle[] {
    camera.updateMatrixWorld(true);
    const right = new THREE.Vector3().setFromMatrixColumn(camera.matrixWorld, 0).normalize();
    const obstacles: ArrowObstacle[] = [];
    for (const entry of ctx.arrowEntries) {
      const segments: ArrowObstacle["segments"] = [];
      for (const seg of entry.worldSegments()) {
        const pFrom = projectPoint(seg.from);
        const pTo = projectPoint(seg.to);
        const pRadius = projectPoint([
          seg.from[0] + right.x * seg.radius,
          seg.from[1] + right.y * seg.radius,
          seg.from[2] + right.z * seg.radius,
        ] as Vec3);
        const thickness = 2 * Math.hypot(pRadius.x - pFrom.x, pRadius.y - pFrom.y);
        segments.push({ x1: pFrom.x, y1: pFrom.y, x2: pTo.x, y2: pTo.y, thickness });
      }
      if (segments.length > 0) obstacles.push({ id: entry.id, segments });
    }
    return obstacles;
  }

  function runCameraHooks(): void {
    const allowed = fitter.allowedWidthPx();
    for (const hook of ctx.cameraHooks) hook(camera, allowed);
  }

  function fitAndHook(): void {
    fitter.fit();
    runCameraHooks();
    fitter.refit();
  }

  const lifetimes: { thing: Showable; from: number; until: number }[] = [];

  /** Run the scene for a moment. A thing with lifetimes is there only within one of them. */
  function seek(tMs: number): void {
    ctx.currentT = tMs;
    const there = new Map<Showable, boolean>();
    for (const l of lifetimes) {
      there.set(l.thing, there.get(l.thing) || (tMs >= l.from && tMs < l.until));
    }
    for (const [thing, now] of there) thing.setVisible(now);
    update(tMs);
    for (const [thing, now] of there) if (!now) thing.setVisible(false);
  }

  const frameMs = 1000 / options.fps;
  let played: number | null = null;

  /**
   * Go to a moment the way the finished video gets there: frame by frame. A scene that leaves
   * something as it was ("fade out" only while fading) then looks the same in a preview of a
   * few frames, in a part rendered by another browser, and in the whole video.
   */
  function play(tMs: number): void {
    const from = played === null ? 0 : Math.floor(played / frameMs + 1e-6) + 1;
    const last = Math.ceil(tMs / frameMs - 1e-6);
    for (let f = from; f < last; f++) seek(f * frameMs);
    seek(tMs);
    played = tMs;
  }

  const fitCamera = (targets: ShotShow, opts: FitCameraOptions = {}): void => {
    fitter.setTargets([...fitTargetsOf(targets), containmentTarget], opts);
    fitAndHook();
    autoFitInstalled = true;
  };

  /**
   * Cards, word lines and labels are drawn as screen-facing plates. When a shot or fitCamera
   * shows one, its plate becomes a world-space box so the camera can frame it like any object.
   */
  const REFERENCE_PX_PER_WORLD = 110;
  const plateWorldBox = (center: Vec3, halfW: number, halfH: number): THREE.Box3 => {
    const b = screenBasis();
    const right = new THREE.Vector3(...(b?.right ?? ([1, 0, 0] as [number, number, number])));
    const up = new THREE.Vector3(...(b?.up ?? ([0, 1, 0] as [number, number, number])));
    const box = new THREE.Box3();
    const p = new THREE.Vector3();
    for (const su of [-1, 1]) {
      for (const sv of [-1, 1]) {
        p.set(center[0], center[1], center[2]);
        p.addScaledVector(right, su * halfW);
        p.addScaledVector(up, sv * halfH);
        box.expandByPoint(p);
      }
    }
    return box;
  };

  /**
   * Turn a shot's show-list into what the camera understands: handles become their objects,
   * cards/word lines/labels become plate boxes, and screen-fixed text and panels drop out
   * (they already fill their part of the screen by construction).
   */
  const fitTargetsOf = (targets: ShotShow): FitTarget[] => {
    const out: FitTarget[] = [];
    const push = (item: ShotShow): void => {
      if (Array.isArray(item)) {
        for (const sub of item) push(sub);
        return;
      }
      const card = ctx.overlay.cardRecord(item);
      if (card) {
        out.push({
          bounds: () => {
            const at = resolveAnchor(card.at);
            const { halfW, halfH } = cardPlateHalfPx(card);
            return plateWorldBox(
              at,
              halfW / REFERENCE_PX_PER_WORLD,
              halfH / REFERENCE_PX_PER_WORLD,
            );
          },
        });
        return;
      }
      const words = ctx.overlay.wordsRecord(item);
      if (words) {
        out.push({
          bounds: () => {
            const at = resolveAnchor(words.at);
            const { halfW, halfH } = estimateWordsSize(words);
            return plateWorldBox(
              at,
              halfW / REFERENCE_PX_PER_WORLD,
              halfH / REFERENCE_PX_PER_WORLD,
            );
          },
        });
        return;
      }
      const label = ctx.overlay.labelRecord(item);
      if (label) {
        out.push({
          bounds: () => {
            const at = resolveAnchor(label.at);
            const { halfW, halfH } = labelPlateHalfPx(label);
            return plateWorldBox(
              at,
              halfW / REFERENCE_PX_PER_WORLD,
              halfH / REFERENCE_PX_PER_WORLD,
            );
          },
        });
        return;
      }
      if (ctx.overlay.textRecord(item) || ctx.overlay.panelRecord(item)) return;
      out.push(item as FitTarget);
    };
    push(targets);
    return out;
  };

  /**
   * What the camera holds in frame besides the targets of the shot or fitCamera: everything
   * visible that the scene has not declared as leaving (containmentBounds). An empty box when
   * there is nothing to hold, which the fitter skips.
   */
  const containmentTarget: FitTarget = {
    bounds: () => containmentBounds() ?? new THREE.Box3(),
  };

  const labelHintFor = (target: ShotTarget): LabelHint | null => {
    const rec = ctx.overlay.labelRecord(target);
    if (!rec?.visible || rec.alpha <= 0.01) return null;
    const at = resolveAnchor(rec.at);
    return {
      width: rec.text.length * rec.size * 0.61,
      height: rec.size * 0.9,
      at,
      prefer: rec.prefer,
    };
  };

  const screenFixed = (target: ShotTarget): boolean =>
    Boolean(ctx.overlay.textRecord(target) || ctx.overlay.panelRecord(target));

  // Glyphs of IBM Plex Sans 600 are about 0.58 em wide; the plate adds 1 em around them.
  function cardSize(target: CardHandle | WordsHandle): CardSize | null {
    const record = ctx.overlay.cardRecord(target);
    if (record) {
      const lines = (record.text || "0000000000").split("\n");
      const longest = Math.max(...lines.map((line) => line.length));
      return {
        visible: record.visible && record.alpha > 0.05 && record.text.length > 0,
        alpha: record.alpha,
        at: resolveAnchor(record.at),
        halfW: Math.min((record.size * (longest * 0.58 + 1)) / 2, WORDS_ROOM),
        halfH: (record.size * (lines.length * 1.22 + 0.5)) / 2,
      };
    }
    const wrec = ctx.overlay.wordsRecord(target);
    if (!wrec) return null;
    const { halfW, halfH } = estimateWordsSize(wrec);
    return {
      visible: wrec.visible && wrec.alpha > 0.05 && wrec.tiles.length > 0,
      alpha: wrec.alpha,
      at: resolveAnchor(wrec.at),
      halfW: Math.min(halfW, WORDS_ROOM),
      halfH,
    };
  }

  function labelHintsFor(targets: FitTarget[]): LabelHint[] {
    const targetObjects = new Set<THREE.Object3D>();
    const addTarget = (t: FitTarget) => {
      if (Array.isArray(t)) {
        for (const item of t) addTarget(item);
        return;
      }
      const obj = (t as THREE.Object3D).isObject3D
        ? (t as THREE.Object3D)
        : ((t as { object?: THREE.Object3D; mesh?: THREE.Object3D; group?: THREE.Object3D })
            .object ??
          (t as { mesh?: THREE.Object3D }).mesh ??
          (t as { group?: THREE.Object3D }).group);
      if (obj) obj.traverse((child) => targetObjects.add(child));
    };
    for (const t of targets) addTarget(t);
    const rightVec = new THREE.Vector3(Math.cos(Math.PI / 4), 0, -Math.sin(Math.PI / 4));
    const stackBounds = new Map<string, { uMin: number; uMax: number }>();
    const box = new THREE.Box3();
    const corner = new THREE.Vector3();
    for (const entry of ctx.geometryEntries) {
      if (!entry.stackId || !entryVisible(entry) || !targetObjects.has(entry.object)) continue;
      entry.object.updateMatrixWorld(true);
      box.setFromObject(entry.object);
      let sb = stackBounds.get(entry.stackId);
      if (!sb) {
        sb = { uMin: Infinity, uMax: -Infinity };
        stackBounds.set(entry.stackId, sb);
      }
      for (const x of [box.min.x, box.max.x])
        for (const y of [box.min.y, box.max.y])
          for (const z of [box.min.z, box.max.z]) {
            const u = corner.set(x, y, z).dot(rightVec);
            sb.uMin = Math.min(sb.uMin, u);
            sb.uMax = Math.max(sb.uMax, u);
          }
    }
    const hints: LabelHint[] = [];
    for (const rec of ctx.overlay.labels) {
      if (!rec.visible || rec.alpha <= 0.01 || rec.locked || rec.offset !== null) continue;
      const at = resolveAnchor(rec.at);
      const owner = matchOwnerEntry(at);
      if (!owner || !targetObjects.has(owner.object)) continue;
      const sb = owner.stackId ? stackBounds.get(owner.stackId) : undefined;
      hints.push({
        width: rec.text.length * rec.size * 0.61,
        height: rec.size * 0.9,
        at,
        uMin: sb?.uMin,
        uMax: sb?.uMax,
        prefer: rec.prefer,
        stackId: owner.stackId,
      });
    }
    return hints;
  }

  function applyCamera(): void {
    if (director) {
      ctx.overlay.cardScale = director.apply(ctx.currentT);
      return;
    }
    if (!autoFitInstalled) {
      autoFitInstalled = true;
      fitter.setTargets(containmentTarget, { dynamic: true });
      fitAndHook();
      return;
    }
    if (fitter.isDynamic()) fitAndHook();
  }

  const kit: SceneKit = {
    width: options.width,
    height: options.height,
    fps: options.fps,
    duration_ms: options.duration_ms,
    seed: options.seed,
    palette: options.palette,
    scene,
    camera,
    box(boxOptions: BoxOptions): BoxHandle {
      return buildBox(ctx, boxOptions);
    },
    slab(slabOptions: BoxOptions): BoxHandle {
      return buildBox(ctx, slabOptions);
    },
    rows(rowsOptions: RowsOptions): RowsHandle {
      return buildRows(ctx, rowsOptions);
    },
    table(tableOptions: TableOptions): TableHandle {
      return buildTable(ctx, tableOptions);
    },
    cells(cellsOptions: CellsOptions): CellsHandle {
      return buildCells(ctx, cellsOptions);
    },
    dottedGround(groundOptions?: GroundOptions): GroundHandle {
      return buildGround(ctx, groundOptions);
    },
    arrow(from: Anchor, to: Anchor, arrowOptions?: ArrowOptions): ArrowHandle {
      return buildArrow(ctx, [from, to], arrowOptions);
    },
    connector(points: Anchor[], arrowOptions?: ArrowOptions): ArrowHandle {
      return buildArrow(ctx, points, arrowOptions, "k.connector");
    },
    label(labelOptions: LabelOptions): LabelHandle {
      return ctx.overlay.addLabel(labelOptions);
    },
    card(cardOptions: CardOptions): CardHandle {
      return ctx.overlay.addCard(cardOptions);
    },
    words(wordsOptions: WordsOptions): WordsHandle {
      return ctx.overlay.addWords(wordsOptions);
    },
    text(textOptions: TextOptions): TextHandle {
      return ctx.overlay.addText(textOptions);
    },
    panel(panelOptions: PanelOptions): PanelHandle {
      return ctx.overlay.addPanel(panelOptions);
    },
    bars(barsOptions: BarsOptions): BarsHandle {
      return buildBars(ctx, barsOptions);
    },
    fitCamera,
    during(from: number, until: number | null, ...things: Timed[]): void {
      const timed: Showable[] = [];
      const push = (item: Timed): void => {
        if (Array.isArray(item)) {
          for (const sub of item) push(sub);
          return;
        }
        const showable = item as Showable;
        if (typeof showable.setVisible === "function") {
          timed.push(showable);
          return;
        }
        const object = item as THREE.Object3D;
        if (object?.isObject3D) {
          timed.push({
            setVisible: (visible: boolean) => {
              object.visible = visible;
            },
          });
          return;
        }
        throw new Error(
          "k.during expects handles, three.js objects, or arrays of them; write: k.during(1000, null, box, label)",
        );
      };
      for (const thing of things) push(thing);
      const untilMs = until ?? Number.POSITIVE_INFINITY;
      for (const thing of timed) lifetimes.push({ thing, from, until: untilMs });
    },
    exit(...things: Timed[]): void {
      const push = (item: Timed): void => {
        if (Array.isArray(item)) {
          for (const sub of item) push(sub);
          return;
        }
        const object = objectOf(item);
        if (!object) {
          throw new Error(
            "k.exit expects geometry handles (box, rows, table, cells, arrows) or three.js " +
              "objects, or arrays of them; cards, words, labels and screen text are already " +
              "kept inside the picture; write: k.exit(box)",
          );
        }
        exiting.add(object);
      };
      for (const thing of things) push(thing);
    },
    shots(shots: ShotOptions[]): void {
      director = createShots(
        shots,
        camera,
        options.width,
        options.height,
        options.duration_ms,
        play,
        cardSize,
        labelHintsFor,
        labelHintFor,
        screenFixed,
        containmentBounds,
      );
    },
    add(object: THREE.Object3D, addOptions?: { geometry?: boolean }): THREE.Object3D {
      ctx.addObject(object);
      if (addOptions?.geometry !== false) {
        ctx.registerGeometry(ctx.nextId("object"), "object", object);
      }
      return object;
    },
    marker(name: string): number {
      if (!(name in ctx.markers)) {
        const available = Object.keys(ctx.markers);
        const example =
          available.length > 0 ? `k.marker("${available[0]}")` : "(the job defines no markers)";
        throw new Error(
          `unknown marker "${name}"; available: ${available.join(", ") || "(none)"}; ` +
            `write: ${example} (marker names come from job.json "markers")`,
        );
      }
      return ctx.markers[name];
    },
    between(a: number, b: number, tMs?: number): number {
      const t = tMs ?? ctx.currentT;
      if (a === b) return t >= b ? 1 : 0;
      return clamp01((t - a) / (b - a));
    },
    ease(t: number): number {
      return easeInOutCubic(t);
    },
    easeIn(t: number): number {
      return easeInCubic(t);
    },
    easeOut(t: number): number {
      return easeOutCubic(t);
    },
    smoothstep(edge0: number, edge1: number, x: number): number {
      return smoothstep(edge0, edge1, x);
    },
    clamp01(t: number): number {
      return clamp01(t);
    },
    lerp: kitLerp,
    random(index: number = 0): number {
      return seededRandom(ctx.seed, index);
    },
    randomKey(key: string): number {
      return seededRandomKey(ctx.seed, key);
    },
  };

  const runtime: KitRuntime = {
    setUpdate(next: SceneUpdate): void {
      update = next;
    },
    beginFrame(tMs: number): OverlayItem[] | null {
      play(tMs);
      applyCamera();
      const mctx = getMeasureCtx();
      if (mctx && ctx.overlay.words.length > 0) {
        camera.updateMatrixWorld(true);
        syncWordsLayout(mctx, ctx.overlay, projectPoint, unprojectPoint, ctx.palette);
      }
      for (const entry of ctx.arrowEntries) entry.sync?.();
      return null;
    },
    applyCamera,
    usesShots: () => director !== null,
    shotIndex(tMs: number): number | null {
      return director?.shotIndexAt(tMs) ?? null;
    },
    planShots: () => director?.plan() ?? null,
    useShotPlan: (plan) => {
      director?.use(plan);
      if (plan) ctx.overlay.stackSides = plan.stackSides;
    },
    project(p: Vec3): { x: number; y: number } {
      return projectPoint(p);
    },
    currentTime(): number {
      return ctx.currentT;
    },
    hashOverlayState(): string {
      return hashOverlayState(ctx.overlay, (p) => projectPoint(p));
    },
    drawOverlay(
      ctx2d: CanvasRenderingContext2D,
      _tMs: number,
      captionBounds: Rect[],
    ): {
      items: OverlayItem[];
      geometryBlocks: GeometryBlock[];
      arrowObstacles: ArrowObstacle[];
      groupObjects: GeometryBlock[];
    } {
      camera.updateMatrixWorld(true);
      const blocks = geometryBlocks();
      const arrows = arrowObstacles();
      const ownerIds = new Map<string, string>();
      for (const rec of ctx.overlay.labels) {
        if (!rec.visible || rec.alpha <= 0.01) continue;
        const at = resolveAnchor(rec.at);
        const owner = matchOwnerEntry(at);
        if (owner) ownerIds.set(rec.id, owner.id);
      }
      const result = drawOverlay(
        ctx2d,
        ctx.overlay,
        blocks,
        arrows,
        captionBounds,
        projectPoint,
        ctx.palette,
        ownerIds,
        unprojectPoint,
      );
      return {
        items: result.items,
        geometryBlocks: blocks,
        arrowObstacles: arrows,
        groupObjects: groupGeometryBlocks(),
      };
    },
    dispose(): void {
      ctx.resources.dispose();
    },
  };

  return {
    kit,
    runtime,
    dispose(): void {
      runtime.dispose();
    },
  };
}
