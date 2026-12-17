// Render driver for the sandbox spike: serves a scene bundle (dist/) from
// inside the current environment, renders sample frames with headless
// Chromium, and reports per-frame SHA-256 of the raw RGBA pixels plus timing.
// Runs identically unsandboxed, under bwrap, or in the render container.
//
// Env:
//   DIST (dir with index.html)  OUT_DIR (writable; optional PNGs + report)
//   FRAMES=45,150,300,440  CHROMIUM_SANDBOX=1|0  LABEL
//   BASELINE_HASHES="45:<sha>,150:<sha>,..." (optional; match check)
//   RENDER_NODE_MODULES (dir containing playwright/, optional)
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';

const DIST = process.env.DIST || '/scene';
const OUT_DIR = process.env.OUT_DIR || '/out';
const FRAMES = (process.env.FRAMES || '45,150,300,440').split(',').map(Number);
const SANDBOX_ON = process.env.CHROMIUM_SANDBOX !== '0';
const LABEL = process.env.LABEL || 'render';
const BASELINE = Object.fromEntries(
  (process.env.BASELINE_HASHES || '').split(',').filter(Boolean)
    .map((p) => p.split(':')).map(([f, h]) => [Number(f), h]),
);
const NM = process.env.RENDER_NODE_MODULES;

const MIME = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css',
  '.woff2': 'font/woff2', '.woff': 'font/woff', '.png': 'image/png', '.json': 'application/json',
};
const CSP = [
  "default-src 'none'", "script-src 'self'", "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data:", "font-src 'self'", "connect-src 'self'",
  "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'",
].join('; ');

const server = http.createServer((req, res) => {
  if (req.method !== 'GET' && req.method !== 'HEAD') { res.writeHead(405); res.end(); return; }
  let rel = decodeURIComponent(new URL(req.url || '/', 'http://x').pathname);
  if (rel === '/' || rel === '') rel = '/index.html';
  const file = path.resolve(DIST, '.' + rel);
  if (!file.startsWith(path.resolve(DIST) + path.sep) && file !== path.resolve(DIST)) {
    res.writeHead(403); res.end('forbidden'); return;
  }
  fs.readFile(file, (err, data) => {
    if (err) { res.writeHead(404); res.end('not found'); return; }
    res.writeHead(200, {
      'content-type': MIME[path.extname(file)] || 'application/octet-stream',
      'cache-control': 'no-store', 'content-security-policy': CSP,
    });
    res.end(req.method === 'HEAD' ? undefined : data);
  });
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const origin = `http://127.0.0.1:${server.address().port}`;

const pw = NM
  ? (await import(path.join(NM, 'playwright', 'index.js'))).default
  : await import('playwright');
const { chromium } = pw;

const t0 = Date.now();
const browser = await chromium.launch({
  headless: true,
  chromiumSandbox: SANDBOX_ON,
  args: ['--force-device-scale-factor=1', '--disable-background-timer-throttling'],
});
const context = await browser.newContext({
  viewport: { width: 1080, height: 1920 }, deviceScaleFactor: 1, locale: 'en-US',
});
const blocked = [];
await context.route('**/*', async (route) => {
  // Defense-in-depth page filter on top of the network boundary (spike C).
  let allowed = false;
  try { allowed = new URL(route.request().url()).origin === origin; } catch { }
  if (!allowed) { blocked.push(route.request().url()); try { await route.abort('blockedbyclient'); } catch { } return; }
  try { await route.continue(); } catch { }
});
const page = await context.newPage();
await page.goto(origin + '/index.html', { waitUntil: 'load' });
await page.waitForFunction(() => window.__studioReady === true || !!window.__studioError, { timeout: 30000 });
const bootError = await page.evaluate(() => window.__studioError || null);
if (bootError) throw new Error('scene boot error: ' + bootError);
const meta = await page.evaluate(() => ({ fps: __studio.fps, frames: __studio.frames, gl: __studio.glInfo() }));
const pageLoadMs = Date.now() - t0;

let framesDir = null;
try {
  framesDir = path.join(OUT_DIR, 'frames', LABEL);
  fs.mkdirSync(framesDir, { recursive: true });
} catch { framesDir = null; }

const perFrame = [];
for (const frame of FRAMES) {
  const c0 = Date.now();
  const url = await page.evaluate((f) => window.__studio.captureReadback(f), frame);
  const captureMs = Date.now() - c0;
  const sha = await page.evaluate((f) => window.__studio.frameHash(f), frame);
  if (framesDir) {
    fs.writeFileSync(path.join(framesDir, `frame-${String(frame).padStart(3, '0')}.png`),
      Buffer.from(url.replace(/^data:image\/png;base64,/, ''), 'base64'));
  }
  perFrame.push({
    frame, captureMs, sha256: sha,
    baselineMatch: BASELINE[frame] ? sha === BASELINE[frame] : null,
  });
}

await browser.close();
await new Promise((r) => server.close(r));
const totalMs = Date.now() - t0;
const report = {
  label: LABEL, chromiumSandbox: SANDBOX_ON, gl: meta.gl, pageLoadMs,
  perFrame,
  avgCaptureMs: +(perFrame.reduce((a, f) => a + f.captureMs, 0) / perFrame.length).toFixed(1),
  totalMs,
  blockedRequests: blocked,
};
fs.mkdirSync(OUT_DIR, { recursive: true });
fs.writeFileSync(path.join(OUT_DIR, `render-${LABEL}.json`), JSON.stringify(report, null, 1));
console.log(JSON.stringify(report));
console.log(`DONE ${LABEL}: ${perFrame.length} frames, avg ${report.avgCaptureMs} ms/frame, total ${totalMs} ms` +
  (Object.keys(BASELINE).length ? `, baseline matches: ${perFrame.filter((f) => f.baselineMatch).length}/${perFrame.filter((f) => f.baselineMatch !== null).length}` : ''));
