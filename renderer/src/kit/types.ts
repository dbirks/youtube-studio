// Public typed scene API. A scene imports from '@studio/kit' (and may import THREE directly).
import type * as THREE from "three";
import type { CaptionCue } from "../shared/captions.js";
import type { ColorInput, Palette, Vec3 } from "../shared/types.js";

export type SceneUpdate = (tMs: number) => void;
export interface SceneDefinition {
  readonly __studioScene: true;
  readonly build: (k: SceneKit) => SceneUpdate;
}

export type FitTarget =
  | THREE.Object3D
  | { object: THREE.Object3D }
  | { mesh: THREE.Object3D }
  | { group: THREE.Object3D }
  | ReadonlyArray<FitTarget>;

export interface BoxOptions {
  at: Vec3;
  size?: [number, number, number];
  color?: ColorInput;
  ink?: boolean;
  edges?: boolean;
  opacity?: number;
}

export type BoxEdge = "left" | "right" | "front" | "bottom";

/**
 * Core of every drawing handle: visibility, opacity, color, position and the
 * world-space anchors center()/top()/edge(side). Setters return the handle for
 * chaining. setPosition accepts both (x, y, z) and [x, y, z]. On composite
 * handles center/top/edge are points on the object's world-space bounding box
 * with box face semantics; setPosition moves the whole handle.
 */
export interface Drawable {
  readonly object: THREE.Object3D;
  setVisible(visible: boolean): this;
  setOpacity(alpha: number): this;
  setColor(color: ColorInput): this;
  setPosition(x: number, y: number, z: number): this;
  setPosition(at: Vec3): this;
  center(): Vec3;
  top(): Vec3;
  edge(side: BoxEdge): Vec3;
}

export interface BoxHandle extends Drawable {
  readonly mesh: THREE.Mesh;
  setSize(w: number, h: number, d: number): this;
  setSize(size: [number, number, number]): this;
  setHeight(h: number): this;
}

export interface RowsOptions {
  at: Vec3;
  count: number;
  width?: number;
  depth?: number;
  thickness?: number;
  gap?: number;
  color?: ColorInput;
  /** Per-slab colors: an array, a function of the index, or omitted. */
  colors?: ColorInput[] | ((index: number) => ColorInput | undefined);
  ink?: boolean;
  opacity?: number;
}

export interface RowsHandle extends Drawable {
  readonly slabs: BoxHandle[];
  slab(index: number): BoxHandle;
}

/** A per-cell color: one value for every cell, or a function of (row, col). */
export type CellColorInput = ColorInput | ((row: number, col: number) => ColorInput | undefined);

/** A per-row color: one value for every row, an array, or a function of row. */
export type RowColorInput = ColorInput | ColorInput[] | ((row: number) => ColorInput | undefined);

export interface TableOptions {
  at: Vec3;
  rows: number;
  cols: number;
  cellWidth?: number;
  cellDepth?: number;
  height?: number;
  gap?: number;
  color?: ColorInput;
  /** Legacy alias of rowColors (one color for all rows); rowColors wins. */
  rowColor?: ColorInput;
  rowColors?: RowColorInput;
  cellColor?: CellColorInput;
  highlightRows?: number[];
  highlightColor?: ColorInput;
  opacity?: number;
}

export interface TableHandle extends Drawable {
  readonly boxes: BoxHandle[][];
  cell(row: number, col: number): BoxHandle;
  row(row: number): BoxHandle[];
}

export interface CellsOptions {
  at: Vec3;
  rows: number;
  cols: number;
  cellWidth?: number;
  cellDepth?: number;
  height?: number;
  gap?: number;
  color?: ColorInput;
  rowColors?: RowColorInput;
  highlightRows?: number[];
  highlightColor?: ColorInput;
  opacity?: number;
}

export interface CellsHandle extends Drawable {
  readonly rows: number;
  readonly cols: number;
  cellTop(row: number, col: number): Vec3;
  rowCenter(row: number): Vec3;
  cellCenter(row: number, col: number): Vec3;
  setCellColor(row: number, col: number, color: ColorInput): this;
  setRowColor(row: number, color: ColorInput): this;
}

export interface GroundOptions {
  center?: [number, number];
  radius?: number;
  near?: number;
  far?: number;
  size?: number;
  opacity?: number;
  color?: ColorInput;
}

/**
 * The ground is a flat dot field at y = 0: center()/top() return the field
 * centre and edge(side) a point on its square footprint (no faces exist).
 */
export type GroundHandle = Drawable;

