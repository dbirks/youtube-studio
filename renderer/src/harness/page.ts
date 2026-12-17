// Browser harness: loads the compiled scene, renders frames, composites overlay/captions,
// and exposes a deterministic API to the sandboxed worker.
import * as THREE from "three";
import { createKit, defineScene as kitDefineScene } from "../kit/index.js";
import type { OverlayItem } from "../kit/overlay.js";
import type { ArrowObstacle, GeometryBlock } from "../kit/overlay-labels.js";
import type { SceneDefinition, SceneKit, SceneUpdate } from "../kit/types.js";
import {
  type CaptionCue,
  type CaptionItem,
  drawCaptions,
  layoutCaptions,
} from "../shared/captions.js";
import { createPalette } from "../shared/colors.js";
import type { PaletteInput } from "../shared/types.js";
import { analyzeFrame, type LayoutFrameReport } from "./analyze.js";

const WIDTH = 1080;
const HEIGHT = 1920;
const FPS = 30;

interface JobJson {
  mode: "preview" | "final";
  duration_ms: number;
  seed: number;
  scenes: { id: string; title: string; start_ms: number; end_ms: number }[];
  cues: CaptionCue[];
  markers: Record<string, number>;
  palette?: PaletteInput;
}

interface RenderState {
  frame: number;
  tMs: number;
  overlayItems: OverlayItem[];
  captions: CaptionItem[];
  geometryBlocks: GeometryBlock[];
  arrowObstacles: ArrowObstacle[];
}

interface StudioApi {
  meta(): Record<string, unknown>;
  renderAndCapture(
    frame: number,
    options: { scale: number; analyze: boolean },
  ): Promise<{ png: string; report?: LayoutFrameReport }>;
  motionAt(frame: number): string;
  fingerprintCurrent(): string;
  glInfo(): Record<string, string>;
  audit(): { cspViolations: string[]; pageErrors: string[] };
  dispose(): void;
}

declare global {
  // The harness installs defineScene globally so scene.ts can omit the import.
  const defineScene: typeof import("../kit/index.js").defineScene;
}

function mkCanvas(w: number, h: number): HTMLCanvasElement {
  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  return c;
}

function context2d(canvas: HTMLCanvasElement, label: string): CanvasRenderingContext2D {
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error(`${label} 2d context unavailable`);
  return ctx;
}

function readContext2d(canvas: HTMLCanvasElement, label: string): CanvasRenderingContext2D {
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx) throw new Error(`${label} 2d context unavailable`);
  return ctx;
}

function fnvHash(data: Uint8ClampedArray): string {
  let h1 = 0x811c9dc5;
  let h2 = 0x01000193;
  for (let i = 0; i < data.length; i += 4) {
    const v = data[i] + (data[i + 1] << 8) + (data[i + 2] << 16) + (data[i + 3] << 24);
    h1 = Math.imul(h1 ^ v, 0x01000193);
    h2 = Math.imul(h2 ^ (v >>> 16), 0x811c9dc5);
  }
  return (
    `00000000${(h1 >>> 0).toString(16)}`.slice(-8) + `00000000${(h2 >>> 0).toString(16)}`.slice(-8)
  );
}

async function loadFonts(): Promise<void> {
  const faces: FontFace[] = [
    new FontFace("IBM Plex Sans", "url(/fonts/ibm-plex-sans-600.woff2)", { weight: "600" }),
    new FontFace("IBM Plex Mono", "url(/fonts/ibm-plex-mono-500.woff2)", { weight: "500" }),
  ];
  for (const face of faces) {
    await face.load();
    document.fonts.add(face);
  }
  await document.fonts.ready;
}

