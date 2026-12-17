import { chromium } from 'playwright';

export const VIEWPORT = { width: 1080, height: 1920 };

export const GL_CONFIGS = {
  default: { args: [], label: 'default' },
  software: { args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--disable-gpu'], label: 'swiftshader software' },
  angleGl: { args: ['--use-gl=angle', '--use-angle=gl'], label: 'ANGLE GL' },
  angleVulkan: { args: ['--use-gl=angle', '--use-angle=vulkan', '--enable-features=Vulkan'], label: 'ANGLE Vulkan' },
};

export async function launchBrowser(glConfig = 'default', extra = {}) {
  const cfg = typeof glConfig === 'string' ? GL_CONFIGS[glConfig] || GL_CONFIGS.default : glConfig;
  return chromium.launch({
    headless: true,
    args: ['--force-device-scale-factor=1', '--disable-background-timer-throttling', ...cfg.args],
    ...extra,
  });
}

export async function openRenderPage(browser, origin, opts = {}) {
  const context = await browser.newContext({
    viewport: VIEWPORT,
    deviceScaleFactor: 1,
    locale: 'en-US',
    // Deterministic raster: hide scrollbars/animations irrelevant; no network beyond self.
    ...opts.contextOptions,
  });
  const blocked = [];
  const requests = [];
  await context.route('**/*', async (route) => {
    const url = route.request().url();
    requests.push(url);
    let allowed = false;
    try {
      const u = new URL(url);
      allowed = u.origin === origin;
    } catch {
      allowed = false;
    }
    if (!allowed) {
      blocked.push(url);
      try { await route.abort('blockedbyclient'); } catch { /* route may already be handled */ }
      return;
    }
    try { await route.continue(); } catch { /* page closed */ }
  });

  const page = await context.newPage();
  const consoleErrors = [];
  const pageErrors = [];
  page.on('console', (msg) => { if (msg.type() === 'error') consoleErrors.push(msg.text()); });
  page.on('pageerror', (err) => pageErrors.push(String(err)));

  await page.goto(origin + '/index.html', { waitUntil: 'load' });
  const loaded = await page.waitForFunction(() => window.__studioReady === true || !!window.__studioError, { timeout: 30000 }).then(() => true).catch(() => false);
  if (!loaded) throw new Error('render page did not become ready: ' + pageErrors.join(' | '));
  const studioError = await page.evaluate(() => window.__studioError || null);
  if (studioError) throw new Error('scene boot error: ' + studioError);

  return { context, page, blocked, requests, consoleErrors, pageErrors };
}

export async function openIsolationPage(browser, origin) {
  return openRenderPage(browser, origin, {
    contextOptions: {
      // CSP is served by the static server; routing is a second layer.
      bypassCSP: false,
    },
  });
}

export function closePage(handle) {
  return Promise.all([handle.context.close(), handle.page.close().catch(() => {})]);
}