export interface ArrowOptions {
  color?: ColorInput;
  radius?: number;
  head?: boolean;
  headRadius?: number;
  headLength?: number;
  opacity?: number;
}

export interface ArrowHandle extends Drawable {
  setProgress(progress: number): this;
}

export type Anchor = Vec3 | (() => Vec3);

export interface LabelOptions {
  at: Anchor;
  text: string;
  size?: number;
  color?: ColorInput;
  font?: "mono" | "sans";
  weight?: 500 | 600;
  offset?: [number, number];
  prefer?: "auto" | "above" | "below" | "left" | "right";
  leader?: boolean;
  /** Keep the label at its preferred/offset position; do not relocate it during collision avoidance. */
  locked?: boolean;
  alpha?: number;
  /** Alias of alpha (same name as the 3D handles' opacity). */
  opacity?: number;
  visible?: boolean;
  id?: string;
}

export interface LabelHandle {
  setText(text: string): this;
  setAt(at: Anchor): this;
  setVisible(visible: boolean): this;
  setAlpha(alpha: number): this;
  /** Alias of setAlpha (same name as the 3D handles' opacity). */
  setOpacity(alpha: number): this;
  setColor(color: ColorInput): this;
  setOffset(offset: [number, number]): this;
}

export interface CardOptions {
  /** World position of the card's centre; a function follows a moving object. */
  at: Anchor;
  text: string;
  size?: number;
  color?: ColorInput;
  bg?: ColorInput;
  border?: ColorInput;
  font?: "mono" | "sans";
  /** Alias of opacity. */
  alpha?: number;
  opacity?: number;
  visible?: boolean;
}

/** A plate with a word or value on it: a thing in the scene that can move. */
export interface CardHandle {
  setText(text: string): this;
  setPosition(x: number, y: number, z: number): this;
  setPosition(at: Vec3): this;
  setVisible(visible: boolean): this;
  setAlpha(alpha: number): this;
  setOpacity(alpha: number): this;
  setColor(color: ColorInput): this;
  setBg(color: ColorInput): this;
}

export interface WordsOptions {
  /** World position of the line's centre; a function follows a moving object. */
  at: Anchor;
  /** A string is split at spaces; an array gives the tiles in reading order. */
  text: string | string[];
  size?: number;
  color?: ColorInput;
  bg?: ColorInput;
  border?: ColorInput;
  font?: "mono" | "sans";
  /** Alias of opacity. */
  alpha?: number;
  opacity?: number;
  visible?: boolean;
  /** 1 = separate tiles (default), 0 = joined into one plate with normal spaces. */
  gap?: number;
}

/** Handle for a single tile inside a `k.words` line. */
export interface WordTileHandle {
  setBg(color: ColorInput): this;
  setColor(color: ColorInput): this;
  setAlpha(alpha: number): this;
  /** Alias of setAlpha. */
  setOpacity(alpha: number): this;
}

export interface WordsMarkOptions {
  bg?: ColorInput;
  color?: ColorInput;
}

/** A line of word tiles drawn as one upright, reading-order unit centred on `at`. */
export interface WordsHandle {
  setText(text: string | string[]): this;
  setPosition(x: number, y: number, z: number): this;
  setPosition(at: Vec3): this;
  setVisible(visible: boolean): this;
  setAlpha(alpha: number): this;
  setOpacity(alpha: number): this;
  setColor(color: ColorInput): this;
  setBg(color: ColorInput): this;
  word(index: number): WordTileHandle;
  /** Highlight tiles [from..to] (inclusive); call with no options to clear. */
  mark(): this;
  mark(from: number, to: number, options?: WordsMarkOptions): this;
  /** 1 = separate tiles (default), 0 = joined into one plate with normal spaces. */
  setGap(gap: number): this;
  /** Anchor function at tile `index`, usable as `from`/`to` of `k.arrow` and `at` of `k.card`. */
  wordAt(index: number): () => Vec3;
}

export interface TextOptions {
  at: [number, number];
  text: string;
  size?: number;
  color?: ColorInput;
  font?: "mono" | "sans";
  weight?: 500 | 600;
  align?: "left" | "center" | "right";
  alpha?: number;
  /** Alias of alpha (same name as the 3D handles' opacity). */
  opacity?: number;
  visible?: boolean;
}

export interface TextHandle {
  setText(text: string): this;
  setVisible(visible: boolean): this;
  setAlpha(alpha: number): this;
  /** Alias of setAlpha (same name as the 3D handles' opacity). */
  setOpacity(alpha: number): this;
  setColor(color: ColorInput): this;
}

