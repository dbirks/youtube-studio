// KV cache growth fixture: palette, timing and Three.js geometry builders (pure inputs).

import * as THREE from 'three';
import { clamp01, easeInOutCubic, easeOutCubic, lerp, smoothstep } from './contract';

export const ARRIVAL_S = [0.8, 2.8, 4.8, 6.8, 8.8, 10.8];
export const ARRIVAL_DUR_S = 0.66;
export const CAMERA_MOVE_S: [number, number] = [12.2, 14.6];
export const LAYER_COUNT = 4;
export const TOKEN_COUNT = 6;
export const SLAB_H = 0.30;
export const LAYER_PITCH = 0.38;
export const LAYER_BASE = 0.02;
export const LAYER_DELAY_S = 0.055;
export const LAYER_DUR_S = 0.46;

export const COLORS = {
  bg: '#120a1f',
  lavender: '#c9b6ff',
  ink: '#07030d',
  orange: '#ff9f45',
  text: '#ede7fb',
  muted: '#9c8fb8',
  dot: '#c9b6ff',
};

export const CAPTIONS = [
  { id: 'caption-1', startS: 0.4, endS: 4.0, lines: ['Each new token adds', 'one row to the cache.'] },
  { id: 'caption-2', startS: 4.0, endS: 7.7, lines: ['Earlier rows stay', 'where they are.'] },
  { id: 'caption-3', startS: 7.7, endS: 15.0, lines: ['So memory grows', 'with every token.'] },
];

const LAVENDER_BANDS = {
  top: new THREE.Color('#dfd3ff'),
  front: new THREE.Color('#c9b6ff'),
  side: new THREE.Color('#9d8ec7'),
};
const ORANGE_BANDS = {
  top: new THREE.Color('#ffba80'),
  front: new THREE.Color('#ff9f45'),
  side: new THREE.Color('#cc7f37'),
};

export function layerBottom(j: number): number {
  return LAYER_BASE + j * LAYER_PITCH;
}

export function layerProgress(t: number, arrivalS: number, layer: number): number {
  const local = t - arrivalS - layer * LAYER_DELAY_S;
  return easeOutCubic(clamp01(local / LAYER_DUR_S));
}

export function currentTopOfColumn(column: number, t: number): number {
  let top = layerBottom(0);
  for (let layer = 0; layer < LAYER_COUNT; layer++) {
    const p = layerProgress(t, ARRIVAL_S[column], layer);
    if (p > 0) top = Math.max(top, layerBottom(layer) + SLAB_H * p);
  }
  return top;
}

function columnBandColors(column: number, t: number) {
  const nextArrival = ARRIVAL_S[column + 1];
  const latest = column === TOKEN_COUNT - 1;
  const mixToLavender = latest || nextArrival === undefined
    ? 0
    : smoothstep(0, 0.22, t - nextArrival);
  return {
    top: LAVENDER_BANDS.top.clone().lerp(ORANGE_BANDS.top, 1 - mixToLavender),
    front: LAVENDER_BANDS.front.clone().lerp(ORANGE_BANDS.front, 1 - mixToLavender),
    side: LAVENDER_BANDS.side.clone().lerp(ORANGE_BANDS.side, 1 - mixToLavender),
  };
}

export interface DotResources {
  points: THREE.Points;
  dispose(): void;
}

