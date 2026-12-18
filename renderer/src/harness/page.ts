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
  fadeBehindCaptions,
  layoutCaptions,
} from "../shared/captions.js";
import { createPalette } from "../shared/colors.js";
import type { PaletteInput } from "../shared/types.js";
import { analyzeFrame, type LayoutFrameReport } from "./analyze.js";
import { hashCaptions, hashSceneState } from "./state-hash.js";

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
  groupObjects: GeometryBlock[];
  arrowObstacles: ArrowObstacle[];
}

interface StudioApi {
  meta(): Record<string, unknown>;
  renderAndCapture(
    frame: number,
    options: { scale: number; analyze: boolean; pixelSkip?: boolean },
  ): Promise<{ png: string | null; same?: boolean; report?: LayoutFrameReport }>;
  motionAt(frame: number): string;
  fingerprintCurrent(): string;
  profile(): Record<string, number>;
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

  const newKit = () =>
    createKit({
      width: WIDTH,
      height: HEIGHT,
      fps: FPS,
      duration_ms: job.duration_ms,
      seed: job.seed,
      palette,
      markers: job.markers ?? {},
      cues: job.cues ?? [],
    });

  (globalThis as unknown as { defineScene: typeof kitDefineScene }).defineScene = kitDefineScene;
  const sceneSpecifier = "/scene/scene.js";
  const sceneModule = (await import(sceneSpecifier)) as { default?: SceneDefinition };
  const definition = sceneModule.default;
  if (definition?.__studioScene !== true || typeof definition.build !== "function") {
    throw new Error(
      "scene contract error: scene.ts must export default defineScene((k) => { ...; return (t) => { ... } })",
    );
  }
  function build(kit: SceneKit): SceneUpdate {
    let update: SceneUpdate;
    try {
      update = (definition as SceneDefinition).build(kit);
    } catch (err) {
      throw new Error(`scene build error: ${errorMessage(err)}`);
    }
    if (typeof update !== "function") {
      throw new Error(
        "scene contract error: defineScene callback must return an update(t_ms) function",
      );
    }
    return update;
  }
  let { kit, runtime } = newKit();
  runtime.setUpdate(build(kit));
  if (runtime.usesShots()) {
    // Planning the camera runs the scene to its end, so the frames come from a fresh copy.
    let plan: ReturnType<typeof runtime.planShots>;
    try {
      plan = runtime.planShots();
    } catch (err) {
      throw new Error(`scene runtime error while planning the camera: ${errorMessage(err)}`);
    }
    runtime.dispose();
    ({ kit, runtime } = newKit());
    runtime.setUpdate(build(kit));
    if (plan) runtime.useShotPlan(plan);
  }

  const baseCanvas = mkCanvas(WIDTH, HEIGHT);
  const baseCtx = readContext2d(baseCanvas, "base");
  const composite = mkCanvas(WIDTH, HEIGHT);
  const compositeCtx = readContext2d(composite, "composite");
  const small = mkCanvas(270, 480);
  const smallCtx = readContext2d(small, "fingerprint");
  const scaled = mkCanvas(Math.round(WIDTH / 2), Math.round(HEIGHT / 2));
  const scaledCtx = context2d(scaled, "scaled");

  let state: RenderState | null = null;

  interface FullRenderRecord {
    overlayItems: OverlayItem[];
    captions: CaptionItem[];
    geometryBlocks: GeometryBlock[];
    groupObjects: GeometryBlock[];
    arrowObstacles: ArrowObstacle[];
  }
  let lastFull: FullRenderRecord | null = null;
  let prevSceneHash: string | null = null;
  let prevOverlayHash: string | null = null;
  let prevCaptionHash: string | null = null;
  let baseMatchesComposite = false;
  let lastPixelHash: string | null = null;
  const prof = {
    update_ms: 0,
    hash_ms: 0,
    webgl_ms: 0,
    overlay_draw_ms: 0,
    composite_ms: 0,
    pixel_hash_ms: 0,
    png_ms: 0,
    analyze_ms: 0,
    fingerprint_ms: 0,
    full_frames: 0,
    skipped_frames: 0,
    same_frames: 0,
  };

  function errorMessage(err: unknown): string {
    if (err instanceof Error) return err.stack ?? err.message;
    return String(err);
  }

  function frameTime(frame: number): number {
    return Math.min(Math.max(0, frame) * (1000 / FPS), job.duration_ms);
  }

  /** Close shots run on below the picture: they fade out before the captions begin. */
  function fadesOut(): boolean {
    return (job.cues ?? []).length > 0 && runtime.usesShots();
  }

