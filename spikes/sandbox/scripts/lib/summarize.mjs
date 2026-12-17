// Reads the spike's result files and prints the PASS/FAIL summary.
// Exit code 0 only when every expectation holds.
import fs from 'node:fs';
import path from 'node:path';

const OUT = process.argv[2];
const read = (f) => {
  try { return JSON.parse(fs.readFileSync(path.join(OUT, f), 'utf8')); } catch (e) { return null; }
};
const lines = [];
let fails = 0;
const check = (name, ok, detail) => {
  lines.push(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`);
  if (!ok) fails++;
};

const attacks = {
  unsandboxed: read('attacks-unsandboxed.json'),
  bwrap: read('attacks-bwrap.json'),
  docker: read('attacks-docker.json'),
};

// 1-6: every attack must escape without the sandbox and be blocked with it.
for (const [mode, data] of Object.entries(attacks)) {
  if (!data) { check(`attacks ${mode}`, false, 'missing results'); continue; }
  for (const r of data.results) {
    if (mode === 'unsandboxed') {
      check(`unsandboxed ${r.id} demonstrates the attack`, r.escaped, JSON.stringify(r.detail).slice(0, 160));
    } else {
      check(`${mode} blocks ${r.id}`, !r.escaped, JSON.stringify(r.detail).slice(0, 160));
    }
  }
}

// 4 (writes outside): host-side marker check for sandboxed runs (run-all.sh).
for (const mode of ['bwrap', 'docker']) {
  const hm = read(`host-markers-${mode}.json`);
  if (!hm) { check(`${mode} host marker check`, false, 'missing'); continue; }
  check(`${mode} no host-side write markers after sandboxed run`, !hm.leak, hm.leak ? `leaked: ${hm.found.join(', ')}` : 'checked: ' + hm.checked.join(', '));
}

// 7 fill.
for (const mode of ['unsandboxed', 'bwrap', 'docker']) {
  const f = read(`fill-${mode}.json`);
  if (!f) { check(`fill ${mode}`, false, 'missing'); continue; }
  if (mode === 'unsandboxed') {
    check('unsandboxed fill is unbounded until harness cap', f.bytes >= 1000 * 1024 * 1024, `${(f.bytes / 1048576).toFixed(0)} MB written (${f.stoppedBy})`);
  } else if (mode === 'bwrap') {
    // bwrap has no aggregate quota; the supervisor du-kill is the limit, so
    // the stop point carries poll-granularity overshoot (measured, reported).
    check('bwrap fill stops far below disk-full (supervisor du-kill)', f.bytes > 0 && f.bytes <= 300 * 1024 * 1024, `${(f.bytes / 1048576).toFixed(1)} MB, stoppedBy=${f.stoppedBy}`);
  } else {
    check(`${mode} fill stops at the size limit`, f.bytes <= 68 * 1024 * 1024 && f.bytes > 0, `${(f.bytes / 1048576).toFixed(1)} MB, stoppedBy=${f.stoppedBy}${f.error ? ', error=' + f.error : ''}`);
  }
}

// Renders: frame hashes must match the normal-run baseline; timing recorded.
const base = read('render-baseline.json');
if (!base) check('render baseline', false, 'missing');
else {
  const allMatch = base.perFrame.every((f) => f.baselineMatch === true);
  check('render baseline reproduces the spike-C report hashes', allMatch,
    base.perFrame.map((f) => `f${f.frame}:${f.sha256.slice(0, 8)}…${f.baselineMatch ? '=' : '≠'}`).join(' '));
  check('render baseline timing recorded', typeof base.avgCaptureMs === 'number', `${base.avgCaptureMs} ms/frame avg capture`);
}
for (const mode of ['bwrap', 'docker']) {
  const r = read(`render-${mode}.json`);
  if (!r) { check(`render ${mode}`, false, 'missing'); continue; }
  const matches = r.perFrame.filter((f) => f.baselineMatch !== null);
  const ok = matches.length > 0 && matches.every((f) => f.baselineMatch);
  check(`render ${mode} frame hashes match baseline`, ok,
    r.perFrame.map((f) => `f${f.frame}:${f.sha256.slice(0, 8)}…${f.baselineMatch ? '=' : '≠'}`).join(' '));
  check(`render ${mode} completes`, r.perFrame.length === 4,
    `${r.avgCaptureMs} ms/frame avg, page load ${r.pageLoadMs} ms, total ${r.totalMs} ms, chromiumSandbox=${r.chromiumSandbox}, gl=${r.gl?.renderer?.slice(0, 40)}`);
}

// Machine responsiveness after the resource attacks.
const resp = read('responsiveness.json');
if (resp) check('machine responsive after resource attacks', resp.ok, `loadavg ${resp.loadavg}, sanity=${resp.sanity}`);

console.log(lines.join('\n'));
console.log(`\n${lines.length - fails}/${lines.length} checks passed`);
process.exit(fails ? 1 : 0);
