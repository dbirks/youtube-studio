// Camera shots: from a moment on, show these things. Each shot is measured once, with the scene
// as it stands when the camera arrives; between two shots the camera glides. The view is a pure
// function of time, so frames can be drawn in any order and by several browsers.
import * as THREE from "three";
import { clamp, easeInOutCubic } from "../shared/math.js";
import type { Vec3 } from "../shared/types.js";
import { boundsOf } from "./camera.js";
import type {
  CardHandle,
  FitTarget,
  ShotOptions,
  ShotShow,
  ShotTarget,
  WordsHandle,
} from "./types.js";

const AZIMUTH = Math.PI / 4;
const ELEVATION = (35.264 * Math.PI) / 180;
/** The picture stays between the top margin and the captions. */
const FRAME = { x1: 90, y1: 130, x2: 990, y2: 1250 };
/** A close shot enlarges at most this much against the widest one. */
const MAX_CLOSE = 2.6;
const MAX_CARD_SCALE = 2.2;

const DIR = new THREE.Vector3(
  Math.sin(AZIMUTH) * Math.cos(ELEVATION),
  Math.sin(ELEVATION),
  Math.cos(AZIMUTH) * Math.cos(ELEVATION),
);
const RIGHT = new THREE.Vector3(Math.cos(AZIMUTH), 0, -Math.sin(AZIMUTH));
const UP = new THREE.Vector3().crossVectors(DIR, RIGHT).normalize();

/** How often a shot is looked at while it is measured. */
const SAMPLES = 12;
const EMPTY = { u1: Infinity, u2: -Infinity, v1: Infinity, v2: -Infinity };

interface View {
  u: number;
  v: number;
  /** Pixels per world unit. */
  scale: number;
}
interface Extent {
  u1: number;
  u2: number;
  v1: number;
  v2: number;
}
export interface CardSize {
  visible: boolean;
  /** Set while a shot is measured: how far it has faded in. */
  alpha: number;
  at: Vec3;
  halfW: number;
  halfH: number;
}

interface MeasuredCard extends CardSize {
  target: ShotTarget;
}

export interface LabelHint {
  width: number;
  height: number;
  at: Vec3;
  uMin?: number;
  uMax?: number;
  prefer: "auto" | "above" | "below" | "left" | "right";
  stackId?: string;
}

/** What a shot needs to be shown; worked out once, on a copy of the scene. */
export interface ShotPlan {
  views: View[];
  widest: number;
  stackSides: Record<string, "left" | "right">;
}

export interface ShotDirector {
  /** Run the scene through to see where things are. Leaves it as it stands at the end. */
  plan(): ShotPlan;
  use(plan: ShotPlan): void;
  /** Place the camera for this moment; returns how much larger cards are drawn. */
  apply(tMs: number): number;
  /** Index of the shot the camera is on at tMs: the last one whose moment has arrived. */
  shotIndexAt(tMs: number): number;
}

