import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';
import { startStaticServer, pickPort } from './lib/server.mjs';
import { launchBrowser, openRenderPage, closePage } from './lib/browser.mjs';
import { generateAudioWav, measureClickSync } from './lib/audio.mjs';
import { ffprobe, summarizeProbe, verifyProbe, decodePngToRgba, rawHash } from './lib/checks.mjs';
import { measureCaptureMethods, measureGlConfigs, SAMPLE_FRAMES } from './lib/measure.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const dist = path.join(root, 'dist');
const outDir = path.join(root, 'out');
const framesDir = path.join(outDir, 'frames');
const mp4Path = path.join(outDir, 'kv-cache-15s.mp4');
const wavPath = path.join(outDir, 'kv-cache-15s.wav');
const reportPath = path.join(outDir, 'render-report.json');
const SAVE_FRAMES = [45, 150, 300, 440];
fs.mkdirSync(framesDir, { recursive: true });

const hrtimeMs = () => Number(process.hrtime.bigint()) / 1e6;
const srv = await startStaticServer(dist, { port: pickPort() });
const browser = await launchBrowser('default');
const pageLoadStart = hrtimeMs();
const handle = await openRenderPage(browser, srv.origin);
const pageLoadMs = hrtimeMs() - pageLoadStart;
const { page } = handle;
const meta = await page.evaluate(() => ({
  fps: __studio.fps, frames: __studio.frames, durationS: __studio.durationS,
  markers: __studio.markers, gl: __studio.glInfo(),
}));
console.log(`GL: ${meta.gl.renderer} | page load+fonts ${pageLoadMs.toFixed(0)} ms`);

// ---- Audio fixture: generated tone + click at each token arrival ----
const audio = generateAudioWav({ durationS: meta.durationS, markers: meta.markers, filePath: wavPath });
console.log(`audio: ${wavPath} (${audio.total} samples @ ${audio.sampleRate} Hz, clicks ${audio.arrivals.map((a) => a.sample).join(',')})`);

// ---- Capture method and GL comparisons ----
const captureMethods = await measureCaptureMethods(srv.origin, browser, SAMPLE_FRAMES);
const cm = captureMethods.averages;
console.log(`capture methods (${SAMPLE_FRAMES.length} frames): page.screenshot ${cm.msScreenshot} ms + render ${cm.msRenderBeforeScreenshot} ms = ${cm.screenshotTotalPerFrame} ms/frame; canvas readback ${cm.msReadback} ms/frame (render+composite+PNG); pixels equal for every sample frame: ${cm.allPixelsEqual}`);
const glCompare = await measureGlConfigs(srv.origin, [45, 150, 300, 440]);
for (const c of glCompare.configs) {
  if (!c.ran) console.log(`GL ${c.name}: FAILED ${c.error}`);
  else console.log(`GL ${c.name} (${c.label}): ${c.software ? 'software' : 'hardware'} | ${c.gl.renderer} | avg ${c.avgCaptureMs} ms/frame | hashes ${c.frameHashes.map((h) => h.slice(0, 8)).join(',')}`);
}
const crossDiffs = glCompare.comparisons.filter((c) => !c.hashEq);
console.log(`GL cross-config pixel check: ${glCompare.comparisons.length} comparisons, ${crossDiffs.length} differ${crossDiffs.length ? ': ' + crossDiffs.slice(0, 3).map((d) => `${d.config}@${d.frame} ${d.differingPixels}px maxΔ${d.maxChannelDelta}`).join('; ') : ''}`);

// ---- Full render: 450 frames, lossless PNG stream into ffmpeg ----
const ffmpegArgs = [
  '-y', '-hide_banner', '-loglevel', 'error',
  '-f', 'image2pipe', '-vcodec', 'png', '-framerate', '30', '-i', 'pipe:0',
  '-i', wavPath,
  '-map', '0:v:0', '-map', '1:a:0',
  '-c:v', 'libx264', '-preset', 'medium', '-crf', '17', '-pix_fmt', 'yuv420p', '-r', '30', '-frames:v', String(meta.frames),
  '-c:a', 'aac', '-b:a', '128k', '-ar', '48000',
  '-movflags', '+faststart',
  mp4Path,
];
const ff = spawn('ffmpeg', ffmpegArgs, { stdio: ['pipe', 'ignore', 'pipe'] });
let ffStderr = '';
ff.stderr.on('data', (d) => { ffStderr += d.toString(); });
ff.stdin.on('error', (err) => { if (err.code !== 'EPIPE') ffStderr += String(err); });
const ffDone = new Promise((resolve) => {
  ff.on('close', (code, signal) => resolve({ code, signal }));
});

