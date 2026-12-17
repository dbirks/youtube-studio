// Instanced cells for very large tables: three shaded plane sets + ink silhouette.
import * as THREE from "three";
import { bandsFor } from "../shared/colors.js";
import type { ColorInput, Vec3 } from "../shared/types.js";
import type { KitContext } from "./context.js";
import { anchorsOfBox, resolvePosition, setMaterialOpacity } from "./drawable.js";
import type { BoxEdge, CellsHandle, CellsOptions } from "./types.js";

export interface CellsHandleImpl extends CellsHandle {
  readonly object: THREE.Group;
  bounds(): THREE.Box3;
}

const MAX_CELLS = 16384;

export function buildCells(ctx: KitContext, options: CellsOptions): CellsHandleImpl {
  const rows = Math.floor(options.rows);
  const cols = Math.floor(options.cols);
  if (!Number.isFinite(rows) || !Number.isFinite(cols) || rows < 1 || cols < 1)
    throw new Error(
      "k.cells: rows and cols must be numbers >= 1; write: k.cells({ at: [0, 0, 0], rows: 72, cols: 28 })",
    );
  if (rows * cols > MAX_CELLS) {
    throw new Error(
      `k.cells: ${rows * cols} cells exceeds the ${MAX_CELLS} instance limit; ` +
        `write: k.cells({ at: [0, 0, 0], rows: ${Math.floor(MAX_CELLS / cols) || 1}, cols: ${cols} }) ` +
        `or split the grid into several k.cells calls`,
    );
  }
  const cellWidth = options.cellWidth ?? 1;
  const cellDepth = options.cellDepth ?? 1;
  const height = options.height ?? 0.28;
  const gap = options.gap ?? 0.06;
  const w = cellWidth - gap;
  const d = cellDepth - gap;
  const at: Vec3 = [...options.at];
  const count = rows * cols;
  const group = new THREE.Group();
  ctx.addObject(group);
  const opacity = options.alpha ?? options.opacity ?? 1;
  if (options.visible === false) group.visible = false;
  const materialOpts = { color: 0xffffff, transparent: opacity < 1, opacity };
  const topMat = ctx.resources.trackMaterial(new THREE.MeshBasicMaterial(materialOpts));
  const frontMat = ctx.resources.trackMaterial(new THREE.MeshBasicMaterial(materialOpts));
  const sideMat = ctx.resources.trackMaterial(new THREE.MeshBasicMaterial(materialOpts));
  const inkMat = ctx.resources.trackMaterial(
    new THREE.MeshBasicMaterial({
      color: ctx.palette.resolve("ink"),
      side: THREE.BackSide,
      transparent: opacity < 1,
      opacity,
    }),
  );
  const topGeo = ctx.resources.trackGeometry(new THREE.PlaneGeometry(w, d));
  topGeo.rotateX(-Math.PI / 2);
  const frontGeo = ctx.resources.trackGeometry(new THREE.PlaneGeometry(w, height));
  const sideGeo = ctx.resources.trackGeometry(new THREE.PlaneGeometry(d, height));
  sideGeo.rotateY(Math.PI / 2);
  const outlineGeo = ctx.resources.trackGeometry(new THREE.BoxGeometry(w, height, d));
  const top = new THREE.InstancedMesh(topGeo, topMat, count);
  const front = new THREE.InstancedMesh(frontGeo, frontMat, count);
  const side = new THREE.InstancedMesh(sideGeo, sideMat, count);
  const outline = new THREE.InstancedMesh(outlineGeo, inkMat, count);
  for (const m of [top, front, side, outline]) {
    m.frustumCulled = false;
    group.add(m);
  }
  const dummy = new THREE.Object3D();
  const centerX = at[0] + (cols * cellWidth) / 2;

  function cellPosition(row: number, col: number): [number, number, number] {
    return [
      at[0] + col * cellWidth + gap / 2 + w / 2,
      at[1] + height / 2,
      at[2] + row * cellDepth + gap / 2 + d / 2,
    ];
  }

  for (let row = 0; row < rows; row++) {
    for (let col = 0; col < cols; col++) {
      const i = row * cols + col;
      const [cx, cy, cz] = cellPosition(row, col);
      dummy.position.set(cx, at[1] + height, cz);
      dummy.rotation.set(0, 0, 0);
      dummy.scale.set(1, 1, 1);
      dummy.updateMatrix();
      top.setMatrixAt(i, dummy.matrix);
      dummy.position.set(cx, cy, cz + d / 2);
      dummy.updateMatrix();
      front.setMatrixAt(i, dummy.matrix);
      dummy.position.set(cx + w / 2, cy, cz);
      dummy.updateMatrix();
      side.setMatrixAt(i, dummy.matrix);
      dummy.position.set(cx, cy, cz);
      dummy.scale.set((w + 0.04) / w, (height + 0.04) / height, (d + 0.04) / d);
      dummy.updateMatrix();
      outline.setMatrixAt(i, dummy.matrix);
    }
  }
  const baseColor = ctx.palette.resolve(options.color ?? "lavender");
  const highlightColor = ctx.palette.resolve(options.highlightColor ?? "accent");
  const highlights = new Set(options.highlightRows ?? []);
  const rowColors: string[] = [];
  for (let row = 0; row < rows; row++) {
    if (highlights.has(row)) rowColors.push(highlightColor);
    else {
      const v =
        typeof options.rowColors === "function"
          ? options.rowColors(row)
          : Array.isArray(options.rowColors)
            ? options.rowColors[row]
            : options.rowColors;
      rowColors.push(v === undefined ? baseColor : ctx.palette.resolve(v));
    }
  }
  const colorScratch = new THREE.Color();
  function setColorAt(mesh: THREE.InstancedMesh, index: number, hex: string): void {
    mesh.setColorAt(index, colorScratch.set(hex));
  }
  /** True when the instance colors already hold these bands (no GPU re-upload needed). */
  function cellColorsMatch(mesh: THREE.InstancedMesh, index: number, hex: string): boolean {
    const attr = mesh.instanceColor;
    if (!attr) return false;
    const arr = attr.array as Float32Array;
    colorScratch.set(hex);
    const o = index * 3;
    return (
      arr[o] === Math.fround(colorScratch.r) &&
      arr[o + 1] === Math.fround(colorScratch.g) &&
      arr[o + 2] === Math.fround(colorScratch.b)
    );
  }
  for (let row = 0; row < rows; row++) {
    const base = rowColors[row];
    const bands = bandsFor(base);
    for (let col = 0; col < cols; col++) {
      const i = row * cols + col;
      setColorAt(top, i, bands.top);
      setColorAt(front, i, bands.front);
      setColorAt(side, i, bands.side);
    }
  }
  for (const mesh of [top, front, side]) {
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
  }
  top.computeBoundingSphere();
  front.computeBoundingSphere();
  side.computeBoundingSphere();
  outline.computeBoundingSphere();
  const bounds = (): THREE.Box3 =>
    new THREE.Box3(
      new THREE.Vector3(at[0] + gap / 2, at[1], at[2] + gap / 2),
      new THREE.Vector3(
        at[0] + cols * cellWidth - gap / 2,
        at[1] + height,
        at[2] + rows * cellDepth - gap / 2,
      ),
    );
  ctx.registerGeometry(ctx.nextId("cells"), "cells", group, bounds);
  // setFromObject does not understand instancing, so anchors come from the
  // registered bounds plus the current group offset, recomputed per call.
  const currentAnchors = (): ReturnType<typeof anchorsOfBox> => {
    const b = bounds();
    b.min.add(group.position);
    b.max.add(group.position);
    return anchorsOfBox(b, group.position);
  };

  function setCellColor(row: number, col: number, color: ColorInput): void {
    const r = Math.max(0, Math.min(rows - 1, Math.floor(row)));
    const c = Math.max(0, Math.min(cols - 1, Math.floor(col)));
    const i = r * cols + c;
    const bands = bandsFor(ctx.palette.resolve(color));
    // Skip the write + instanceColor re-upload when nothing visually changed: scenes
    // commonly repaint every cell every frame, and identical colors must not make
    // the frame look changed to the identical-frame skip logic.
    if (
      cellColorsMatch(top, i, bands.top) &&
      cellColorsMatch(front, i, bands.front) &&
      cellColorsMatch(side, i, bands.side)
    ) {
      return;
    }
    setColorAt(top, i, bands.top);
    setColorAt(front, i, bands.front);
    setColorAt(side, i, bands.side);
    for (const mesh of [top, front, side]) {
      if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    }
  }

  const handle: CellsHandleImpl = {
    object: group,
    rows,
    cols,
    cellTop(row: number, col: number): Vec3 {
      const [cx, , cz] = cellPosition(row, col);
      return [cx, at[1] + height, cz];
    },
    cellCenter(row: number, col: number): Vec3 {
      const [cx, cy, cz] = cellPosition(row, col);
      return [cx, cy, cz];
    },
    rowCenter(row: number): Vec3 {
      const r = Math.max(0, Math.min(rows - 1, Math.floor(row)));
      return [centerX, at[1] + height, at[2] + r * cellDepth + cellDepth / 2];
    },
    setCellColor(row: number, col: number, color: ColorInput) {
      setCellColor(row, col, color);
      return handle;
    },
    setRowColor(row: number, color: ColorInput) {
      const r = Math.max(0, Math.min(rows - 1, Math.floor(row)));
      for (let c = 0; c < cols; c++) setCellColor(r, c, color);
      return handle;
    },
    setVisible(next: boolean) {
      group.visible = next;
      return handle;
    },
    setOpacity(alpha: number) {
      const a = Math.max(0, Math.min(1, alpha));
      for (const mat of [topMat, frontMat, sideMat, inkMat]) {
        setMaterialOpacity(mat, a);
      }
      return handle;
    },
    setAlpha(next: number) {
      return handle.setOpacity(next);
    },
    isVisible() {
      return group.visible;
    },
    setColor(color: ColorInput) {
      for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) setCellColor(r, c, color);
      return handle;
    },
    setPosition(a: number | Vec3, b?: number, c?: number) {
      const [x, y, z] = resolvePosition(a, b, c);
      group.position.set(x - at[0], y - at[1], z - at[2]);
      return handle;
    },
    center(): Vec3 {
      return currentAnchors().center();
    },
    top(): Vec3 {
      return currentAnchors().top();
    },
    edge(side: BoxEdge): Vec3 {
      return currentAnchors().edge(side);
    },
    bounds,
  };
  return handle;
}