export function createShots(
  shots: ShotOptions[],
  camera: THREE.OrthographicCamera,
  width: number,
  height: number,
  durationMs: number,
  seek: (tMs: number) => void,
  cardSize: (card: CardHandle | WordsHandle) => CardSize | null,
  labelHintsFor?: (targets: FitTarget[]) => LabelHint[],
  labelHintFor?: (target: ShotTarget) => LabelHint | null,
  screenFixed?: (target: ShotTarget) => boolean,
  /** The world box every visible object (with its labels) must stay inside, or null. */
  containment?: () => THREE.Box3 | null,
): ShotDirector {
  if (shots.length === 0)
    throw new Error("k.shots needs at least one shot: k.shots([{ at: 0, show: [box] }])");
  const order = [...shots].sort((a, b) => a.at - b.at);

  function measure(shot: ShotOptions): {
    things: Extent;
    cards: MeasuredCard[];
    labels: LabelHint[];
  } {
    const things: Extent = { ...EMPTY };
    const cards: MeasuredCard[] = [];
    const labels: LabelHint[] = [];
    const geometry: FitTarget[] = [];
    const list: ShotTarget[] = [];
    const flatten = (show: ShotShow): void => {
      if (Array.isArray(show)) {
        for (const item of show) flatten(item);
        return;
      }
      list.push(show as ShotTarget);
    };
    flatten(shot.show);
    for (const target of list) {
      const card = cardSize(target as CardHandle | WordsHandle);
      if (card) {
        cards.push({ ...card, target });
        continue;
      }
      const hint = labelHintFor ? labelHintFor(target) : null;
      if (hint) {
        labels.push(hint);
        continue;
      }
      if (screenFixed?.(target)) continue;
      geometry.push(target as FitTarget);
    }
    const p = new THREE.Vector3();
    for (const target of geometry) {
      const box = boundsOf(target);
      for (const x of [box.min.x, box.max.x])
        for (const y of [box.min.y, box.max.y])
          for (const z of [box.min.z, box.max.z]) {
            p.set(x, y, z);
            grow(things, p.dot(RIGHT), p.dot(UP), 0, 0);
          }
    }
    // The shot frames its show-list, but the camera also keeps everything else visible in the
    // picture: the containment box joins the extent, so no zoom crops a visible object off.
    const held = containment?.();
    if (held && !held.isEmpty()) {
      for (const x of [held.min.x, held.max.x])
        for (const y of [held.min.y, held.max.y])
          for (const z of [held.min.z, held.max.z]) {
            p.set(x, y, z);
            grow(things, p.dot(RIGHT), p.dot(UP), 0, 0);
          }
    }
    const ownedLabels = labelHintsFor ? labelHintsFor(geometry) : [];
    return { things, cards, labels: [...labels, ...ownedLabels] };
  }

  function grow(e: Extent, u: number, v: number, du: number, dv: number): void {
    e.u1 = Math.min(e.u1, u - du);
    e.u2 = Math.max(e.u2, u + du);
    e.v1 = Math.min(e.v1, v - dv);
    e.v2 = Math.max(e.v2, v + dv);
  }

  /** `widest`: pixels per world unit at which a card has its own size. */
  function frame(
    m: { things: Extent; cards: CardSize[]; labels: LabelHint[] },
    padding: number,
    widest: number,
    stackSides: Record<string, "left" | "right">,
  ): View {
    const e = { ...m.things };
    for (const card of m.cards) {
      const p = new THREE.Vector3(...card.at);
      grow(e, p.dot(RIGHT), p.dot(UP), card.halfW / widest, card.halfH / widest);
    }
    for (const lbl of m.labels) {
      const p = new THREE.Vector3(...lbl.at);
      const u = p.dot(RIGHT);
      const v = p.dot(UP);
      const side = lbl.stackId ? (stackSides[lbl.stackId] ?? "right") : lbl.prefer;
      if (lbl.stackId || side === "left" || side === "right") {
        const margin = (lbl.width + 24) / widest;
        if (side === "left") e.u1 = Math.min(e.u1, (lbl.uMin ?? u) - margin);
        else e.u2 = Math.max(e.u2, (lbl.uMax ?? u) + margin);
      } else if (side === "below") {
        grow(e, u, v - (lbl.height + 16) / widest, lbl.width / 2 / widest, 0);
      } else {
        grow(e, u, v + (lbl.height + 16) / widest, lbl.width / 2 / widest, 0);
      }
    }
    const room = 1 - clamp(padding, 0, 0.35);
    const scale = Math.min(
      ((FRAME.x2 - FRAME.x1) * room) / Math.max(e.u2 - e.u1, 1e-3),
      ((FRAME.y2 - FRAME.y1) * room) / Math.max(e.v2 - e.v1, 1e-3),
    );
    return { u: (e.u1 + e.u2) / 2, v: (e.v1 + e.v2) / 2, scale };
  }

  let views: View[] | null = null;
  let widest = 1;

  function chooseStackSides(
    measured: Array<{ things: Extent; cards: CardSize[]; labels: LabelHint[] }>,
  ): Record<string, "left" | "right"> {
    const stackSides: Record<string, "left" | "right"> = {};
    const byStack = new Map<
      string,
      { explicit?: "left" | "right"; leftScore: number; rightScore: number }
    >();
    for (const m of measured) {
      for (const lbl of m.labels) {
        if (!lbl.stackId) continue;
        let rec = byStack.get(lbl.stackId);
        if (!rec) {
          rec = { leftScore: 0, rightScore: 0 };
          byStack.set(lbl.stackId, rec);
        }
        if (lbl.prefer === "left" || lbl.prefer === "right") rec.explicit = lbl.prefer;
        const uMin = lbl.uMin ?? 0;
        const uMax = lbl.uMax ?? 0;
        const spaceRight = Math.max(0, uMax - m.things.u2);
        const spaceLeft = Math.max(0, m.things.u1 - uMin);
        // Prefer the outer side away from other objects in the shot; break ties to "right".
        if (m.things.u2 > uMax + 0.5) rec.leftScore += 1;
        if (m.things.u1 < uMin - 0.5) rec.rightScore += 1;
        void spaceRight;
        void spaceLeft;
      }
    }
    for (const [sid, rec] of byStack) {
      stackSides[sid] = rec.explicit ?? (rec.leftScore > rec.rightScore ? "left" : "right");
    }
    return stackSides;
  }

  function prepare(): { views: View[]; stackSides: Record<string, "left" | "right"> } {
    // Things move while a shot lasts: look at them from the arrival until the next shot.
    const measured = order.map((shot, i) => {
      const from = i === 0 ? shot.at : shot.at + (shot.move ?? 900);
      const until = Math.max(from, order[i + 1]?.at ?? durationMs);
      const all = {
        things: { ...EMPTY },
        cards: [] as MeasuredCard[],
        labels: [] as LabelHint[],
      };
      // Sample the half-open window [from, until): the state at `until` belongs to the next
      // shot — show lists switch exactly at `at`, so an object arriving there would otherwise
      // join this shot's extent (and, through containment, pull its framing toward the next one).
      for (let s = 0; s < SAMPLES; s++) {
        seek(from + ((until - from) * s) / SAMPLES);
        const m = measure(shot);
        if (Number.isFinite(m.things.u1)) {
          grow(all.things, m.things.u1, m.things.v1, 0, 0);
          grow(all.things, m.things.u2, m.things.v2, 0, 0);
        }
        all.cards.push(...m.cards);
        all.labels.push(...m.labels);
      }
      // A card that is not there (yet) needs no room, unless it is all there is to show.
      // Words that fly in from outside while they fade in are framed where they arrive: the way
      // there would make the whole video small.
      const full = new Map<unknown, number>();
      for (const card of all.cards)
        full.set(card.target, Math.max(full.get(card.target) ?? 0, card.visible ? card.alpha : 0));
      const seen = all.cards.filter(
        (card) => card.visible && card.alpha >= 0.95 * (full.get(card.target) ?? 0),
      );
      if (seen.length > 0 || Number.isFinite(all.things.u1)) all.cards = seen;
      return all;
    });
    const stackSides = chooseStackSides(measured);
    const pad = (i: number) => order[i].padding ?? 0.08;
    // A card's size in the world depends on the widest shot, and that on the cards: settle it.
    widest = 110;
    for (let round = 0; round < 6; round++) {
      widest = Math.min(...measured.map((m, i) => frame(m, pad(i), widest, stackSides).scale));
    }
    const views = measured.map((m, i) => {
      const view = frame(m, pad(i), widest, stackSides);
      return { ...view, scale: Math.min(view.scale, widest * MAX_CLOSE) };
    });
    return { views, stackSides };
  }

  /** Each shot pulls the view towards itself, so an interrupted move stays smooth. */
  function viewAt(tMs: number, all: View[]): View {
    let view = all[0];
    for (let i = 1; i < order.length; i++) {
      const move = Math.max(order[i].move ?? 900, 1);
      const p = easeInOutCubic(clamp((tMs - order[i].at) / move, 0, 1));
      view = {
        u: view.u + (all[i].u - view.u) * p,
        v: view.v + (all[i].v - view.v) * p,
        scale: view.scale * (all[i].scale / view.scale) ** p,
      };
    }
    return view;
  }

  return {
    plan(): ShotPlan {
      const res = prepare();
      return { views: res.views, widest, stackSides: res.stackSides };
    },
    use(plan: ShotPlan): void {
      views = plan.views;
      widest = plan.widest;
    },
    apply(tMs: number): number {
      if (views === null) throw new Error("the camera shots were not planned");
      const view = viewAt(tMs, views);
      // Nothing a scene shows is cut off at the frame edge: whatever the planned view is, the
      // camera never zooms past every visible object (containment) and never centres in a way
      // that pushes one out of the picture.
      let scale = view.scale;
      let u = view.u;
      let v = view.v;
      const held = containment ? containment() : null;
      if (held && !held.isEmpty()) {
        let u1 = Infinity;
        let u2 = -Infinity;
        let v1 = Infinity;
        let v2 = -Infinity;
        const p = new THREE.Vector3();
        for (const x of [held.min.x, held.max.x])
          for (const y of [held.min.y, held.max.y])
            for (const z of [held.min.z, held.max.z]) {
              p.set(x, y, z);
              const pu = p.dot(RIGHT);
              const pv = p.dot(UP);
              u1 = Math.min(u1, pu);
              u2 = Math.max(u2, pu);
              v1 = Math.min(v1, pv);
              v2 = Math.max(v2, pv);
            }
        const frameW = FRAME.x2 - FRAME.x1;
        const frameH = FRAME.y2 - FRAME.y1;
        const needU = u2 - u1;
        const needV = v2 - v1;
        // A flat box (one zero dimension) still fits: its centre clamp is the only constraint.
        const fitU = needU > 1e-9 ? frameW / needU : Number.POSITIVE_INFINITY;
        const fitV = needV > 1e-9 ? frameH / needV : Number.POSITIVE_INFINITY;
        scale = Math.min(scale, fitU, fitV);
        const halfU = frameW / (2 * scale);
        const halfV = frameH / (2 * scale);
        u = clamp(u, u2 - halfU, u1 + halfU);
        v = clamp(v, v2 - halfV, v1 + halfV);
      }
      const dx = ((FRAME.x1 + FRAME.x2) / 2 - width / 2) / scale;
      const dy = ((FRAME.y1 + FRAME.y2) / 2 - height / 2) / scale;
      const target = new THREE.Vector3().addScaledVector(RIGHT, u - dx).addScaledVector(UP, v + dy);
      camera.left = -width / 2 / scale;
      camera.right = width / 2 / scale;
      camera.top = height / 2 / scale;
      camera.bottom = -height / 2 / scale;
      camera.near = 0.1;
      camera.far = 300;
      camera.position.copy(target).addScaledVector(DIR, 120);
      camera.up.set(0, 1, 0);
      camera.lookAt(target);
      camera.updateProjectionMatrix();
      camera.updateMatrixWorld(true);
      return clamp(scale / widest, 1, MAX_CARD_SCALE);
    },
    shotIndexAt(tMs: number): number {
      let index = 0;
      for (let i = 0; i < order.length; i++) {
        if (order[i].at > tMs) break;
        index = i;
      }
      return index;
    },
  };
}
