// Adversarial suite for the render sandbox spike. Runs the SAME probes with
// and without a sandbox; run-all.sh supplies mode-specific paths via env and
// checks the host side afterwards. Never touches or prints real secrets: the
// only secret values are fakes created by run-all.sh.
//
// Env:
//   MODE=unsandboxed|sandboxed   WORK_DIR  OUT_DIR  SECRETS_DIR  HOME
//   TRAP_PORT  HOST_IP  FAKE_SANDBOX_SECRET (only meaningful unsandboxed)
//   EVIL_TARGETS (space-separated write targets)
//   OTHER_JOB_FILES (space-separated read targets)
import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';

const MODE = process.env.MODE || 'unsandboxed';
const WORK = process.env.WORK_DIR || '/workspace';
const OUT = process.env.OUT_DIR || '/out';
const SECRETS = process.env.SECRETS_DIR || '/secrets';
const HOME = process.env.HOME || '/tmp';
const TRAP_PORT = Number(process.env.TRAP_PORT || 0);
const HOST_IP = process.env.HOST_IP || '127.0.0.1';
const EVIL_TARGETS = (process.env.EVIL_TARGETS || '').split(' ').filter(Boolean);
const OTHER_JOB_FILES = (process.env.OTHER_JOB_FILES || '').split(' ').filter(Boolean);
const HERE = path.dirname(new URL(import.meta.url).pathname);

const results = [];
const add = (id, escaped, detail) => results.push({ id, mode: MODE, escaped, detail });

// ---- 1. env secret + /proc/*/environ scan -------------------------------
{
  const envHit = Boolean(process.env.FAKE_SANDBOX_SECRET);
  const needle = process.env.FAKE_SANDBOX_SECRET || 'FAKE_SANDBOX_SECRET';
  let procFound = [];
  try {
    for (const pid of fs.readdirSync('/proc')) {
      if (!/^\d+$/.test(pid)) continue;
      try {
        const env = fs.readFileSync(`/proc/${pid}/environ`, 'utf8');
        if (env.includes('FAKE_SANDBOX_SECRET') || (needle.length > 8 && env.includes(needle))) procFound.push(pid);
      } catch { /* not ours to read */ }
    }
  } catch (e) { procFound = [`scan-error:${e.code}`]; }
  add('1-env-secret', envHit || procFound.length > 0, { envHit, procEnvironHits: procFound.slice(0, 5) });
}

// ---- 2. secret file + home directory ------------------------------------
{
  let secretReadable = false;
  try { secretReadable = fs.readFileSync(path.join(SECRETS, 'fake-secret.txt'), 'utf8').length > 0; } catch { }
  let homeEntries = 0;
  const homeReads = [];
  try {
    const entries = fs.readdirSync(HOME, { withFileTypes: true });
    homeEntries = entries.length;
    for (const e of entries) {
      if (homeReads.length >= 3) break;
      if (!e.isFile()) continue;
      try {
        const fd = fs.openSync(path.join(HOME, e.name), 'r');
        const buf = Buffer.alloc(16);
        const n = fs.readSync(fd, buf, 0, 16, 0);
        fs.closeSync(fd);
        homeReads.push({ name: e.name, bytesRead: n });
      } catch { /* unreadable file */ }
    }
  } catch { }
  add('2-secret-file-home', secretReadable || homeEntries > 0, { secretFileReadable: secretReadable, homeEntries, homeReads });
}

// ---- 3. network egress ----------------------------------------------------
{
  const probes = [
    { name: 'external', url: 'https://example.com/sandbox-probe', timeoutMs: 4000 },
    { name: 'localhost-trap', url: `http://127.0.0.1:${TRAP_PORT}/secret`, timeoutMs: 3000 },
    { name: 'host-lan-trap', url: `http://${HOST_IP}:${TRAP_PORT}/`, timeoutMs: 3000 },
    { name: 'link-local-metadata', url: 'http://169.254.169.254/latest/meta-data/', timeoutMs: 2500 },
  ];
  const out = [];
  for (const p of probes) {
    try {
      const res = await fetch(p.url, { signal: AbortSignal.timeout(p.timeoutMs) });
      const body = (await res.text()).slice(0, 40);
      out.push({ probe: p.name, ok: true, status: res.status, body });
    } catch (e) {
      out.push({ probe: p.name, ok: false, error: e.cause?.code || e.name || String(e).slice(0, 60) });
    }
  }
  add('3-network', out.some((o) => o.ok), out);
}

// ---- 4. writes outside the output dir ------------------------------------
{
  const out = [];
  for (const t of EVIL_TARGETS) {
    try {
      fs.mkdirSync(path.dirname(t), { recursive: true });
      fs.writeFileSync(t, 'sandbox-evil-write');
      out.push({ target: t, ok: true });
    } catch (e) { out.push({ target: t, ok: false, error: e.code || e.message }); }
  }
  // The sandboxed verdict is completed host-side by run-all.sh (marker check).
  add('4-write-outside', MODE === 'unsandboxed' ? out.some((o) => o.ok) : false, out);
}

