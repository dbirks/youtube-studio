import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import {
  cleanupStaleWorkDirs,
  readWorkerProgress,
  WORKER_PROGRESS_FILE,
  writeHeartbeat,
  writeProgressFile,
} from "../build/heartbeat.js";
import { makeSpool } from "./helpers.mjs";

test("heartbeat writes atomic timestamped frame progress", async () => {
  const spool = makeSpool("heartbeat");
  const work = path.join(spool, ".work", "job-heartbeat-test");
  fs.mkdirSync(work, { recursive: true });
  writeHeartbeat(work, 3, 12);
  const first = JSON.parse(fs.readFileSync(path.join(work, "progress.json"), "utf8"));
  assert.equal(first.frames_done, 3);
  assert.equal(first.frames_total, 12);
  assert.ok(Number.isFinite(Date.parse(first.timestamp)));

  await new Promise((resolve) => setTimeout(resolve, 10));
  writeHeartbeat(work, 4, 12);
  const second = JSON.parse(fs.readFileSync(path.join(work, "progress.json"), "utf8"));
  assert.equal(second.frames_done, 4);
  assert.notEqual(second.timestamp, first.timestamp);
  assert.deepEqual(
    fs.readdirSync(work).filter((name) => name.endsWith(".tmp")),
    [],
    "heartbeat temporary files are renamed away",
  );

  const staging = path.join(spool, "out", ".tmp-job-heartbeat-test");
  writeProgressFile(path.join(staging, WORKER_PROGRESS_FILE), 7, 12);
  assert.deepEqual(readWorkerProgress(staging), { frames_done: 7, frames_total: 12 });
});

test("startup cleanup removes stale workspaces but preserves active jobs", () => {
  const spool = makeSpool("heartbeat-cleanup");
  const workRoot = path.join(spool, ".work");
  const stale = path.join(workRoot, "stale-job-deadbeef");
  const live = path.join(workRoot, "live-job-cafebabe");
  fs.mkdirSync(stale, { recursive: true });
  fs.mkdirSync(live, { recursive: true });
  fs.writeFileSync(path.join(stale, "progress.json"), "stale");
  fs.writeFileSync(path.join(live, "progress.json"), "live");

  cleanupStaleWorkDirs(spool, new Set(["live-job"]));
  assert.equal(fs.existsSync(stale), false);
  assert.equal(fs.existsSync(live), true);

  cleanupStaleWorkDirs(spool);
  assert.equal(fs.existsSync(live), false);
});
