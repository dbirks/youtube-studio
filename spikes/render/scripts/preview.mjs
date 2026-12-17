import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { startStaticServer, pickPort } from './lib/server.mjs';
import { launchBrowser, openRenderPage, closePage, GL_CONFIGS } from './lib/browser.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const dist = path.join(root, 'dist');
const outDir = path.join(root, 'out', 'preview');
fs.mkdirSync(outDir, { recursive: true });

const srv = await startStaticServer(dist, { port: pickPort() });
const browser = await launchBrowser('default');
const handle = await openRenderPage(browser, srv.origin);
const { page } = handle;
console.log('GL:', JSON.stringify(await page.evaluate(() => window.__studio.glInfo())));
console.log('blocked:', handle.blocked.length, 'consoleErrors:', handle.consoleErrors.length, handle.consoleErrors.slice(0, 3));

const frames = [45, 150, 300, 440];
for (const f of frames) {
  const dataUrl = await page.evaluate(async (frame) => {
    return window.__studio.captureReadback(frame);
  }, f);
  const b64 = dataUrl.replace(/^data:image\/png;base64,/, '');
  const file = path.join(outDir, `frame-${String(f).padStart(3, '0')}.png`);
  fs.writeFileSync(file, Buffer.from(b64, 'base64'));
  const layout = await page.evaluate((frame) => {
    window.__studio.renderAt(frame);
    return window.__studio.getLayout();
  }, f);
  console.log(`frame ${f}: labels=${layout.labels.map((l) => `${l.id}@${Math.round(l.bounds.x1)},${Math.round(l.bounds.y1)}..${Math.round(l.bounds.x2)},${Math.round(l.bounds.y2)}`).join(' ')} captions=${layout.captions.map((c) => `${c.id}[${Math.round(c.bounds.x1)},${Math.round(c.bounds.y1)}..${Math.round(c.bounds.x2)},${Math.round(c.bounds.y2)}]`).join(' ')} boxes=${layout.boxes.length}`);
}
await closePage(handle);
await browser.close();
srv.server.close();
console.log('wrote', outDir);
