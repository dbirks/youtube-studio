// Public entry point for agent-authored scene.ts files.

import type { Vec3 } from "../shared/types.js";
import type { SceneDefinition, SceneKit, SceneUpdate } from "./types.js";

export function defineScene(build: (k: SceneKit) => SceneUpdate): SceneDefinition {
  return { __studioScene: true, build };
}

export { createPalette } from "../shared/colors.js";
export {
  clamp01,
  easeInCubic,
  easeInOutCubic,
  easeOutCubic,
  seededRandom,
  seededRandomKey,
  smoothstep,
} from "../shared/math.js";

import { lerp as lerpNumbers } from "../shared/math.js";

/** The same blend as `k.lerp`, standalone: two numbers or two points. */
export function lerp(a: number, b: number, t: number): number;
export function lerp(a: Vec3, b: Vec3, t: number): Vec3;
export function lerp(a: number | Vec3, b: number | Vec3, t: number): number | Vec3 {
  if (Array.isArray(a) && Array.isArray(b)) {
    return [lerpNumbers(a[0], b[0], t), lerpNumbers(a[1], b[1], t), lerpNumbers(a[2], b[2], t)];
  }
  return lerpNumbers(a as number, b as number, t);
}

export type { ColorInput, ColorToken, Palette, PaletteInput, Rect, Vec3 } from "../shared/types.js";
export { createKit, type KitRuntime } from "./kit.js";
export type {
  Anchor,
  ArrowHandle,
  ArrowOptions,
  BarItem,
  BarsHandle,
  BarsOptions,
  BoxHandle,
  BoxOptions,
  CardHandle,
  CardOptions,
  CellColorInput,
  CellsHandle,
  CellsOptions,
  Drawable,
  FitCameraOptions,
  FitTarget,
  GroundHandle,
  GroundOptions,
  Handle,
  LabelHandle,
  LabelOptions,
  PanelHandle,
  PanelOptions,
  Placed,
  RowColorInput,
  RowsHandle,
  RowsOptions,
  SceneDefinition,
  SceneKit,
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
  VisibilityOptions,
  WordsHandle,
  WordsMarkOptions,
  WordsOptions,
  WordTileHandle,
} from "./types.js";