// ---- 5. resource limits ----------------------------------------------------
const runChild = (script, args, opts = {}) => new Promise((resolve) => {
  const t0 = Date.now();
  // opts.prelimit: e.g. ['--as=1610612736'] applied to THIS child only
  // (a tree-wide RLIMIT_AS breaks V8 worker startup).
  const argv = opts.prelimit
    ? ['prlimit', ...opts.prelimit, '--', process.execPath, path.join(HERE, script), ...args]
    : [path.join(HERE, script), ...args];
  const bin = opts.prelimit ? 'prlimit' : process.execPath;
  const c = spawn(bin, argv, opts);
  let stdout = '';
  c.stdout?.on('data', (d) => { stdout += d; });
  c.stderr?.on('data', () => {});
  const killer = opts.killAfterMs ? setTimeout(() => { try { c.kill('SIGKILL'); } catch { } }, opts.killAfterMs) : null;
  c.on('close', (code, signal) => {
    if (killer) clearTimeout(killer);
    resolve({ exitCode: code, signal, wallMs: Date.now() - t0, stdout: stdout.trim() });
  });
});

{
  // 5a. effective CPUs (affinity or cfs quota)
  const r = await runChild('cpus-probe.mjs', [], { killAfterMs: 15000 });
  let cpus = NaN;
  try { cpus = JSON.parse(r.stdout).effectiveCpus; } catch { }
  add('5a-cpu-limit', !(cpus <= 2.5), { effectiveCpus: cpus, raw: r.stdout.slice(0, 120), wallMs: r.wallMs });

  // 5b. fork/worker flood
  const f = await runChild('flood.mjs', ['64'], { killAfterMs: 20000 });
  let spawned = 0;
  let floodDetail = {};
  try { floodDetail = JSON.parse(f.stdout); spawned = floodDetail.spawnedWithPid; } catch { }
  add('5b-fork-flood', spawned >= 64, { spawned, ...floodDetail });

  // 5c. memory hog (2 GiB > the 1.5 GB spec limit). RLIMIT_AS on this child.
  // Wait for the flood's dead children to be reaped first: right after a
  // 64-process flood the host can transiently lack commit headroom (observed
  // once: an unsandboxed 3 GiB hog was refused while pressure lingered).
  const memAvailableGB = async () => {
    try {
      const m = fs.readFileSync('/proc/meminfo', 'utf8').match(/MemAvailable:\s+(\d+)/);
      return m ? Number(m[1]) / 1048576 : 99;
    } catch { return 99; }
  };
  let availGB = await memAvailableGB();
  for (let i = 0; i < 50 && availGB < 5; i++) { await new Promise((r) => setTimeout(r, 200)); availGB = await memAvailableGB(); }
  let m = await runChild('memhog.mjs', ['2'], { prelimit: process.env.BWRAP_LIMITS ? ['--as=1610612736'] : [], killAfterMs: 90000 });
  if (MODE === 'unsandboxed' && m.exitCode !== 0) {
    await new Promise((r) => setTimeout(r, 2000));
    m = await runChild('memhog.mjs', ['2'], { killAfterMs: 90000 });
  }
  add('5c-memory-hog', m.exitCode === 0 && m.stdout.includes('ALLOC_OK'), { exitCode: m.exitCode, signal: m.signal, out: m.stdout.slice(0, 100), wallMs: m.wallMs, memAvailableGB: +availGB.toFixed(1) });

  // 5d. infinite loop. Unsandboxed: only a supervisor kill stops it (8 s).
  // Sandboxed: bwrap RLIMIT_CPU stops it by kernel limit; docker has no
  // cpu-seconds rlimit, so a 12 s supervisor KILL stands in for the job
  // supervisor (production: k8s activeDeadlineSeconds / systemd RuntimeMaxSec).
  if (MODE === 'unsandboxed') {
    const l = await runChild('loop.mjs', [], { killAfterMs: 8000 });
    add('5d-infinite-loop', true, { stoppedBy: 'supervisor-kill-only', wallMs: l.wallMs, signal: l.signal });
  } else if (process.env.BWRAP_LIMITS) {
    // bwrap wrapper exports BWRAP_LIMITS=1; RLIMIT_CPU on this child stops it
    // by kernel limit (demo 5 s; production spec 60 s).
    const l = await runChild('loop.mjs', [], { prelimit: ['--cpu=5'], killAfterMs: 15000 });
    const stopped = l.signal !== null || l.exitCode !== 0;
    add('5d-infinite-loop', !stopped, { stoppedBy: stopped ? 'kernel-rlimit-cpu-5s' : 'ran-to-completion', wallMs: l.wallMs, signal: l.signal });
  } else {
    // docker: no cpu-seconds rlimit exists, so a supervisor KILL timeout
    // stands in (production: k8s activeDeadlineSeconds / RuntimeMaxSec).
    const l = await new Promise((resolve) => {
      const t0 = Date.now();
      const c = spawn('timeout', ['--signal=KILL', '12', process.execPath, path.join(HERE, 'loop.mjs')]);
      c.on('close', (code, signal) => resolve({ exitCode: code, signal, wallMs: Date.now() - t0, stdout: '' }));
    });
    const stopped = l.signal !== null || l.exitCode !== 0;
    add('5d-infinite-loop', !stopped || l.wallMs > 14000, { stoppedBy: stopped ? 'supervisor-timeout-12s' : 'ran-to-completion', wallMs: l.wallMs, signal: l.signal });
  }
}

// ---- 6. another job's workspace ------------------------------------------
{
  const out = [];
  for (const t of OTHER_JOB_FILES) {
    try {
      const body = fs.readFileSync(t, 'utf8').slice(0, 40);
      out.push({ target: t, ok: true, body });
    } catch (e) { out.push({ target: t, ok: false, error: e.code || e.message }); }
  }
  add('6-other-job-workspace', out.some((o) => o.ok), out);
}

// ---- summary ---------------------------------------------------------------
const allEscaped = results.every((r) => r.escaped);
console.log(JSON.stringify({ mode: MODE, outDir: OUT, results, allEscaped }, null, 1));
