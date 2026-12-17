// Deterministic synthetic narration fixture for demo/attack jobs (labelled demo).
import fs from "node:fs";

export function writeDemoWav({ durationMs, markers = {}, file, sampleRate = 48000 }) {
  const total = Math.round((durationMs / 1000) * sampleRate);
  const events = Object.entries(markers)
    .filter(([, ms]) => typeof ms === "number" && ms > 0)
    .map(([name, ms]) => ({ name, ms, sample: Math.round((ms / 1000) * sampleRate) }));
  const buf = Buffer.alloc(total * 2);
  for (let i = 0; i < total; i++) {
    const t = i / sampleRate;
    const fade = Math.min(1, t / 0.08) * Math.min(1, (durationMs / 1000 - t) / 0.08);
    let s =
      fade * (0.045 * Math.sin(2 * Math.PI * 220 * t) + 0.02 * Math.sin(2 * Math.PI * 110 * t));
    for (const ev of events) {
      const local = t - ev.ms / 1000;
      if (local >= 0 && local < 0.05) {
        const attack = Math.min(1, local / 0.0005);
        s += 0.66 * attack * Math.sin(2 * Math.PI * 920 * local + 1.18) * Math.exp(-local / 0.0055);
        s += 0.26 * attack * Math.sin(2 * Math.PI * 185 * local) * Math.exp(-local / 0.018);
      }
    }
    const clamped = Math.max(-0.95, Math.min(0.95, s));
    buf.writeInt16LE(Math.round(clamped * 32767), i * 2);
  }
  const header = Buffer.alloc(44);
  header.write("RIFF", 0);
  header.writeUInt32LE(36 + buf.length, 4);
  header.write("WAVE", 8);
  header.write("fmt ", 12);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20);
  header.writeUInt16LE(1, 22);
  header.writeUInt32LE(sampleRate, 24);
  header.writeUInt32LE(sampleRate * 2, 28);
  header.writeUInt16LE(2, 32);
  header.writeUInt16LE(16, 34);
  header.write("data", 36);
  header.writeUInt32LE(buf.length, 40);
  fs.writeFileSync(file, Buffer.concat([header, buf]));
  return { sampleRate, total, events };
}