const loopStart = hrtimeMs();
let captureSum = 0;
let writeSum = 0;
let maxCapture = 0;
let frameCount = 0;
const savedSizes = {};
for (let frame = 0; frame < meta.frames; frame++) {
  const f0 = hrtimeMs();
  const url = await page.evaluate((fr) => window.__studio.captureReadback(fr), frame);
  const buf = Buffer.from(url.replace(/^data:image\/png;base64,/, ''), 'base64');
  captureSum += hrtimeMs() - f0;
  maxCapture = Math.max(maxCapture, hrtimeMs() - f0);
  if (SAVE_FRAMES.includes(frame)) {
    fs.writeFileSync(path.join(framesDir, `frame-${String(frame).padStart(3, '0')}.png`), buf);
    savedSizes[frame] = buf.length;
  }
  const w0 = hrtimeMs();
  const ok = ff.stdin.write(buf);
  if (!ok) await new Promise((resolve) => ff.stdin.once('drain', resolve));
  writeSum += hrtimeMs() - w0;
  frameCount++;
  if (frame % 75 === 0) process.stdout.write(`  frame ${frame}/${meta.frames}\n`);
}
ff.stdin.end();
const ffResult = await ffDone;
const loopEnd = hrtimeMs();
const renderWallS = (loopEnd - loopStart) / 1000;
if (ffResult.code !== 0) {
  console.error('ffmpeg failed:', ffStderr);
  throw new Error(`ffmpeg exit ${ffResult.code}`);
}
console.log(`render loop: ${frameCount} frames in ${renderWallS.toFixed(1)} s = ${((loopEnd - loopStart) / frameCount).toFixed(1)} ms/frame pipeline; capture ${(captureSum / frameCount).toFixed(1)} ms/frame avg (max ${maxCapture.toFixed(0)} ms), pipe write ${(writeSum / frameCount).toFixed(1)} ms/frame avg`);

// ---- ffprobe verification ----
const probe = ffprobe(mp4Path);
const summary = summarizeProbe(probe.parsed);
const verify = verifyProbe(summary);
console.log(`ffprobe: ${JSON.stringify(summary)}`);
console.log(`ffprobe checks: ${verify.checks.map((c) => `${c.pass ? 'PASS' : 'FAIL'} ${c.name}=${c.value}`).join('; ')}`);
if (!verify.ok) throw new Error('ffprobe validation failed');

// ---- Audio sync: clicks in decoded MP4 audio vs arrival frames ----
const expected = meta.markers.filter((m) => m.id.startsWith('token-')).map((m) => ({ ...m, frame: Math.round(m.startS * meta.fps) }));
const sync = measureClickSync(mp4Path, expected);
for (const m of sync.measured) {
  console.log(`sync ${m.label}: arrival frame ${m.arrivalFrame} (${m.arrivalS.toFixed(3)} s), click onset ${m.onsetS === null ? 'MISSING' : m.onsetS.toFixed(4) + ' s'}, delta ${m.deltaMs === null ? 'n/a' : (m.deltaMs >= 0 ? '+' : '') + m.deltaMs.toFixed(1)} ms (${m.deltaSamples} samples), peak ${m.peak}`);
}
if (sync.measured.some((m) => m.onsetS === null)) throw new Error('click onset missing in decoded audio');
const maxAbsDelta = Math.max(...sync.measured.map((m) => Math.abs(m.deltaMs)));
console.log(`audio sync: decoded audio duration ${sync.durationS.toFixed(3)} s; max |click onset - arrival| = ${maxAbsDelta.toFixed(1)} ms`);

// ---- Verify exported still frames ----
const saved = {};
for (const f of SAVE_FRAMES) {
  const file = path.join(framesDir, `frame-${String(f).padStart(3, '0')}.png`);
  const buf = fs.readFileSync(file);
  const raw = decodePngToRgba(buf);
  saved[f] = { file, bytes: buf.length, width: 1080, height: 1920, sha256: rawHash(raw) };
}
console.log('frames:', SAVE_FRAMES.map((f) => `${saved[f].file} (${saved[f].bytes} bytes, sha256 ${saved[f].sha256.slice(0, 12)}…)`).join('; '));

const report = {
  generatedAt: 'deterministic fixture (no wall-clock stored in scene)',
  versions: { three: '0.187.0', vite: '8.4.4', typescript: '5.9.3', playwright: '1.66.0' },
  gl: meta.gl,
  pageLoadMs: +pageLoadMs.toFixed(1),
  captureMethods,
  glCompare: {
    configs: glCompare.configs.map((c) => ({ name: c.name, label: c.label, software: c.software, ran: c.ran, gl: c.gl, avgCaptureMs: c.avgCaptureMs, frameHashes: c.frameHashes.map((h) => h.slice(0, 16)) })),
    comparisons: glCompare.comparisons,
  },
  render: {
    method: 'canvas readback (composite 2D canvas toDataURL PNG)',
    codec: 'libx264 crf 17 yuv420p + AAC 128k 48 kHz, +faststart',
    frames: frameCount, pipelineMsPerFrame: +((loopEnd - loopStart) / frameCount).toFixed(1),
    captureMsPerFrame: +(captureSum / frameCount).toFixed(1), maxCaptureMs: +maxCapture.toFixed(1),
    captureSumS: +(captureSum / 1000).toFixed(2),
    loopWallS: +renderWallS.toFixed(2), totalWallFromLoopS: +renderWallS.toFixed(3),
  },
  ffprobe: summary,
  ffprobeChecks: verify.checks,
  audioSync: sync.measured,
  mp4Path, wavPath, savedFrames: saved,
  ffmpegCommand: ['ffmpeg', ...ffmpegArgs],
};
fs.writeFileSync(reportPath, JSON.stringify(report, null, 2));
console.log(`report: ${reportPath}`);

await closePage(handle);
await browser.close();
await new Promise((resolve) => srv.server.close(resolve));
console.log(`DONE ${mp4Path}`);