export interface PanelOptions {
  at: [number, number];
  width: number;
  lines: string[];
  title?: string;
  fontSize?: number;
  color?: ColorInput;
  bg?: ColorInput;
  border?: ColorInput;
  padding?: number;
  lineNumbers?: boolean;
  highlightLine?: number;
  alpha?: number;
  /** Alias of alpha (same name as the 3D handles' opacity). */
  opacity?: number;
  visible?: boolean;
}

export interface PanelHandle {
  setLines(lines: string[]): this;
  setTitle(title: string | undefined): this;
  setHighlightLine(index: number | undefined): this;
  setAlpha(alpha: number): this;
  /** Alias of setAlpha (same name as the 3D handles' opacity). */
  setOpacity(alpha: number): this;
  setVisible(visible: boolean): this;
}

export interface BarItem {
  label: string;
  value: number;
  unit: string;
  color?: ColorInput;
}

export interface BarsOptions {
  at: Vec3;
  items: BarItem[];
  maxHeight?: number;
  spacing?: number;
  barWidth?: number;
  barDepth?: number;
  title?: string;
  note?: string;
  baseline?: boolean;
  labelSize?: number;
  /** One text for every bar, or a function of the item. */
  valueFormat?: string | ((item: BarItem) => string);
}

export interface BarsHandle extends Drawable {
  readonly bars: BoxHandle[];
  readonly valueLabels: LabelHandle[];
  setReveal(progress: number): this;
}

export interface FitCameraOptions {
  azimuth?: number;
  elevation?: number;
  padding?: number;
  dynamic?: boolean;
}

/** Every drawing handle: boxes, rows and their slabs, cells, arrows, cards, labels. */
export interface Showable {
  setVisible(visible: boolean): unknown;
}

/** Anything a shot can show: drawn objects, their parts, cards, and word lines. */
export type ShotTarget = FitTarget | CardHandle | WordsHandle;
export interface ShotOptions {
  /** The camera starts moving here (ms); the first shot simply stands. */
  at: number;
  /** What fills the picture from then on. */
  show: ShotTarget | ReadonlyArray<ShotTarget>;
  /** Free space around it, 0 to 0.35 (default 0.08). */
  padding?: number;
  /** How long the camera glides to it (ms, default 900). */
  move?: number;
}

export interface SceneKit {
  readonly width: number;
  readonly height: number;
  readonly fps: number;
  readonly duration_ms: number;
  readonly seed: number;
  readonly palette: Palette;
  readonly scene: THREE.Scene;
  readonly camera: THREE.OrthographicCamera;

  box(options: BoxOptions): BoxHandle;
  slab(options: BoxOptions): BoxHandle;
  rows(options: RowsOptions): RowsHandle;
  table(options: TableOptions): TableHandle;
  cells(options: CellsOptions): CellsHandle;
  dottedGround(options?: GroundOptions): GroundHandle;
  arrow(from: Anchor, to: Anchor, options?: ArrowOptions): ArrowHandle;
  connector(points: Anchor[], options?: ArrowOptions): ArrowHandle;
  label(options: LabelOptions): LabelHandle;
  card(options: CardOptions): CardHandle;
  words(options: WordsOptions): WordsHandle;
  text(options: TextOptions): TextHandle;
  panel(options: PanelOptions): PanelHandle;
  bars(options: BarsOptions): BarsHandle;
  fitCamera(targets: FitTarget | FitTarget[], options?: FitCameraOptions): void;
  /**
   * These things are there from one moment to another (null: to the end) and nowhere else in time.
   * Give every object that is not there from the first to the last second its time.
   */
  during(from: number, until: number | null, ...things: Showable[]): void;
  /** Camera moves: from each moment on, what fills the picture. Use this or fitCamera, not both. */
  shots(shots: ShotOptions[]): void;

  add(object: THREE.Object3D, options?: { geometry?: boolean }): THREE.Object3D;
  marker(name: string): number;
  between(a: number, b: number, tMs?: number): number;
  ease(t: number): number;
  easeIn(t: number): number;
  easeOut(t: number): number;
  smoothstep(edge0: number, edge1: number, x: number): number;
  clamp01(t: number): number;
  lerp(a: number, b: number, t: number): number;
  random(index?: number): number;
  randomKey(key: string): number;
}

export interface SceneKitOptions {
  width: number;
  height: number;
  fps: number;
  duration_ms: number;
  seed: number;
  palette: Palette;
  markers: Record<string, number>;
  cues: CaptionCue[];
}
