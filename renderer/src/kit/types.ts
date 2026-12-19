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
  /** A stand-in with an explicit world-space box: cards, word lines and labels use it. */
  | { bounds: () => THREE.Box3 }
  | ReadonlyArray<FitTarget>;

export type BoxEdge = "left" | "right" | "front" | "bottom";

/**
 * What every maker accepts: `visible` (default true) starts the thing shown or hidden,
 * `alpha` fades it (0..1, 1 = full). `opacity` is an alias of `alpha`; `alpha` wins if both
 * are given. Every handle has the same setters for these.
 */
export interface VisibilityOptions {
  visible?: boolean;
  alpha?: number;
  /** Alias of alpha. */
  opacity?: number;
}

/**
 * The core of every handle: `setVisible`, `setAlpha` (`setOpacity` is an alias), `setColor`
 * and `isVisible`. Setters return the handle, so they chain.
 */
export interface Handle {
  setVisible(visible: boolean): this;
  setAlpha(alpha: number): this;
  /** Alias of setAlpha. */
  setOpacity(alpha: number): this;
  setColor(color: ColorInput): this;
  /** Whether the thing is shown right now. */
  isVisible(): boolean;
}

/**
 * A handle that stands at a world point: `setPosition` moves it, `center()` is the point it is
 * drawn at, `edge(side)` a point on its boundary. On a flat plate facing the camera (card,
 * words, label) `left`/`right`/`bottom` are on the plate and `front` is the centre, because a
 * flat plate has no front face. An arrow that ends at `card.edge("left")` ends where the card
 * is drawn.
 */
export interface Placed extends Handle {
  setPosition(x: number, y: number, z: number): this;
  setPosition(at: Vec3): this;
  center(): Vec3;
  edge(side: BoxEdge): Vec3;
}

/**
 * Every world-space handle (box, rows, table, cells, ground, arrow, bars): a `Placed` handle
 * plus its three.js object and `top()`. On composite handles center/top/edge are points on the
 * object's world-space bounding box with box face semantics; setPosition moves the whole handle.
 */
export interface Drawable extends Placed {
  readonly object: THREE.Object3D;
  top(): Vec3;
}

export interface BoxOptions extends VisibilityOptions {
  at: Vec3;
  size?: [number, number, number];
  color?: ColorInput;
  ink?: boolean;
  edges?: boolean;
}

export interface BoxHandle extends Drawable {
  readonly mesh: THREE.Mesh;
  setSize(w: number, h: number, d: number): this;
  setSize(size: [number, number, number]): this;
  setHeight(h: number): this;
}

export interface RowsOptions extends VisibilityOptions {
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
}

export interface RowsHandle extends Drawable {
  readonly slabs: BoxHandle[];
  slab(index: number): BoxHandle;
}

/** A per-cell color: one value for every cell, or a function of (row, col). */
export type CellColorInput = ColorInput | ((row: number, col: number) => ColorInput | undefined);

/** A per-row color: one value for every row, an array, or a function of row. */
export type RowColorInput = ColorInput | ColorInput[] | ((row: number) => ColorInput | undefined);

export interface TableOptions extends VisibilityOptions {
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
}

export interface TableHandle extends Drawable {
  readonly boxes: BoxHandle[][];
  cell(row: number, col: number): BoxHandle;
  row(row: number): BoxHandle[];
}

