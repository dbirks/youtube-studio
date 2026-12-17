import { launchBrowser, openRenderPage, closePage, GL_CONFIGS } from './browser.mjs';
import { decodePngToRgba, rawHash, compareRgba } from './checks.mjs';

export const SAMPLE_FRAMES = [0, 24, 45, 84, 144, 150, 204, 264, 300, 324, 400, 440];
const hrtimeMs = () => Number(process.hrtime.bigint()) / 1e6;

export async function measureCaptureMethods(origin, browser, frames = SAMPLE_FRAMES) {
  const handle = await openRenderPage(browser, origin);
  const { page } = handle;
  const rows = [];
  for (const f of frames) {
    const msRenderStart = hrtimeMs();
    await page.evaluate((fr) => window.__studio.renderAt(fr), f);
    const msRender = hrtimeMs() - msRenderStart;

    const msShotStart = hrtimeMs();
    const shot = await page.screenshot({ type: 'png' });
    const msScreenshot = hrtimeMs() - msShotStart;

    let msReadbackStart = hrtimeMs();
    const url = await page.evaluate((fr) => window.__studio.captureReadback(fr), f);
    msReadbackStart = hrtimeMs() - msReadbackStart;
    const readback = Buffer.from(url.replace(/^data:image\/png;base64,/, ''), 'base64');

    const shotRgba = decodePngToRgba(shot);
    const readRgba = decodePngToRgba(readback);
    const hashEqual = rawHash(shotRgba) === rawHash(readRgba);
    const diff = hashEqual ? { differingPixels: 0, maxChannelDelta: 0, fraction: 0 } : compareRgba(shotRgba, readRgba);
    rows.push({
      frame: f, msRender: +msRender.toFixed(1), msScreenshot: +msScreenshot.toFixed(1),
      msReadback: +msReadbackStart.toFixed(1), shotBytes: shot.length, readbackBytes: readback.length,
      hashEqual, differingPixels: diff.differingPixels, maxChannelDelta: diff.maxChannelDelta,
    });
  }
  await closePage(handle);
  const avg = (key) => +(rows.reduce((s, r) => s + r[key], 0) / rows.length).toFixed(1);
  return {
    frames: rows,
    averages: {
      msRenderBeforeScreenshot: avg('msRender'),
      msScreenshot: avg('msScreenshot'),
      msReadback: avg('msReadback'),
      screenshotTotalPerFrame: +(avg('msRender') + avg('msScreenshot')).toFixed(1),
      readbackTotalPerFrame: avg('msReadback'),
      allPixelsEqual: rows.every((r) => r.hashEqual),
    },
  };
}

export async function measureGlConfigs(origin, frames = [45, 150, 300, 440]) {
  const configs = [];
  for (const name of Object.keys(GL_CONFIGS)) {
    const result = { name, label: GL_CONFIGS[name].label, args: GL_CONFIGS[name].args, ran: false };
    let browser;
    try {
      browser = await launchBrowser(name);
      const handle = await openRenderPage(browser, origin);
      const { page } = handle;
      result.gl = await page.evaluate(() => window.__studio.glInfo());
      const times = [];
      const hashes = [];
      const rawByFrame = {};
      for (const f of frames) {
        const t0 = hrtimeMs();
        const url = await page.evaluate((fr) => window.__studio.captureReadback(fr), f);
        times.push(hrtimeMs() - t0);
        const buf = Buffer.from(url.replace(/^data:image\/png;base64,/, ''), 'base64');
        const raw = decodePngToRgba(buf);
        hashes.push(rawHash(raw));
        rawByFrame[f] = raw;
      }
      result.ran = true;
      result.software = /swiftshader|llvmpipe|software/i.test(result.gl.renderer);
      result.avgCaptureMs = +(times.reduce((a, b) => a + b, 0) / times.length).toFixed(1);
      result.frameHashes = hashes;
      result.frames = frames;
      result.rawByFrame = rawByFrame;
      await closePage(handle);
    } catch (err) {
      result.error = String(err).slice(0, 200);
    } finally {
      if (browser) await browser.close().catch(() => {});
    }
    configs.push(result);
  }
  const baseline = configs.find((c) => c.name === 'default' && c.ran);
  const comparisons = [];
  for (const c of configs) {
    if (!c.ran || c === baseline) continue;
    for (const f of frames) {
      if (!baseline.rawByFrame[f] || !c.rawByFrame[f]) continue;
      const diff = compareRgba(baseline.rawByFrame[f], c.rawByFrame[f]);
      const hashEq = baseline.frameHashes[frames.indexOf(f)] === c.frameHashes[frames.indexOf(f)];
      comparisons.push({
        config: c.name, frame: f, hashEq,
        differingPixels: diff.differingPixels, maxChannelDelta: diff.maxChannelDelta,
      });
    }
  }
  for (const c of configs) delete c.rawByFrame;
  return { configs, baseline: baseline ? baseline.name : null, comparisons };
}
