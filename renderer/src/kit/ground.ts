// Unobtrusive dotted ground at integer world positions, fading with distance.
import * as THREE from "three";
import type { KitContext } from "./context.js";
import type { GroundHandle, GroundOptions } from "./types.js";

export interface GroundHandleImpl extends GroundHandle {
  readonly object: THREE.Points;
}

export function buildGround(ctx: KitContext, options: GroundOptions = {}): GroundHandleImpl {
  const center = options.center ?? [0, 0];
  const radius = Math.floor(options.radius ?? 16);
  const near = options.near ?? 2;
  const far = options.far ?? 12;
  const size = options.size ?? 6.5;
  const opacity = options.opacity ?? 0.72;
  const color = ctx.palette.resolve(options.color ?? "lavender");
  const positions: number[] = [];
  const dists: number[] = [];
  const cx = center[0];
  const cz = center[1];
  for (let ix = Math.floor(cx) - radius; ix <= Math.floor(cx) + radius; ix++) {
    for (let iz = Math.floor(cz) - radius; iz <= Math.floor(cz) + radius; iz++) {
      positions.push(ix, 0, iz);
      dists.push(Math.hypot(ix - cx, iz - cz));
    }
  }
  const geometry = ctx.resources.trackGeometry(new THREE.BufferGeometry());
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geometry.setAttribute("aDist", new THREE.Float32BufferAttribute(dists, 1));
  const material = ctx.resources.trackMaterial(
    new THREE.ShaderMaterial({
      transparent: true,
      depthWrite: false,
      uniforms: {
        uColor: { value: new THREE.Color(color) },
        uSize: { value: size },
        uFadeNear: { value: near },
        uFadeFar: { value: far },
        uNearOpacity: { value: opacity },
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
    }),
  );
  const points = new THREE.Points(geometry, material);
  ctx.addObject(points);
  return { object: points };
}