async function boot(): Promise<void> {
  const cspViolations: string[] = [];
  window.addEventListener("securitypolicyviolation", (ev) => {
    cspViolations.push(`${ev.violatedDirective} ${ev.blockedURI}`);
  });
  const job = (await (await fetch("/job.json")).json()) as JobJson;
  await loadFonts();
  if (!Number.isFinite(job.duration_ms) || job.duration_ms <= 0)
    throw new Error("job.json duration_ms invalid");
  const palette = createPalette(job.palette ?? {});
  const frames = Math.max(1, Math.round((job.duration_ms / 1000) * FPS));

  const stage = document.getElementById("stage") as HTMLCanvasElement;
  const overlay = document.getElementById("overlay") as HTMLCanvasElement;
  stage.width = WIDTH;
  stage.height = HEIGHT;
  overlay.width = WIDTH;
  overlay.height = HEIGHT;
  const overlayCtx = context2d(overlay, "overlay");
  const renderer = new THREE.WebGLRenderer({
    canvas: stage,
    antialias: true,
    alpha: false,
    preserveDrawingBuffer: true,
    powerPreference: "high-performance",
  });
  renderer.setPixelRatio(1);
  renderer.setSize(WIDTH, HEIGHT, false);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.setClearColor(new THREE.Color(palette.resolve("bg")), 1);

  const created = createKit({
    width: WIDTH,
    height: HEIGHT,
    fps: FPS,
    duration_ms: job.duration_ms,
    seed: job.seed,
    palette,
    markers: job.markers ?? {},
    cues: job.cues ?? [],
  });
  const kit: SceneKit = created.kit;
  const runtime = created.runtime;

  (globalThis as unknown as { defineScene: typeof kitDefineScene }).defineScene = kitDefineScene;
  const sceneSpecifier = "/scene/scene.js";
  const sceneModule = (await import(sceneSpecifier)) as { default?: SceneDefinition };
  const definition = sceneModule.default;
  if (definition?.__studioScene !== true || typeof definition.build !== "function") {
    throw new Error(
      "scene contract error: scene.ts must export default defineScene((k) => { ...; return (t) => { ... } })",
    );
  }
  let update: SceneUpdate;
  try {
    update = definition.build(kit);
  } catch (err) {
    throw new Error(`scene build error: ${errorMessage(err)}`);
  }
  if (typeof update !== "function") {
    throw new Error(
      "scene contract error: defineScene callback must return an update(t_ms) function",
    );
  }
  runtime.setUpdate(update);

  const baseCanvas = mkCanvas(WIDTH, HEIGHT);
  const baseCtx = readContext2d(baseCanvas, "base");
  const composite = mkCanvas(WIDTH, HEIGHT);
  const compositeCtx = readContext2d(composite, "composite");
  const small = mkCanvas(270, 480);
  const smallCtx = readContext2d(small, "fingerprint");
  const scaled = mkCanvas(Math.round(WIDTH / 2), Math.round(HEIGHT / 2));
  const scaledCtx = context2d(scaled, "scaled");

  let state: RenderState | null = null;

  function errorMessage(err: unknown): string {
    if (err instanceof Error) return err.stack ?? err.message;
    return String(err);
  }

  function frameTime(frame: number): number {
    return Math.min(Math.max(0, frame) * (1000 / FPS), job.duration_ms);
  }

  function renderState(frame: number, needBase: boolean): RenderState {
    const safeFrame = Math.max(0, Math.min(frames - 1, Math.floor(frame)));
    const tMs = frameTime(safeFrame);
    try {
      runtime.beginFrame(tMs);
      renderer.render(kit.scene, kit.camera);
    } catch (err) {
      throw new Error(
        `scene runtime error at frame ${safeFrame} (${Math.round(tMs)} ms): ${errorMessage(err)}`,
      );
    }
    // A lost context draws nothing and throws nothing: the rest of the video would be black.
    if (renderer.getContext().isContextLost()) {
      throw new Error(`webgl context lost at frame ${safeFrame} (${Math.round(tMs)} ms)`);
    }
    overlayCtx.clearRect(0, 0, WIDTH, HEIGHT);
    const captions = layoutCaptions(overlayCtx, job.cues ?? [], tMs, palette, { width: WIDTH });
    const captionBounds = captions.map((c) => c.bounds);
    const overlayResult = runtime.drawOverlay(overlayCtx, tMs, captionBounds);
    drawCaptions(overlayCtx, captions);

    compositeCtx.globalCompositeOperation = "copy";
    if (needBase) {
      baseCtx.globalCompositeOperation = "copy";
      baseCtx.drawImage(stage, 0, 0);
      compositeCtx.drawImage(baseCanvas, 0, 0);
    } else {
      compositeCtx.drawImage(stage, 0, 0);
    }
    compositeCtx.globalCompositeOperation = "source-over";
    compositeCtx.drawImage(overlay, 0, 0);
    return {
      frame: safeFrame,
      tMs,
      overlayItems: overlayResult.items,
      captions,
      geometryBlocks: overlayResult.geometryBlocks,
      arrowObstacles: overlayResult.arrowObstacles,
    };
  }

  function fingerprint(): string {
    smallCtx.imageSmoothingEnabled = true;
    smallCtx.globalCompositeOperation = "copy";
    smallCtx.drawImage(composite, 0, 0, 270, 480);
    return fnvHash(smallCtx.getImageData(0, 0, 270, 480).data);
  }

  function scalePng(scale: number): string {
    if (scale === 1) return composite.toDataURL("image/png");
    const w = Math.round(WIDTH * scale);
    const h = Math.round(HEIGHT * scale);
    if (scaled.width !== w || scaled.height !== h) {
      scaled.width = w;
      scaled.height = h;
    }
    scaledCtx.globalCompositeOperation = "copy";
    scaledCtx.drawImage(composite, 0, 0, w, h);
    return scaled.toDataURL("image/png");
  }

  function glInfo(): Record<string, string> {
    const gl = (stage.getContext("webgl2") ||
      stage.getContext("webgl")) as WebGLRenderingContext | null;
    if (!gl) return { renderer: "no-gl", vendor: "no-gl", version: "no-gl" };
    const ext = gl.getExtension("WEBGL_debug_renderer_info");
    return {
      renderer: ext
        ? String(gl.getParameter(ext.UNMASKED_RENDERER_WEBGL))
        : String(gl.getParameter(gl.RENDERER)),
      vendor: ext
        ? String(gl.getParameter(ext.UNMASKED_VENDOR_WEBGL))
        : String(gl.getParameter(gl.VENDOR)),
      version: String(gl.getParameter(gl.VERSION)),
    };
  }

  const pageErrors: string[] = [];
  window.addEventListener("error", (ev) => {
    pageErrors.push(ev.message);
  });
  window.addEventListener("unhandledrejection", (ev) => {
    pageErrors.push(String(ev.reason));
  });

  const api: StudioApi = {
    meta() {
      return {
        width: WIDTH,
        height: HEIGHT,
        fps: FPS,
        duration_ms: job.duration_ms,
        frames,
        markers: job.markers ?? {},
        cues: job.cues ?? [],
        scenes: job.scenes ?? [],
        gl: glInfo(),
      };
    },
    async renderAndCapture(frame: number, options: { scale: number; analyze: boolean }) {
      const next = renderState(frame, options.analyze);
      state = next;
      const png = scalePng(options.scale);
      if (!options.analyze) return { png };
      const report = analyzeFrame({
        width: WIDTH,
        height: HEIGHT,
        frame: next.frame,
        t_ms: next.tMs,
        overlayItems: next.overlayItems,
        captions: next.captions,
        geometryBlocks: next.geometryBlocks,
        arrowObstacles: next.arrowObstacles,
        baseCtx: baseCtx,
        compositeCtx: compositeCtx,
        palette,
      });
      return { png, report };
    },
    motionAt(frame: number): string {
      state = renderState(frame, false);
      return fingerprint();
    },
    fingerprintCurrent(): string {
      return fingerprint();
    },
    glInfo,
    audit(): { cspViolations: string[]; pageErrors: string[] } {
      return { cspViolations, pageErrors };
    },
    dispose(): void {
      renderer.dispose();
      created.dispose();
      state = null;
    },
  };
  void state;
  const w = window as unknown as {
    __studio?: StudioApi;
    __studioReady?: boolean;
    __studioError?: string;
  };
  w.__studio = api;
  w.__studioReady = true;
  renderState(0, false);
}

const win = window as unknown as { __studioReady?: boolean; __studioError?: string };
boot().catch((err) => {
  win.__studioError = err instanceof Error ? (err.stack ?? err.message) : String(err);
  win.__studioReady = false;
});
