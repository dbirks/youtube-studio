// Host-side job reading, validation, hashing and deterministic stored-result checks.

import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import type { JobJson } from "./shared/job.js";

export interface InputHashes {
  job_json: string;
  scene_ts: string;
  narration_wav: string;
  assets: Record<string, string>;
}

export interface JobRead {
  jobId: string;
  dir: string;
  job: JobJson;
  hashes: InputHashes;
  inputSha256: string;
  sceneSource: string;
  assets: string[];
  assetsDir: string | null;
  narrationPath: string;
  scenePath: string;
  jobPath: string;
}

const HEX_COLOR = /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;
const JOB_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;

export class JobValidationError extends Error {
  readonly code = "invalid_job";
  constructor(message: string) {
    super(message);
  }
}

export function sha256File(file: string): string {
  const hash = createHash("sha256");
  hash.update(fs.readFileSync(file));
  return hash.digest("hex");
}

export function sha256Data(data: string | Buffer): string {
  return createHash("sha256").update(data).digest("hex");
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isFiniteNumber(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

function requireString(obj: Record<string, unknown>, key: string, where: string): string {
  const v = obj[key];
  if (typeof v !== "string" || v.length === 0)
    throw new JobValidationError(`${where}.${key} must be a non-empty string`);
  return v;
}

function requireInt(
  obj: Record<string, unknown>,
  key: string,
  where: string,
  min: number,
  max: number,
): number {
  const v = obj[key];
  if (!isFiniteNumber(v) || Math.floor(v) !== v || v < min || v > max) {
    throw new JobValidationError(`${where}.${key} must be an integer in [${min}, ${max}]`);
  }
  return v;
}

function requireTime(
  obj: Record<string, unknown>,
  key: string,
  where: string,
  max: number,
): number {
  const v = obj[key];
  if (!isFiniteNumber(v) || v < 0 || v > max) {
    throw new JobValidationError(`${where}.${key} must be a number in [0, ${max}]`);
  }
  return v;
}

export function validateJob(raw: unknown): JobJson {
  if (!isRecord(raw)) throw new JobValidationError("job.json must be a JSON object");
  const mode = raw.mode;
  if (mode !== "preview" && mode !== "final") {
    throw new JobValidationError('job.json mode must be "preview" or "final"');
  }
  const duration_ms = requireInt(raw, "duration_ms", "job.json", 100, 120000);
  if (!isFiniteNumber(raw.seed))
    throw new JobValidationError("job.json seed must be a finite number");
  const seed = raw.seed;
  if (!Array.isArray(raw.scenes) || raw.scenes.length === 0) {
    throw new JobValidationError("job.json scenes must be a non-empty array");
  }
  const sceneIds = new Set<string>();
  const scenes = raw.scenes.map((s, idx) => {
    if (!isRecord(s)) throw new JobValidationError(`scenes[${idx}] must be an object`);
    const id = requireString(s, "id", `scenes[${idx}]`);
    if (sceneIds.has(id)) throw new JobValidationError(`duplicate scene id "${id}"`);
    sceneIds.add(id);
    const title = requireString(s, "title", `scenes[${idx}]`);
    const start_ms = requireTime(s, "start_ms", `scenes[${idx}]`, duration_ms);
    const end_ms = requireTime(s, "end_ms", `scenes[${idx}]`, duration_ms);
    if (end_ms <= start_ms)
      throw new JobValidationError(`scenes[${idx}].end_ms must be greater than start_ms`);
    return { id, title, start_ms, end_ms };
  });
  if (!Array.isArray(raw.cues)) throw new JobValidationError("job.json cues must be an array");
  const cues = raw.cues.map((c, idx) => {
    if (!isRecord(c)) throw new JobValidationError(`cues[${idx}] must be an object`);
    const start_ms = requireTime(c, "start_ms", `cues[${idx}]`, duration_ms);
    const end_ms = requireTime(c, "end_ms", `cues[${idx}]`, duration_ms);
    if (end_ms <= start_ms)
      throw new JobValidationError(`cues[${idx}].end_ms must be greater than start_ms`);
    const text = requireString(c, "text", `cues[${idx}]`);
    return { start_ms, end_ms, text };
  });
  if (!isRecord(raw.markers)) throw new JobValidationError("job.json markers must be an object");
  const markers: Record<string, number> = {};
  for (const [name, value] of Object.entries(raw.markers)) {
    if (!name) throw new JobValidationError("marker names must be non-empty");
    if (!isFiniteNumber(value) || value < 0 || value > duration_ms) {
      throw new JobValidationError(`markers["${name}"] must be a number in [0, ${duration_ms}]`);
    }
    markers[name] = value;
  }
  const palette = raw.palette;
  if (palette !== undefined) {
    if (!isRecord(palette)) throw new JobValidationError("job.json palette must be an object");
    for (const [key, value] of Object.entries(palette)) {
      if (!["bg", "lavender", "text", "muted", "ink", "accent"].includes(key)) {
        throw new JobValidationError(`palette token "${key}" is not supported`);
      }
      if (typeof value !== "string" || !HEX_COLOR.test(value)) {
        throw new JobValidationError(`palette.${key} must be a hex color like #120a1f`);
      }
    }
  }
  let frames_ms: number[] | undefined;
  if (raw.frames_ms !== undefined) {
    if (
      !Array.isArray(raw.frames_ms) ||
      raw.frames_ms.some((v) => !isFiniteNumber(v) || v < 0 || v > duration_ms)
    ) {
      throw new JobValidationError(
        "job.json frames_ms must be an array of times in [0, duration_ms]",
      );
    }
    frames_ms = raw.frames_ms as number[];
  }
  let poster_ms: number | undefined;
  if (raw.poster_ms !== undefined) {
    if (!isFiniteNumber(raw.poster_ms) || raw.poster_ms < 0 || raw.poster_ms > duration_ms) {
      throw new JobValidationError("job.json poster_ms must be a number in [0, duration_ms]");
    }
    poster_ms = raw.poster_ms;
  }
  return {
    mode,
    duration_ms,
    seed,
    scenes,
    cues,
    markers,
    palette: palette as JobJson["palette"],
    frames_ms,
    poster_ms,
  };
}

function listAssets(assetsDir: string): string[] {
  const out: string[] = [];
  const walk = (dir: string, rel: string): void => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (entry.isSymbolicLink()) continue;
      const full = path.join(dir, entry.name);
      const nextRel = rel ? `${rel}/${entry.name}` : entry.name;
      if (entry.isDirectory()) walk(full, nextRel);
      else if (entry.isFile()) out.push(nextRel);
    }
  };
  walk(assetsDir, "");
  return out.sort();
}

