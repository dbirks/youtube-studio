import '@fontsource/ibm-plex-sans/latin-600.css';
import '@fontsource/ibm-plex-mono/latin-500.css';
import { createScene } from './scene';
import { easeInOutCubic, easeOutCubic, mulberry32, seededRandom, smoothstep, clamp01, lerp } from './contract';
import type { LayoutReport } from './overlay';

const WIDTH = 1080;
const HEIGHT = 1920;
const FPS = 30;
const DURATION_S = 15;
const FRAMES = FPS * DURATION_S;

const stage = document.getElementById('stage') as HTMLCanvasElement;
const overlay = document.getElementById('overlay') as HTMLCanvasElement;

let lastLayout: LayoutReport | null = null;
const scene = createScene({
  width: WIDTH,
  height: HEIGHT,
  fps: FPS,
  durationS: DURATION_S,
  seed: 20261216,
  params: {
    canvas: stage,
    overlayCanvas: overlay,
    onLayout: (layout) => { lastLayout = layout; },
  },
});

const composite = document.createElement('canvas');
composite.width = WIDTH;
composite.height = HEIGHT;
const compositeCtx = composite.getContext('2d', { willReadFrequently: true }) as CanvasRenderingContext2D;

function compositeFrame(frame: number): void {
  scene.renderAt(frame);
  compositeCtx.globalCompositeOperation = 'copy';
  compositeCtx.drawImage(stage, 0, 0);
  compositeCtx.globalCompositeOperation = 'source-over';
  compositeCtx.drawImage(overlay, 0, 0);
}

async function sha256Hex(data: Uint8ClampedArray): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', data.buffer as ArrayBuffer);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
}

async function frameHash(frame: number): Promise<string> {
  compositeFrame(frame);
  const img = compositeCtx.getImageData(0, 0, WIDTH, HEIGHT).data;
  return sha256Hex(img);
}

function frameRGBA(frame: number): Uint8ClampedArray {
  compositeFrame(frame);
  return compositeCtx.getImageData(0, 0, WIDTH, HEIGHT).data;
}

function bytesToBase64(bytes: Uint8ClampedArray | Uint8Array): string {
  let out = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    out += String.fromCharCode.apply(null, Array.from(bytes.subarray(i, i + chunk)) as unknown as number[]);
  }
  return btoa(out);
}

function captureReadback(frame: number): string {
  compositeFrame(frame);
  return composite.toDataURL('image/png');
}

function frameRGBA64(frame: number): string {
  return bytesToBase64(frameRGBA(frame));
}

function glInfo() {
  const gl = (stage.getContext('webgl2') || stage.getContext('webgl')) as WebGLRenderingContext | null;
  if (!gl) return { renderer: 'no-gl', vendor: 'no-gl', version: 'no-gl' };
  const ext = gl.getExtension('WEBGL_debug_renderer_info');
  return {
    renderer: ext ? String(gl.getParameter(ext.UNMASKED_RENDERER_WEBGL)) : String(gl.getParameter(gl.RENDERER)),
    vendor: ext ? String(gl.getParameter(ext.UNMASKED_VENDOR_WEBGL)) : String(gl.getParameter(gl.VENDOR)),
    version: String(gl.getParameter(gl.VERSION)),
  };
}

const api = {
  width: WIDTH,
  height: HEIGHT,
  fps: FPS,
  durationS: DURATION_S,
  frames: FRAMES,
  markers: scene.markers,
  renderAt: (frame: number) => { scene.renderAt(frame); },
  frameHash,
  frameRGBA: (frame: number) => bytesToBase64(frameRGBA(frame)),
  frameRGBA64,
  captureReadback,
  glInfo,
  getLayout: () => lastLayout,
  dispose: () => scene.dispose(),
  helpers: { mulberry32, seededRandom, easeInOutCubic, easeOutCubic, smoothstep, clamp01, lerp },
};

async function boot() {
  const fonts = [
    '600 60px "IBM Plex Sans"',
    '500 36px "IBM Plex Mono"',
    '500 28px "IBM Plex Mono"',
  ];
  for (const font of fonts) await document.fonts.load(font, 'Ag 123 token layers');
  await document.fonts.ready;
  (window as any).__studio = api;
  (window as any).__studioReady = true;
  // Render frame 0 so the page is not blank before a seek.
  scene.renderAt(0);
}

boot().catch((err) => {
  (window as any).__studioError = String(err);
  (window as any).__studioReady = false;
});
