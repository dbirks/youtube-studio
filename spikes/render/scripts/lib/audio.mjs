import fs from 'node:fs';
import { spawnSync } from 'node:child_process';

export const SAMPLE_RATE = 48000;

export function generateAudioWav({ durationS, markers, filePath, sampleRate = SAMPLE_RATE }) {
  const total = Math.round(durationS * sampleRate);
  const buf = Buffer.alloc(total * 2);
  const arrivals = markers
    .filter((m) => m.id.startsWith('token-'))
    .map((m) => ({ id: m.id, label: m.label, startS: m.startS, sample: Math.round(m.startS * sampleRate) }));
  const arrivalsSorted = [...arrivals].sort((a, b) => a.sample - b.sample);

  for (let i = 0; i < total; i++) {
    const t = i / sampleRate;
    const toneFade = Math.min(1, t / 0.08) * Math.min(1, (durationS - t) / 0.08);
    let s = toneFade * (0.045 * Math.sin(2 * Math.PI * 220 * t) + 0.02 * Math.sin(2 * Math.PI * 110 * t));
    for (const a of arrivalsSorted) {
      const local = t - a.startS;
      if (local >= 0 && local < 0.05) {
        // Click with a 0.5 ms attack ramp (keeps AAC from overshooting) and fast decay, plus a low thump.
        const attack = Math.min(1, local / 0.0005);
        s += 0.66 * attack * Math.sin(2 * Math.PI * 920 * local + 1.18) * Math.exp(-local / 0.0055);
        s += 0.26 * attack * Math.sin(2 * Math.PI * 185 * local) * Math.exp(-local / 0.018);
      }
    }
    const clamped = Math.max(-0.95, Math.min(0.95, s));
    buf.writeInt16LE(Math.round(clamped * 32767), i * 2);
  }

  const header = Buffer.alloc(44);
  header.write('RIFF', 0);
  header.writeUInt32LE(36 + buf.length, 4);
  header.write('WAVE', 8);
  header.write('fmt ', 12);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20); // PCM
  header.writeUInt16LE(1, 22); // mono
  header.writeUInt32LE(sampleRate, 24);
  header.writeUInt32LE(sampleRate * 2, 28);
  header.writeUInt16LE(2, 32);
  header.writeUInt16LE(16, 34);
  header.write('data', 36);
  header.writeUInt32LE(buf.length, 40);
  fs.writeFileSync(filePath, Buffer.concat([header, buf]));
  return { sampleRate, total, arrivals, filePath };
}

export function decodeMp4Audio(mp4Path, sampleRate = SAMPLE_RATE) {
  const r = spawnSync(
    'ffmpeg',
    ['-v', 'error', '-i', mp4Path, '-vn', '-ac', '1', '-ar', String(sampleRate), '-f', 'f32le', '-acodec', 'pcm_f32le', '-'],
    { maxBuffer: 128 * 1024 * 1024 },
  );
  if (r.status !== 0) throw new Error('ffmpeg audio decode failed: ' + r.stderr.toString());
  const buf = r.stdout;
  const arr = new Float32Array(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.length));
  return { sampleRate, samples: arr };
}

export function measureClickSync(mp4Path, expected, sampleRate = SAMPLE_RATE, threshold = 0.30) {
  const { samples } = decodeMp4Audio(mp4Path, sampleRate);
  const measured = [];
  for (const e of expected) {
    const expSample = Math.round(e.startS * sampleRate);
    const start = Math.max(0, expSample - Math.round(0.08 * sampleRate));
    const end = Math.min(samples.length, expSample + Math.round(0.08 * sampleRate));
    let onset = -1;
    let peak = 0;
    let peakAt = -1;
    for (let i = start; i < end; i++) {
      const v = Math.abs(samples[i]);
      if (v > peak) { peak = v; peakAt = i; }
      if (onset < 0 && v > threshold) onset = i;
    }
    if (onset < 0) {
      measured.push({ id: e.id, label: e.label, arrivalS: e.startS, onsetS: null, deltaMs: null, peak });
      continue;
    }
    const onsetS = onset / sampleRate;
    measured.push({
      id: e.id,
      label: e.label,
      arrivalS: e.startS,
      arrivalFrame: e.frame,
      onsetSample: onset,
      onsetS,
      deltaMs: (onsetS - e.startS) * 1000,
      deltaSamples: onset - expSample,
      peak: Number(peak.toFixed(3)),
      peakS: peakAt / sampleRate,
    });
  }
  return { sampleCount: samples.length, durationS: samples.length / sampleRate, measured };
}
