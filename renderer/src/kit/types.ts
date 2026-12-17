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

export interface BoxHandle {
  readonly object: THREE.Object3D;
  readonly mesh: THREE.Mesh;
  setColor(color: ColorInput): this;
  setOpacity(alpha: number): this;
  setVisible(visible: boolean): this;
  setPosition(x: number, y: number, z: number): this;
  setSize(w: number, h: number, d: number): this;
  setHeight(h: number): this;
  center(): Vec3;
  top(): Vec3;
  edge(side: BoxEdge): Vec3;
}

export interface RowsOptions {
  at: Vec3;
  count: number;
  width?: number;
  depth?: number;
  thickness?: number;
  gap?: number;
  color?: ColorInput;
  colors?: ColorInput[];
  ink?: boolean;
  opacity?: number;
}

export interface RowsHandle {
  readonly object: THREE.Object3D;
  readonly slabs: BoxHandle[];
  slab(index: number): BoxHandle;
  top(): Vec3;
}

export interface TableOptions {
  at: Vec3;
  rows: number;
  cols: number;
  cellWidth?: number;
  cellDepth?: number;
  height?: number;
  gap?: number;
  color?: ColorInput;
  rowColor?: ColorInput;
  cellColor?: (row: number, col: number) => ColorInput | undefined;
  highlightRows?: number[];
  highlightColor?: ColorInput;
  opacity?: number;
}

export interface TableHandle {
  readonly object: THREE.Object3D;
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
  rowColors?: ColorInput[] | ((row: number) => ColorInput | undefined);
  highlightRows?: number[];
  highlightColor?: ColorInput;
  opacity?: number;
}

export interface CellsHandle {
  readonly object: THREE.Object3D;
  readonly rows: number;
  readonly cols: number;
  cellTop(row: number, col: number): Vec3;
  rowCenter(row: number): Vec3;
  cellCenter(row: number, col: number): Vec3;
  setCellColor(row: number, col: number, color: ColorInput): this;
  setRowColor(row: number, color: ColorInput): this;
  setVisible(visible: boolean): this;
  setOpacity(alpha: number): this;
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

export interface GroundHandle {
  readonly object: THREE.Object3D;
}

export interface ArrowOptions {
  color?: ColorInput;
  radius?: number;
  head?: boolean;
  headRadius?: number;
  headLength?: number;
  opacity?: number;
}

export interface ArrowHandle {
  readonly object: THREE.Object3D;
  setProgress(progress: number): this;
  setOpacity(alpha: number): this;
  setColor(color: ColorInput): this;
  setVisible(visible: boolean): this;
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
  visible?: boolean;
  id?: string;
}

export interface LabelHandle {
  setText(text: string): this;
  setAt(at: Anchor): this;
  setVisible(visible: boolean): this;
  setAlpha(alpha: number): this;
  setColor(color: ColorInput): this;
  setOffset(offset: [number, number]): this;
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
  visible?: boolean;
}

export interface TextHandle {
  setText(text: string): this;
  setVisible(visible: boolean): this;
  setAlpha(alpha: number): this;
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
  visible?: boolean;
}

export interface PanelHandle {
  setLines(lines: string[]): this;
  setTitle(title: string | undefined): this;
  setHighlightLine(index: number | undefined): this;
  setAlpha(alpha: number): this;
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
  valueFormat?: (item: BarItem) => string;
}

export interface BarsHandle {
  readonly object: THREE.Object3D;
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
  arrow(from: Vec3, to: Vec3, options?: ArrowOptions): ArrowHandle;
  connector(points: Vec3[], options?: ArrowOptions): ArrowHandle;
  label(options: LabelOptions): LabelHandle;
  text(options: TextOptions): TextHandle;
  panel(options: PanelOptions): PanelHandle;
  bars(options: BarsOptions): BarsHandle;
  fitCamera(targets: FitTarget | FitTarget[], options?: FitCameraOptions): void;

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
