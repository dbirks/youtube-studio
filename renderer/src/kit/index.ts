// Public entry point for agent-authored scene.ts files.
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
  lerp,
  seededRandom,
  seededRandomKey,
  smoothstep,
} from "../shared/math.js";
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
  LabelHandle,
  LabelOptions,
  PanelHandle,
  PanelOptions,
  RowColorInput,
  RowsHandle,
  RowsOptions,
  SceneDefinition,
  SceneKit,
  SceneUpdate,
  ShotOptions,
  ShotTarget,
  Showable,
  TableHandle,
  TableOptions,
  TextHandle,
  TextOptions,
  WordsHandle,
  WordsMarkOptions,
  WordsOptions,
  WordTileHandle,
} from "./types.js";
