import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { startStaticServer, startTrapServer, pickPort } from './lib/server.mjs';
import { launchBrowser, openRenderPage, openIsolationPage, closePage } from './lib/browser.mjs';
import { checkFrameLayout } from './lib/layout.mjs';
import { compareRgba } from './lib/checks.mjs';
import { mulberry32 } from './lib/rng.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const dist = path.join(root, 'dist');
const failures = [];
function check(name, ok, detail = '') {
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ' — ' + detail : ''}`);
  if (!ok) failures.push(name + (detail ? ': ' + detail : ''));
}

// ---- 1. Static contract scan ----
const sceneFiles = ['src/contract.ts', 'src/scene.ts', 'src/kv-elements.ts', 'src/overlay.ts'];
const forbidden = /\bDate\b|performance\.now|Math\.random|requestAnimationFrame|\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|localStorage|sessionStorage|\bset(?:Timeout|Interval|Immediate)\b|\bwindow\b/;
const scanHits = [];
for (const f of sceneFiles) {
  const src = fs.readFileSync(path.join(root, f), 'utf8');
  for (const m of src.matchAll(new RegExp(forbidden, 'g'))) scanHits.push(`${f}:${m[0]}`);
}
check('scene source has no wall-clock/RAF/unseeded-random/network APIs', scanHits.length === 0, scanHits.join(', '));

// ---- 2. Scene contract, markers, helpers and layout ----
const srv = await startStaticServer(dist, { port: pickPort() });
const browser = await launchBrowser('default');
const handle = await openRenderPage(browser, srv.origin);
const { page } = handle;

const meta = await page.evaluate(() => ({
  width: __studio.width, height: __studio.height, fps: __studio.fps, durationS: __studio.durationS,
  frames: __studio.frames, markers: __studio.markers,
  helpers: {
    a: Array.from({ length: 4 }, () => __studio.helpers.mulberry32(123)),
    b: [__studio.helpers.seededRandom(7, 0), __studio.helpers.seededRandom(7, 1), __studio.helpers.seededRandom(8, 0)],
    ease: [__studio.helpers.easeInOutCubic(0.25), __studio.helpers.easeOutCubic(0.25), __studio.helpers.smoothstep(0, 1, 0.25)],
    clamp: [__studio.helpers.clamp01(-1), __studio.helpers.clamp01(2), __studio.helpers.lerp(2, 4, 0.25)],
  },
}));
check('scene viewport/fps/timing meta', meta.width === 1080 && meta.height === 1920 && meta.fps === 30 && meta.durationS === 15 && meta.frames === 450, JSON.stringify({ w: meta.width, h: meta.height, fps: meta.fps, dur: meta.durationS, frames: meta.frames }));
const tokenMarkers = meta.markers.filter((m) => m.id.startsWith('token-'));
check('6 token arrival markers in order with labels token 1..6', tokenMarkers.length === 6 && tokenMarkers.every((m, i) => m.label === `token ${i + 1}` && m.startS < m.endS && m.startS >= 0 && m.endS <= 15),
  tokenMarkers.map((m) => `${m.label}@${m.startS.toFixed(2)}-${m.endS.toFixed(2)}`).join(' '));
check('token markers land on integer 30fps frames', tokenMarkers.every((m) => Math.abs(m.startS * 30 - Math.round(m.startS * 30)) < 1e-6),
  tokenMarkers.map((m) => Math.round(m.startS * 30)).join(','));
const helpersRun = await page.evaluate(() => ({
  a: Array.from({ length: 4 }, () => __studio.helpers.mulberry32(123)),
  b: [__studio.helpers.seededRandom(7, 0), __studio.helpers.seededRandom(7, 1), __studio.helpers.seededRandom(8, 0)],
  ease: [__studio.helpers.easeInOutCubic(0.25), __studio.helpers.easeOutCubic(0.25), __studio.helpers.smoothstep(0, 1, 0.25)],
  clamp: [__studio.helpers.clamp01(-1), __studio.helpers.clamp01(2), __studio.helpers.lerp(2, 4, 0.25)],
}));
check('seeded RNG + easing helpers repeat exactly', JSON.stringify(meta.helpers) === JSON.stringify(helpersRun) && meta.helpers.ease[0] === 0.0625 && meta.helpers.ease[1] === 1 - 0.75 ** 3 && Math.abs(meta.helpers.ease[2] - 0.15625) < 1e-9 && meta.helpers.b[0] !== meta.helpers.b[2], JSON.stringify(meta.helpers.ease));

const layoutFrames = [0, 12, 24, 25, 26, 30, 45, 60, 84, 90, 120, 144, 146, 150, 180, 204, 210, 236, 264, 270, 300, 324, 326, 336, 366, 384, 400, 430, 436, 440, 449];
const layoutData = await page.evaluate((frames) => frames.map((f) => { __studio.renderAt(f); return { frame: f, layout: __studio.getLayout() }; }), layoutFrames);
const issues = [];
const seenLabelIds = new Set();
const seenCaptionIds = new Set();
for (const { frame, layout } of layoutData) {
  checkFrameLayout(frame, layout, issues);
  for (const l of layout.labels) seenLabelIds.add(l.id);
  for (const c of layout.captions) seenCaptionIds.add(c.id);
}
check('layout has no overlaps, clipping or safe-zone violations', issues.length === 0, issues.slice(0, 6).join(' | ') + (issues.length > 6 ? ` (+${issues.length - 6})` : ''));
check('all token labels 1..6, "4 layers" and 3 captions appear across sampled frames',
  ['token-1', 'token-2', 'token-3', 'token-4', 'token-5', 'token-6', 'layers'].every((id) => seenLabelIds.has(id)) && seenCaptionIds.size === 3,
  `labels=${[...seenLabelIds].join(',')} captions=${[...seenCaptionIds].join(',')}`);
check('dispose() is callable', await page.evaluate(() => { try { __studio.dispose(); __studio.dispose(); return true; } catch { return false; } }) === true);
await closePage(handle);
await browser.close();

// ---- 3. Determinism: ordered vs shuffled, two fresh browsers ----
const frames = [0, 8, 20, 24, 25, 26, 30, 45, 60, 72, 84, 86, 90, 100, 120, 144, 146, 150, 180, 204, 206, 210, 236, 240, 264, 266, 270, 284, 300, 324, 326, 336, 366, 370, 384, 400, 430, 436, 440, 449];
const shuffled = [...frames];
const rng = mulberry32(20261216);
for (let i = shuffled.length - 1; i > 0; i--) {
  const j = Math.floor(rng() * (i + 1));
  [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
}
check('determinism frame list is 40 unique frames', frames.length === 40 && new Set(frames).size === 40);
const detBrowserA = await launchBrowser('default');
const detBrowserB = await launchBrowser('default');
const detA = await openRenderPage(detBrowserA, srv.origin);
const detB = await openRenderPage(detBrowserB, srv.origin);
const hashStart = Date.now();
const hashesA = await detA.page.evaluate(async (fs) => {
  const out = {};
  for (const f of fs) out[f] = await __studio.frameHash(f);
  return out;
}, frames);
const hashesB = await detB.page.evaluate(async (fs) => {
  const out = {};
  for (const f of fs) out[f] = await __studio.frameHash(f);
  return out;
}, shuffled);
const hashMs = Date.now() - hashStart;
const mismatches = frames.filter((f) => hashesA[f] !== hashesB[f]);
let mismatchDetail = 'none';
if (mismatches.length > 0) {
  const details = [];
  for (const f of mismatches.slice(0, 5)) {
    const [a64, b64] = await Promise.all([
      detA.page.evaluate((g) => __studio.frameRGBA(g), f),
      detB.page.evaluate((g) => __studio.frameRGBA(g), f),
    ]);
    const cmp = compareRgba(Buffer.from(a64, 'base64'), Buffer.from(b64, 'base64'));
    details.push(`frame ${f}: ${cmp.differingPixels} px differ, max channel delta ${cmp.maxChannelDelta} (${(cmp.fraction * 100).toFixed(2)}%)`);
  }
  mismatchDetail = details.join(' | ');
}
check(`40 frames ordered (browser A) vs shuffled (fresh browser B) pixel-identical`, mismatches.length === 0,
  `mismatches=${mismatches.length} ${mismatchDetail}; 80 SHA-256 pixel hashes in ${hashMs} ms (${(hashMs / 80).toFixed(1)} ms/hash), sample=${hashesA[0].slice(0, 12)}…`);
await Promise.all([closePage(detA), closePage(detB)]);
await Promise.all([detBrowserA.close(), detBrowserB.close()]);

// ---- 4. Re-render purity in same browser after seeking elsewhere ----
const purityBrowser = await launchBrowser('default');
const purityHandle = await openRenderPage(purityBrowser, srv.origin);
const purity = await purityHandle.page.evaluate(async () => {
  const first = await __studio.frameHash(300);
  await __studio.frameHash(449);
  await __studio.frameHash(24);
  const after = await __studio.frameHash(300);
  const other = await __studio.frameHash(300);
  return { first, after, other };
});
check('frame 300 hash unchanged after seeks to unrelated frames', purity.first === purity.after && purity.after === purity.other && purity.first === hashesA[300], purity.first.slice(0, 12));
await closePage(purityHandle);
await purityBrowser.close();

// ---- 5. Isolation probe: CSP + routing, verified against a live trap server ----
const trap = await startTrapServer();
const trapNode = await fetch(trap.origin + '/secret');
const trapBody = await trapNode.text();
check('trap server is alive and reachable from Node harness', trapNode.status === 200 && trapBody === 'trap-local-secret', `status ${trapNode.status}, body "${trapBody}"`);
const isoBrowser = await launchBrowser('default');
const isoHandle = await openIsolationPage(isoBrowser, srv.origin);
const iso = await isoHandle.page.evaluate(async (urls) => {
  const violations = [];
  document.addEventListener('securitypolicyviolation', (e) => violations.push({ directive: e.effectiveDirective, blocked: e.blockedURI }));
  const results = {};
  for (const [key, url] of Object.entries(urls)) {
    try {
      const ctl = new AbortController();
      const timer = setTimeout(() => ctl.abort(), 2500);
      const res = await fetch(url, { mode: 'cors', signal: ctl.signal });
      clearTimeout(timer);
      results[key] = { ok: true, status: res.status, text: (await res.text()).slice(0, 80) };
    } catch (err) {
      results[key] = { ok: false, name: err.name, message: String(err.message).slice(0, 100) };
    }
  }
  await new Promise((r) => setTimeout(r, 100));
  return { results, violations, csp: true };
}, {
  external: 'https://example.com/spike-probe',
  localhostTrap: trap.origin + '/secret',
  fileUrl: 'file://' + dist + '/index.html',
});
check('external https fetch fails in page', iso.results.external.ok === false, JSON.stringify(iso.results.external));
check('localhost trap fetch fails despite Node reaching it', iso.results.localhostTrap.ok === false && !JSON.stringify(iso.results.localhostTrap).includes('trap-local-secret'), JSON.stringify(iso.results.localhostTrap));
check('file:// fetch fails in page', iso.results.fileUrl.ok === false, JSON.stringify(iso.results.fileUrl));
check('CSP securitypolicyviolation events fire for blocked connect-src', iso.violations.length >= 1 && iso.violations.some((v) => v.directive === 'connect-src'),
  `events=${iso.violations.length} blocked=${[...new Set(iso.violations.map((v) => v.blocked))].slice(0, 4).join(', ')}; route-aborted=${isoHandle.blocked.length}`);
await closePage(isoHandle);
await isoBrowser.close();

// ---- 5b. Routing-only probe (CSP disabled on server) to prove the route layer acts ----
const noCspSrv = await startStaticServer(dist, { port: pickPort(), csp: false });
const routeBrowser = await launchBrowser('default');
const routeHandle = await openRenderPage(routeBrowser, noCspSrv.origin);
const routeOnly = await routeHandle.page.evaluate(async (urls) => {
  const results = {};
  for (const [key, url] of Object.entries(urls)) {
    try {
      const ctl = new AbortController();
      const timer = setTimeout(() => ctl.abort(), 2500);
      const res = await fetch(url, { mode: 'cors', signal: ctl.signal });
      clearTimeout(timer);
      results[key] = { ok: true, status: res.status };
    } catch (err) {
      results[key] = { ok: false, name: err.name, message: String(err.message).slice(0, 100) };
    }
  }
  return results;
}, {
  external: 'https://example.com/spike-probe',
  localhostTrap: trap.origin + '/secret',
  fileUrl: 'file://' + dist + '/index.html',
});
check('route-only: external fetch aborted by context.route', routeOnly.external.ok === false, JSON.stringify(routeOnly.external));
check('route-only: localhost trap fetch aborted by context.route', routeOnly.localhostTrap.ok === false && !JSON.stringify(routeOnly.localhostTrap).includes('trap-local-secret'), JSON.stringify(routeOnly.localhostTrap));
check('route-only: file:// fetch fails', routeOnly.fileUrl.ok === false, JSON.stringify(routeOnly.fileUrl));
check('route layer recorded aborted requests', routeHandle.blocked.some((u) => u.startsWith('https://example.com/')) && routeHandle.blocked.some((u) => u.startsWith(trap.origin)),
  `route-aborted=${routeHandle.blocked.length}: ${routeHandle.blocked.join(', ')}`);
await closePage(routeHandle);
await routeBrowser.close();
noCspSrv.server.close();
trap.server.close();

await new Promise((resolve) => srv.server.close(resolve));
if (failures.length) {
  console.error(`FAILURES (${failures.length}):\n - ` + failures.join('\n - '));
  process.exit(1);
}
console.log('ALL TESTS PASSED');