  /** The picture without words, as the contrast of the words is measured against it. */
  function drawBase(): void {
    baseCtx.globalCompositeOperation = "copy";
    baseCtx.drawImage(stage, 0, 0);
    baseCtx.globalCompositeOperation = "source-over";
    if (fadesOut()) fadeBehindCaptions(baseCtx, palette.resolve("bg"));
  }

  function renderState(frame: number, needBase: boolean): RenderState & { skipped: boolean } {
    const forceFull =
      (window as unknown as { __studioForceFull?: boolean }).__studioForceFull === true;
    const safeFrame = Math.max(0, Math.min(frames - 1, Math.floor(frame)));
    const tMs = frameTime(safeFrame);
    let mark = performance.now();
    let sceneHash: string;
    let captions: CaptionItem[];
    let captionHash: string;
    let overlayHash: string;
    try {
      runtime.beginFrame(tMs);
      prof.update_ms += performance.now() - mark;
      mark = performance.now();
      sceneHash = hashSceneState(kit.scene, kit.camera);
      captions = layoutCaptions(overlayCtx, job.cues ?? [], tMs, palette, { width: WIDTH });
      captionHash = hashCaptions(captions);
      overlayHash = runtime.hashOverlayState();
      prof.hash_ms += performance.now() - mark;
    } catch (err) {
      throw new Error(
        `scene runtime error at frame ${safeFrame} (${Math.round(tMs)} ms): ${errorMessage(err)}`,
      );
    }
    // A lost context draws nothing and throws nothing: the rest of the video would be black.
    if (renderer.getContext().isContextLost()) {
      throw new Error(`webgl context lost at frame ${safeFrame} (${Math.round(tMs)} ms)`);
    }
    const unchanged =
      !forceFull &&
      lastFull !== null &&
      sceneHash === prevSceneHash &&
      overlayHash === prevOverlayHash &&
      captionHash === prevCaptionHash;
    prevSceneHash = sceneHash;
    prevOverlayHash = overlayHash;
    prevCaptionHash = captionHash;
    if (unchanged && lastFull) {
      // Scene graph, camera, overlay items and captions are all unchanged: the
      // composited picture is identical to the previous frame's, so keep the
      // previous canvases and let the worker reuse the previous frame's bytes.
      prof.skipped_frames++;
      if (needBase && !baseMatchesComposite) {
        drawBase();
        baseMatchesComposite = true;
      }
      const reused = lastFull;
      return {
        frame: safeFrame,
        tMs,
        overlayItems: reused.overlayItems,
        captions: reused.captions,
        geometryBlocks: reused.geometryBlocks,
        groupObjects: reused.groupObjects,
        arrowObstacles: reused.arrowObstacles,
        skipped: true,
      };
    }
    mark = performance.now();
    try {
      renderer.render(kit.scene, kit.camera);
    } catch (err) {
      throw new Error(
        `scene runtime error at frame ${safeFrame} (${Math.round(tMs)} ms): ${errorMessage(err)}`,
      );
    }
    prof.webgl_ms += performance.now() - mark;
    if (renderer.getContext().isContextLost()) {
      throw new Error(`webgl context lost at frame ${safeFrame} (${Math.round(tMs)} ms)`);
    }
    mark = performance.now();
    overlayCtx.clearRect(0, 0, WIDTH, HEIGHT);
    const captionBounds = captions.map((c) => c.bounds);
    const overlayResult = runtime.drawOverlay(overlayCtx, tMs, captionBounds);
    drawCaptions(overlayCtx, captions);
    prof.overlay_draw_ms += performance.now() - mark;
    mark = performance.now();
    compositeCtx.globalCompositeOperation = "copy";
    if (needBase) {
      drawBase();
      compositeCtx.drawImage(baseCanvas, 0, 0);
      compositeCtx.globalCompositeOperation = "source-over";
    } else {
      compositeCtx.drawImage(stage, 0, 0);
      compositeCtx.globalCompositeOperation = "source-over";
      if (fadesOut()) fadeBehindCaptions(compositeCtx, palette.resolve("bg"));
    }
    compositeCtx.drawImage(overlay, 0, 0);
    prof.composite_ms += performance.now() - mark;
    baseMatchesComposite = needBase;
    lastFull = {
      overlayItems: overlayResult.items,
      captions,
      geometryBlocks: overlayResult.geometryBlocks,
      groupObjects: overlayResult.groupObjects,
      arrowObstacles: overlayResult.arrowObstacles,
    };
    prof.full_frames++;
    return {
      frame: safeFrame,
      tMs,
      overlayItems: overlayResult.items,
      captions,
      geometryBlocks: overlayResult.geometryBlocks,
      groupObjects: overlayResult.groupObjects,
      arrowObstacles: overlayResult.arrowObstacles,
      skipped: false,
    };
  }