export function buildDots(): DotResources {
  const positions: number[] = [];
  const dists: number[] = [];
  const cx = 3.0;
  const cz = 0.5;
  for (let ix = -12; ix <= 16; ix++) {
    for (let iz = -10; iz <= 12; iz++) {
      positions.push(ix, 0, iz);
      dists.push(Math.hypot(ix - cx, iz - cz));
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geo.setAttribute('aDist', new THREE.Float32BufferAttribute(dists, 1));
  const mat = new THREE.ShaderMaterial({
    transparent: true,
    depthWrite: false,
    uniforms: {
      uColor: { value: new THREE.Color(COLORS.dot) },
      uSize: { value: 6.5 },
      uFadeNear: { value: 2.2 },
      uFadeFar: { value: 12.5 },
      uNearOpacity: { value: 0.72 },
    },
    vertexShader: `
      attribute float aDist;
      varying float vAlpha;
      uniform float uSize;
      uniform float uFadeNear;
      uniform float uFadeFar;
      uniform float uNearOpacity;
      void main() {
        float fade = 1.0 - smoothstep(uFadeNear, uFadeFar, aDist);
        vAlpha = uNearOpacity * fade;
        gl_PointSize = uSize;
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
      }
    `,
    fragmentShader: `
      uniform vec3 uColor;
      varying float vAlpha;
      void main() {
        vec2 d = gl_PointCoord - vec2(0.5);
        float r = length(d);
        if (r > 0.5) discard;
        float edge = smoothstep(0.5, 0.36, r);
        gl_FragColor = vec4(uColor, vAlpha * edge);
      }
    `,
  });
  return { points: new THREE.Points(geo, mat), dispose: () => { geo.dispose(); mat.dispose(); } };
}

export interface ColumnParts {
  slabs: THREE.Mesh[];
  mats: THREE.MeshBasicMaterial[];
  matTop: THREE.MeshBasicMaterial;
  matFront: THREE.MeshBasicMaterial;
  matSide: THREE.MeshBasicMaterial;
  column: number;
}

export interface SharedGeometry {
  slabGeo: THREE.BoxGeometry;
  outlineGeo: THREE.BoxGeometry;
  edgeGeo: THREE.EdgesGeometry;
  inkMat: THREE.MeshBasicMaterial;
  edgeMat: THREE.LineBasicMaterial;
  bottomMat: THREE.MeshBasicMaterial;
}

export function buildColumns(groupParent: THREE.Object3D): { columns: ColumnParts[]; shared: SharedGeometry } {
  const slabGeo = new THREE.BoxGeometry(1, SLAB_H, 1);
  slabGeo.translate(0, SLAB_H / 2, 0);
  const outlineGeo = slabGeo.clone();
  const edgeGeo = new THREE.EdgesGeometry(slabGeo);
  const inkMat = new THREE.MeshBasicMaterial({ color: COLORS.ink, side: THREE.BackSide });
  const edgeMat = new THREE.LineBasicMaterial({ color: COLORS.ink });
  const bottomMat = new THREE.MeshBasicMaterial({ color: COLORS.ink });
  const shared = { slabGeo, outlineGeo, edgeGeo, inkMat, edgeMat, bottomMat };

  const columns: ColumnParts[] = [];
  for (let column = 0; column < TOKEN_COUNT; column++) {
    const bands = columnBandColors(column, 0);
    const matTop = new THREE.MeshBasicMaterial({ color: bands.top });
    const matFront = new THREE.MeshBasicMaterial({ color: bands.front });
    const matSide = new THREE.MeshBasicMaterial({ color: bands.side });
    const mats = [matSide, matSide, matTop, bottomMat, matFront, matFront];
    const slabs: THREE.Mesh[] = [];
    for (let layer = 0; layer < LAYER_COUNT; layer++) {
      const mesh = new THREE.Mesh(slabGeo, mats);
      mesh.position.set(column + 0.5, layerBottom(layer), 0.5);
      const outline = new THREE.Mesh(outlineGeo, inkMat);
      outline.scale.set(1.014, 1.014, 1.014);
      mesh.add(outline);
      const edges = new THREE.LineSegments(edgeGeo, edgeMat);
      edges.scale.set(1.003, 1.002, 1.003);
      mesh.add(edges);
      mesh.visible = false;
      slabs.push(mesh);
      groupParent.add(mesh);
    }
    columns.push({ slabs, mats, matTop, matFront, matSide, column });
  }
  return { columns, shared };
}

export function updateColumnColors(column: ColumnParts, t: number): void {
  const bands = columnBandColors(column.column, t);
  column.matTop.color.copy(bands.top);
  column.matFront.color.copy(bands.front);
  column.matSide.color.copy(bands.side);
}

export function updateColumnGeometry(column: ColumnParts, t: number): void {
  const arrival = ARRIVAL_S[column.column];
  for (let layer = 0; layer < LAYER_COUNT; layer++) {
    const p = layerProgress(t, arrival, layer);
    const mesh = column.slabs[layer];
    mesh.visible = p > 0.0001;
    if (mesh.visible) {
      mesh.position.y = layerBottom(layer);
      mesh.scale.y = Math.max(p, 0.0001);
    }
  }
}

export function updateCamera(camera: THREE.OrthographicCamera, width: number, height: number, t: number): void {
  const elevation = Math.atan(1 / Math.SQRT2);
  const moveT = easeInOutCubic(clamp01((t - CAMERA_MOVE_S[0]) / (CAMERA_MOVE_S[1] - CAMERA_MOVE_S[0])));
  const az = (lerp(45, 32, moveT) * Math.PI) / 180;
  const halfH = lerp(5.55, 6.15, moveT);
  const halfW = halfH * (width / height);
  camera.left = -halfW;
  camera.right = halfW;
  camera.top = halfH;
  camera.bottom = -halfH;
  camera.near = 0.1;
  camera.far = 120;
  const target = { x: 3.0, y: 0.65, z: 0.5 };
  const dist = 42;
  camera.position.set(
    target.x + dist * Math.sin(az) * Math.cos(elevation),
    target.y + dist * Math.sin(elevation),
    target.z + dist * Math.cos(az) * Math.cos(elevation),
  );
  camera.lookAt(target.x, target.y, target.z);
  camera.updateProjectionMatrix();
  camera.updateMatrixWorld(true);
}
