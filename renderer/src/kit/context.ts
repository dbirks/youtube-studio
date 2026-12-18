import type * as THREE from "three";
import type { CaptionCue } from "../shared/captions.js";
import type { Palette, Vec3 } from "../shared/types.js";
import type { OverlayRegistry } from "./overlay.js";
import type { Resources } from "./resources.js";

export interface ArrowWorldSegment {
  from: Vec3;
  to: Vec3;
  radius: number;
}

export interface ArrowEntry {
  id: string;
  object: THREE.Object3D;
  worldSegments(): ArrowWorldSegment[];
  sync?: () => void;
}

export type CameraHook = (camera: THREE.OrthographicCamera, allowedWidthPx: number) => void;

export interface GeometryEntry {
  id: string;
  kind: string;
  object: THREE.Object3D;
  bounds?: () => THREE.Box3;
  stackId?: string;
  stackIndex?: number;
  baseColor?: () => string;
  isVisible?: () => boolean;
  /**
   * Whole-object entry of a composite handle (rows, table): checked for objects cut at the
   * picture edge, kept out of the geometry that label placement avoids and the other
   * geometry checks measure against.
   */
  layoutOnly?: boolean;
}

export interface StackMeta {
  stackId: string;
  stackIndex: number;
}

export interface KitContext {
  readonly width: number;
  readonly height: number;
  readonly fps: number;
  readonly duration_ms: number;
  readonly seed: number;
  readonly palette: Palette;
  readonly scene: THREE.Scene;
  readonly resources: Resources;
  readonly markers: Record<string, number>;
  readonly cues: CaptionCue[];
  readonly geometryEntries: GeometryEntry[];
  readonly arrowEntries: ArrowEntry[];
  readonly cameraHooks: CameraHook[];
  readonly overlay: OverlayRegistry;
  currentT: number;
  nextId(prefix: string): string;
  addObject(object: THREE.Object3D, parent?: THREE.Object3D): void;
  registerGeometry(
    id: string,
    kind: string,
    object: THREE.Object3D,
    bounds?: () => THREE.Box3,
    extra?: Partial<Omit<GeometryEntry, "id" | "kind" | "object" | "bounds">>,
  ): string;
}