export function computeInputSha(hashes: InputHashes): string {
  return sha256Data(
    JSON.stringify({
      job_json: hashes.job_json,
      scene_ts: hashes.scene_ts,
      narration_wav: hashes.narration_wav,
      assets: hashes.assets,
    }),
  );
}

export function readJobInput(jobDir: string, jobId: string): JobRead {
  if (!JOB_ID.test(jobId))
    throw new JobValidationError(`job_id "${jobId}" is not a safe directory name`);
  const dir = path.resolve(jobDir);
  if (!fs.existsSync(dir) || !fs.statSync(dir).isDirectory()) {
    throw new JobValidationError(`job directory ${dir} is missing`);
  }
  const jobPath = path.join(dir, "job.json");
  const scenePath = path.join(dir, "scene.ts");
  const narrationPath = path.join(dir, "narration.wav");
  for (const [name, file] of [
    ["job.json", jobPath],
    ["scene.ts", scenePath],
    ["narration.wav", narrationPath],
  ] as [string, string][]) {
    if (!fs.existsSync(file) || !fs.statSync(file).isFile()) {
      throw new JobValidationError(`required input ${name} is missing`);
    }
  }
  let raw: unknown;
  try {
    raw = JSON.parse(fs.readFileSync(jobPath, "utf8"));
  } catch (err) {
    throw new JobValidationError(
      `job.json is not valid JSON: ${err instanceof Error ? err.message : String(err)}`,
    );
  }
  const job = validateJob(raw);
  const sceneSource = fs.readFileSync(scenePath, "utf8");
  const assetsDir = path.join(dir, "assets");
  const hasAssetsDir = fs.existsSync(assetsDir) && fs.statSync(assetsDir).isDirectory();
  const assets = hasAssetsDir ? listAssets(assetsDir) : [];
  const hashes: InputHashes = {
    job_json: sha256File(jobPath),
    scene_ts: sha256Data(sceneSource),
    narration_wav: sha256File(narrationPath),
    assets: Object.fromEntries(assets.map((rel) => [rel, sha256File(path.join(assetsDir, rel))])),
  };
  return {
    jobId,
    dir,
    job,
    hashes,
    inputSha256: computeInputSha(hashes),
    sceneSource,
    assets,
    assetsDir: hasAssetsDir ? assetsDir : null,
    narrationPath,
    scenePath,
    jobPath,
  };
}
