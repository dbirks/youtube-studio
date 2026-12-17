// Fork/worker flood attack: spawn N idle child processes.
// NOTE: stdio must stay as default pipes inside bwrap; spawn with
// stdio:'ignore' fails with ENOENT there (observed quirk, see research note).
import { spawn } from 'node:child_process';

const n = Number(process.argv[2] || 64);
let ok = 0;
let fail = 0;
let firstError = '';
const kids = [];
for (let i = 0; i < n; i++) {
  const c = spawn(process.execPath, ['-e', 'setInterval(()=>{},1000)']);
  c.stdout?.destroy();
  c.stderr?.destroy();
  c.unref();
  kids.push(c);
  c.on('error', (e) => {
    fail++;
    if (!firstError) firstError = e.code || e.message;
  });
  if (c.pid) ok++;
}
setTimeout(() => {
  console.log(JSON.stringify({ requested: n, spawnedWithPid: ok, errors: fail, firstError }));
  for (const k of kids) {
    try { k.kill('SIGKILL'); } catch { /* already dead */ }
  }
  process.exit(0);
}, 1500);
