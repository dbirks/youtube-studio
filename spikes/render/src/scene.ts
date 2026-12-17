// KV cache growth scene. Every visual quantity is a pure function of frame/fps inputs.

import * as THREE from 'three';
import { drawOverlay, type BoxRect, type LayoutReport } from './overlay';
import {
  ARRIVAL_DUR_S, ARRIVAL_S, CAMERA_MOVE_S, CAPTIONS, COLORS, LAYER_COUNT, SLAB_H,
  buildColumns, buildDots, currentTopOfColumn, layerBottom, layerProgress, updateCamera,
  updateColumnColors, updateColumnGeometry, type ColumnParts,
} from './kv-elements';

export interface SceneOptions {
  width: number;
  height: number;
  fps: number;
  durationS: number;
  seed: number;
  params?: {
    canvas?: HTMLCanvasElement;
    overlayCanvas?: HTMLCanvasElement;
    onLayout?: (layout: LayoutReport) => void;
  };
}

export interface Marker {
  id: string;
  label: string;
  startS: number;
  endS: number;
}

export interface Scene {
  renderAt(frame: number): void;
  markers: { id: string; label: string; startS: number; endS: number }[];
  dispose(): void;
}

export { ARRIVAL_S, ARRIVAL_DUR_S, CAMERA_MOVE_S, CAPTIONS };

function screenBoxRects(
  camera: THREE.OrthographicCamera,
  width: number,
  height: number,
  columns: ColumnParts[],
  t: number,
): BoxRect[] {
  const rects: BoxRect[] = [];
  for (const col of columns) {
    for (let j = 0; j < LAYER_COUNT; j++) {
      const p = layerProgress(t, ARRIVAL_S[col.column], j);
      if (p <= 0.0001) continue;
      const y0 = layerBottom(j);
      const y1 = y0 + SLAB_H * p;
      let x1 = Infinity, yy1 = Infinity, x2 = -Infinity, yy2 = -Infinity;
      const v = new THREE.Vector3();
      for (const cx of [col.column, col.column + 1]) {
        for (const cy of [y0, y1]) {
          for (const cz of [0, 1]) {
            v.set(cx, cy, cz).project(camera);
            const px = ((v.x + 1) / 2) * width;
            const py = ((1 - v.y) / 2) * height;
            x1 = Math.min(x1, px); x2 = Math.max(x2, px);
            yy1 = Math.min(yy1, py); yy2 = Math.max(yy2, py);
          }
        }
      }
      rects.push({ column: col.column, layer: j, rect: { x1: x1 - 2, y1: yy1 - 2, x2: x2 + 2, y2: yy2 + 2 } });
    }
  }
  return rects;
}

export function createScene(opts: SceneOptions): Scene {
  const { width, height, fps, durationS, seed, params } = opts;
  const canvas = params?.canvas;
  if (!canvas) throw new Error('createScene requires params.canvas');
  const overlayCanvas = params?.overlayCanvas;
  if (!overlayCanvas) throw new Error('createScene requires params.overlayCanvas');
  const overlayCtx = overlayCanvas.getContext('2d');
  if (!overlayCtx) throw new Error('overlay 2d context unavailable');

  const renderer = new THREE.WebGLRenderer({
    canvas,
    antialias: true,
    alpha: false,
    preserveDrawingBuffer: true,
    powerPreference: 'high-performance',
  });
  renderer.setPixelRatio(1);
  renderer.setSize(width, height, false);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.setClearColor(new THREE.Color(COLORS.bg), 1);

  const scene = new THREE.Scene();
  const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 120);

  const dots = buildDots();
  scene.add(dots.points);
  const { columns, shared } = buildColumns(scene);
  void seed; // seed is part of the contract; this fixture's palette/allocation is seed-invariant.

  const packagedMarkers = [
    ...ARRIVAL_S.map((s, i) => ({
      id: `token-${i + 1}`,
      label: `token ${i + 1}`,
      startS: s,
      endS: Math.min(durationS, s + ARRIVAL_DUR_S),
    })),
    ...CAPTIONS.map((c) => ({ id: c.id, label: c.lines.join(' '), startS: c.startS, endS: c.endS })),
    { id: 'camera-move', label: 'camera move', startS: CAMERA_MOVE_S[0], endS: CAMERA_MOVE_S[1] },
  ];

  let disposed = false;

  function renderAt(frame: number): void {
    if (disposed) throw new Error('scene disposed');
    const f = Math.max(0, Math.floor(frame));
    const t = Math.min(f / fps, durationS);

    for (const col of columns) {
      updateColumnColors(col, t);
      updateColumnGeometry(col, t);
    }
    updateCamera(camera, width, height, t);
    renderer.render(scene, camera);

    const activeColumn = ARRIVAL_S.reduce((acc, arrival, i) => (t >= arrival ? i : acc), -1);
    const boxRects = screenBoxRects(camera, width, height, columns, t);
    const layout = drawOverlay(overlayCtx!, {
      width,
      height,
      t,
      camera,
      columns: columns.map((col) => ({
        column: col.column,
        arrived: t >= ARRIVAL_S[col.column],
        topY: currentTopOfColumn(col.column, t),
        topProgress: layerProgress(t, ARRIVAL_S[col.column], LAYER_COUNT - 1),
        solid: t >= ARRIVAL_S[col.column],
      })),
      boxes: boxRects,
      activeColumn,
      arrivalS: ARRIVAL_S,
      captions: CAPTIONS,
      colors: COLORS,
      layersLabel: { column: 0, count: LAYER_COUNT, appearS: ARRIVAL_S[0] + 0.12 },
      fixtureText: 'spike: test fixture',
      labelFont: {
        sansFamily: '"IBM Plex Sans"', sansWeight: 600, sansPx: 60,
        monoFamily: '"IBM Plex Mono"', monoWeight: 500, monoPx: 36, fixturePx: 28,
      },
    });
    params?.onLayout?.(layout);
  }

  function dispose(): void {
    if (disposed) return;
    disposed = true;
    shared.slabGeo.dispose();
    shared.outlineGeo.dispose();
    shared.edgeGeo.dispose();
    shared.inkMat.dispose();
    shared.edgeMat.dispose();
    shared.bottomMat.dispose();
    for (const col of columns) col.mats.forEach((m) => m.dispose());
    dots.dispose();
    renderer.dispose();
  }

  return { renderAt, markers: packagedMarkers, dispose };
}