export interface CellsOptions extends VisibilityOptions {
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

export interface GroundOptions extends VisibilityOptions {
  center?: [number, number];
  radius?: number;
  near?: number;
  far?: number;
  size?: number;
  color?: ColorInput;
}

/**
 * The ground is a flat dot field at y = 0: center()/top() return the field
 * centre and edge(side) a point on its square footprint (no faces exist).
 */
export type GroundHandle = Drawable;

export interface ArrowOptions extends VisibilityOptions {
  color?: ColorInput;
  radius?: number;
  head?: boolean;
  headRadius?: number;
  headLength?: number;
}

export interface ArrowHandle extends Drawable {
  setProgress(progress: number): this;
}

/**
 * Where a thing stands: `[x, y, z]`, or `[x, y]` at z = 0, or a function returning one.
 * Functions may nest (`words.wordAt(i)` returns a function; wrapping it once more is fine).
 */
export type Anchor = Vec3 | [number, number] | (() => Anchor);

export interface LabelOptions extends VisibilityOptions {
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
  id?: string;
}

export interface LabelHandle extends Placed {
  setText(text: string): this;
  /** Moves the label's world anchor; `at` may be a function or `[x, y]`. */
  setAt(at: Anchor): this;
  setOffset(offset: [number, number]): this;
}

export interface CardOptions extends VisibilityOptions {
  /** World position of the card's centre; a function follows a moving object. */
  at: Anchor;
  text: string;
  size?: number;
  color?: ColorInput;
  bg?: ColorInput;
  border?: ColorInput;
  font?: "mono" | "sans";
}

/** A plate with a word or value on it: a thing in the scene that can move. */
export interface CardHandle extends Placed {
  setText(text: string): this;
  setBg(color: ColorInput): this;
}

export interface WordsOptions extends VisibilityOptions {
  /** World position of the line's centre; a function follows a moving object. */
  at: Anchor;
  /** A string is split at spaces; an array gives the tiles in reading order. Punctuation stays on
   * its word, as written: ["Diana,", "Princess", "of", "Wales"]. A tile may hold two words: ["running a"]. */
  text: string | string[];
  size?: number;
  color?: ColorInput;
  bg?: ColorInput;
  border?: ColorInput;
  font?: "mono" | "sans";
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
export interface WordsHandle extends Placed {
  setText(text: string | string[]): this;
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

export interface TextOptions extends VisibilityOptions {
  /** Screen position `[x, y]` (a `[x, y, z]` is accepted; z is ignored). */
  at: [number, number] | Vec3;
  text: string;
  size?: number;
  color?: ColorInput;
  font?: "mono" | "sans";
  weight?: 500 | 600;
  align?: "left" | "center" | "right";
}

/** Screen-fixed text: it has no world position, so no center()/edge(). */
export interface TextHandle extends Handle {
  setText(text: string): this;
  /** Moves the screen position; a third coordinate is ignored. */
  setPosition(x: number, y: number): this;
  setPosition(at: [number, number] | Vec3): this;
}

export interface PanelOptions extends VisibilityOptions {
  /** Screen position `[x, y]` (a `[x, y, z]` is accepted; z is ignored). */
  at: [number, number] | Vec3;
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
}

/** Screen-fixed panel: it has no world position, so no center()/edge(). */
export interface PanelHandle extends Handle {
  setLines(lines: string[]): this;
  setTitle(title: string | undefined): this;
  setHighlightLine(index: number | undefined): this;
}

export interface BarItem {
  label: string;
  value: number;
  unit: string;
  color?: ColorInput;
}

export interface BarsOptions extends VisibilityOptions {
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

/**
 * Every drawing handle: boxes, rows and their slabs, cells, arrows, cards, labels, words, text,
 * panels and bars. Anything with a `setVisible` can be shown and hidden in time.
 */
export interface Showable {
  setVisible(visible: boolean): unknown;
}

/**
 * What `k.during` can show and hide in time: any handle, a raw three.js object, or arrays of
 * either, nested.
 */
export type Timed = Showable | THREE.Object3D | ReadonlyArray<Timed>;

/**
 * Anything a shot can show or the camera can fit: drawn objects and their parts, cards, word
 * lines, labels (which count where they stand), plus screen-fixed text and panels (accepted and
 * ignored for camera room, since they are already fixed on the screen).
 */
export type ShotTarget =
  FitTarget | CardHandle | WordsHandle | LabelHandle | TextHandle | PanelHandle;

/** Shot targets, or arrays of them, nested to any depth. */
export type ShotShow = ShotTarget | ReadonlyArray<ShotShow>;

export interface ShotOptions {
  /** The camera starts moving here (ms); the first shot simply stands. */
  at: number;
  /** What fills the picture from then on. */
  show: ShotShow;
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
  fitCamera(targets: ShotShow, options?: FitCameraOptions): void;
  /**
   * These things are there from one moment to another (null: to the end) and nowhere else in time.
   * Give every object that is not there from the first to the last second its time. Accepts any
   * handle, any raw three.js object, and arrays of either, nested.
   */
  during(from: number, until: number | null, ...things: Timed[]): void;
  /**
   * These things are meant to leave the picture: fade them out or move them out, and the camera
   * will not hold them inside the safe area and the cut-at-edge check will not report them.
   * Without this, every visible object stays inside the picture at all times — a shot never
   * crops one off. Accepts geometry handles (box, rows, table, cells, arrows) and raw three.js
   * objects, nested. Cards, words, labels and screen text are already kept inside the picture
   * and are not accepted here. The mark lasts for the whole scene: an object that comes back
   * into view stays outside the camera's reach.
   */
  exit(...things: Timed[]): void;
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
  /** Blend two numbers or two points: k.lerp(0, 10, 0.5) and k.lerp([0,0,0], [2,4,6], 0.5). */
  lerp(a: number, b: number, t: number): number;
  lerp(a: Vec3, b: Vec3, t: number): Vec3;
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
