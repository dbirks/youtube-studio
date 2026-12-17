// Effective-CPU probe: 8 worker threads busy-spin for ~1 s wall each while
// the main thread measures total process CPU time. Distinguishes affinity
// (bwrap+taskset), cfs quota (docker --cpus) and unconstrained hosts; a
// single-threaded probe cannot. NOTE: process.cpuUsage() is process-wide
// (all threads), so it must be sampled once around the whole batch.
// Prints one JSON line: {wallMs, cpuMs, effectiveCpus}.
import { Worker, isMainThread } from 'node:worker_threads';

if (!isMainThread) {
  const end = Date.now() + 1000;
  let x = 0;
  while (Date.now() < end) x += Math.sqrt(x + 1);
  process.exit(0);
}

const wallStart = Date.now();
const cpuStart = process.cpuUsage();
await Promise.all(Array.from({ length: 8 }, () => new Promise((resolve) => {
  const w = new Worker(new URL(import.meta.url), {});
  w.on('exit', resolve);
  w.on('error', resolve);
})));
const wallMs = Date.now() - wallStart;
const cpu = process.cpuUsage(cpuStart);
const cpuMs = Math.round((cpu.user + cpu.system) / 1000);
console.log(JSON.stringify({ wallMs, cpuMs, effectiveCpus: +(cpuMs / wallMs).toFixed(2) }));
