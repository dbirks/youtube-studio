import * as THREE from "three";
import { makeFadeSolid } from "./drawable.js";

export interface Resources {
  unitBox: THREE.BoxGeometry;
  edgeGeo: THREE.EdgesGeometry;
  geometries: Set<THREE.BufferGeometry>;
  materials: Set<THREE.Material>;
  textures: Set<THREE.Texture>;
  trackGeometry<T extends THREE.BufferGeometry>(g: T): T;
  trackMaterial<T extends THREE.Material>(m: T): T;
  dispose(): void;
}

export function createResources(background: string): Resources {
  const geometries = new Set<THREE.BufferGeometry>();
  const materials = new Set<THREE.Material>();
  const textures = new Set<THREE.Texture>();
  const trackGeometry = <T extends THREE.BufferGeometry>(g: T): T => {
    geometries.add(g);
    return g;
  };
  const trackMaterial = <T extends THREE.Material>(m: T): T => {
    materials.add(m);
    makeFadeSolid(m, background);
    return m;
  };
  const unitBox = new THREE.BoxGeometry(1, 1, 1);
  unitBox.translate(0.5, 0.5, 0.5);
  trackGeometry(unitBox);
  const edgeGeo = trackGeometry(new THREE.EdgesGeometry(unitBox));
  return {
    unitBox,
    edgeGeo,
    geometries,
    materials,
    textures,
    trackGeometry,
    trackMaterial,
    dispose(): void {
      for (const g of geometries) g.dispose();
      for (const m of materials) m.dispose();
      for (const t of textures) t.dispose();
      geometries.clear();
      materials.clear();
      textures.clear();
    },
  };
}
