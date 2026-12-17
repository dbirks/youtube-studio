// Job data contract, deterministic frame sampling and motion reporting.

import type { CaptionCue } from "./captions.js";
import type { PaletteInput } from "./types.js";

export interface JobScene {
  id: string;
  title: string;
  start_ms: number;
  end_ms: number;
}

export interface JobJson {
  mode: "preview" | "final";
  duration_ms: number;
  seed: number;
  scenes: JobScene[];
  cues: CaptionCue[];
  markers: Record<string, number>;
  palette?: PaletteInput;
  frames_ms?: number[];
  poster_ms?: number;
}

export function frameCount(durationMs: number, fps: number): number {
  return Math.max(1, Math.round((durationMs / 1000) * fps));
}

function frameFromMs(ms: number, fps: number, frames: number): number {
  return Math.max(0, Math.min(frames - 1, Math.round((ms * fps) / 1000)));
}

function uniqueSorted(list: number[]): number[] {
  return [...new Set(list)].sort((a, b) => a - b);
}

export function previewFrameList(job: JobJson, fps: number): number[] {
  const frames = frameCount(job.duration_ms, fps);
  if (job.frames_ms && job.frames_ms.length > 0) {
    return uniqueSorted(job.frames_ms.map((ms) => frameFromMs(ms, fps, frames)));
  }
  const count = Math.min(8, frames);
  const list: number[] = [];
  for (let i = 0; i < count; i++) {
    list.push(Math.min(frames - 1, Math.max(0, Math.floor(((i + 0.5) / count) * frames))));
  }
  return uniqueSorted(list);
}

export function sampledFrameList(
  job: JobJson,
  mode: "preview" | "final",
  fps: number,
  intervalMs = 1000,
): number[] {
  const frames = frameCount(job.duration_ms, fps);
  if (job.frames_ms && job.frames_ms.length > 0) {
    return uniqueSorted(job.frames_ms.map((ms) => frameFromMs(ms, fps, frames)));
  }
  if (mode === "preview") return previewFrameList(job, fps);
  const list: number[] = [];
  for (let ms = 0; ms < job.duration_ms; ms += intervalMs) {
    list.push(frameFromMs(ms, fps, frames));
  }
  list.push(frames - 1);
  return uniqueSorted(list);
}

export function motionFrameList(job: JobJson, fps: number, intervalMs = 500): number[] {
  const frames = frameCount(job.duration_ms, fps);
  const list: number[] = [];
  for (let ms = 0; ms < job.duration_ms; ms += intervalMs) {
    list.push(frameFromMs(ms, fps, frames));
  }
  list.push(frames - 1);
  return uniqueSorted(list);
}

export function posterFrame(job: JobJson, fps: number): number {
  const frames = frameCount(job.duration_ms, fps);
  if (job.poster_ms !== undefined) return frameFromMs(job.poster_ms, fps, frames);
  return Math.max(0, Math.min(frames - 1, Math.round(frames * 0.4)));
}

export interface MotionSample {
  frame: number;
  t_ms: number;
  hash: string;
  changed: boolean;
}

export interface MotionReport {
  interval_ms: number;
  samples: MotionSample[];
  longest_static_ms: number;
  ok: boolean;
  problems: string[];
}

export function computeMotionReport(
  job: JobJson,
  fps: number,
  hashes: Map<number, string>,
  intervalMs = 500,
): MotionReport {
  const frames = [...hashes.keys()].sort((a, b) => a - b);
  const samples: MotionSample[] = [];
  let prevHash: string | null = null;
  let lastChangeMs = 0;
  let longestStatic = 0;
  for (const frame of frames) {
    const hash = hashes.get(frame) ?? "";
    const tMs = Math.min(job.duration_ms, (frame * 1000) / fps);
    const changed = prevHash !== null && hash !== prevHash;
    if (prevHash === null) {
      lastChangeMs = 0;
    } else if (changed) {
      longestStatic = Math.max(longestStatic, tMs - lastChangeMs);
      lastChangeMs = tMs;
    } else {
      longestStatic = Math.max(longestStatic, tMs - lastChangeMs);
    }
    samples.push({ frame, t_ms: tMs, hash, changed });
    prevHash = hash;
  }
  if (frames.length > 0) {
    longestStatic = Math.max(longestStatic, job.duration_ms - lastChangeMs);
  }
  const ok = longestStatic <= 6000;
  return {
    interval_ms: intervalMs,
    samples,
    longest_static_ms: Math.max(0, Math.round(longestStatic)),
    ok,
    problems: ok ? [] : [`no visible change for ${Math.round(longestStatic)} ms (> 6000 ms)`],
  };
}