  function fingerprint(): string {
    const mark = performance.now();
    smallCtx.imageSmoothingEnabled = true;
    smallCtx.globalCompositeOperation = "copy";
    smallCtx.drawImage(composite, 0, 0, 270, 480);
    const hash = fnvHash(smallCtx.getImageData(0, 0, 270, 480).data);
    prof.fingerprint_ms += performance.now() - mark;
    return hash;
  }

  /** Full-resolution fingerprint of the composited frame (identical-pixel skip). */
  function hashCompositePixels(): string {
    const data = compositeCtx.getImageData(0, 0, WIDTH, HEIGHT).data;
    let h1 = 0x811c9dc5;
    let h2 = 0x01000193;
    if (data.byteOffset % 4 === 0) {
      const u32 = new Uint32Array(data.buffer, data.byteOffset, data.length >> 2);
      for (let i = 0; i < u32.length; i++) {
        const v = u32[i];
        h1 = Math.imul(h1 ^ v, 0x01000193);
        h2 = Math.imul(h2 ^ ((v >>> 16) | (v << 16)), 0x811c9dc5);
      }
    } else {
      for (let i = 0; i < data.length; i += 4) {
        const v = data[i] + (data[i + 1] << 8) + (data[i + 2] << 16) + (data[i + 3] << 24);
        h1 = Math.imul(h1 ^ v, 0x01000193);
        h2 = Math.imul(h2 ^ (v >>> 16), 0x811c9dc5);
      }
    }
    return (
      `00000000${(h1 >>> 0).toString(16)}`.slice(-8) +
      `00000000${(h2 >>> 0).toString(16)}`.slice(-8)
    );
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
    async renderAndCapture(
      frame: number,
      options: { scale: number; analyze: boolean; pixelSkip?: boolean },
    ) {
      const next = renderState(frame, options.analyze);
      state = next;
      if (next.skipped && lastFull) {
        // Picture identical to the previous frame: no PNG, worker reuses prior bytes.
        let report: LayoutFrameReport | undefined;
        if (options.analyze) {
          const mark = performance.now();
          report = analyzeFrame({
            width: WIDTH,
            height: HEIGHT,
            frame: next.frame,
            t_ms: next.tMs,
            overlayItems: lastFull.overlayItems,
            captions: lastFull.captions,
            geometryBlocks: lastFull.geometryBlocks,
            groupObjects: lastFull.groupObjects,
            arrowObstacles: lastFull.arrowObstacles,
            baseCtx: baseCtx,
            compositeCtx: compositeCtx,
            palette,
          });
          report.shot = runtime.shotIndex(next.tMs) ?? undefined;
          prof.analyze_ms += performance.now() - mark;
        }
        return report ? { png: null, same: true, report } : { png: null, same: true };
      }
      let same = false;
      if (options.pixelSkip) {
        const mark = performance.now();
        const fullHash = hashCompositePixels();
        prof.pixel_hash_ms += performance.now() - mark;
        same = lastPixelHash !== null && fullHash === lastPixelHash;
        lastPixelHash = fullHash;
        if (same) prof.same_frames++;
      }
      const pngMark = performance.now();
      const png = same ? null : scalePng(options.scale);
      prof.png_ms += performance.now() - pngMark;
      if (!options.analyze) return { png, same };
      const analyzeMark = performance.now();
      const report = analyzeFrame({
        width: WIDTH,
        height: HEIGHT,
        frame: next.frame,
        t_ms: next.tMs,
        overlayItems: next.overlayItems,
        captions: next.captions,
        geometryBlocks: next.geometryBlocks,
        groupObjects: next.groupObjects,
        arrowObstacles: next.arrowObstacles,
        baseCtx: baseCtx,
        compositeCtx: compositeCtx,
        palette,
      });
      report.shot = runtime.shotIndex(next.tMs) ?? undefined;
      prof.analyze_ms += performance.now() - analyzeMark;
      return { png, same, report };
    },
    motionAt(frame: number): string {
      state = renderState(frame, false);
      return fingerprint();
    },
    fingerprintCurrent(): string {
      return fingerprint();
    },
    profile(): Record<string, number> {
      return { ...prof };
    },
    glInfo,
    audit(): { cspViolations: string[]; pageErrors: string[] } {
      return { cspViolations, pageErrors };
    },
    dispose(): void {
      renderer.dispose();
      runtime.dispose();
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
  // The boot warm-up render must not make the worker's first capture look
  // "unchanged": there are no previous bytes to reuse yet.
  lastFull = null;
  prevSceneHash = null;
  prevOverlayHash = null;
  prevCaptionHash = null;
  baseMatchesComposite = false;
}

const win = window as unknown as { __studioReady?: boolean; __studioError?: string };
boot().catch((err) => {
  win.__studioError = err instanceof Error ? (err.stack ?? err.message) : String(err);
  win.__studioReady = false;
});
