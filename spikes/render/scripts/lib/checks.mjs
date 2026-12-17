import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';

export function ffprobe(file) {
  const args = ['-v', 'error', '-count_frames', '-show_streams', '-show_format', '-of', 'json', file];
  const r = spawnSync('ffprobe', args, { encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 });
  if (r.status !== 0) throw new Error('ffprobe failed: ' + r.stderr);
  return { raw: r.stdout.trim(), parsed: JSON.parse(r.stdout) };
}

export function summarizeProbe(parsed) {
  const video = parsed.streams.find((s) => s.codec_type === 'video');
  const audio = parsed.streams.find((s) => s.codec_type === 'audio');
  const summary = {
    width: video ? video.width : null,
    height: video ? video.height : null,
    codec: video ? video.codec_name : null,
    profile: video ? video.profile : null,
    pix_fmt: video ? video.pix_fmt : null,
    r_frame_rate: video ? video.r_frame_rate : null,
    avg_frame_rate: video ? video.avg_frame_rate : null,
    nb_frames: video ? Number(video.nb_frames) : null,
    nb_read_frames: video ? Number(video.nb_read_frames ?? video.nb_frames) : null,
    video_duration: video ? Number(video.duration) : null,
    format_duration: Number(parsed.format.duration),
    format_name: parsed.format.format_name,
    bit_rate: Number(parsed.format.bit_rate),
    has_audio: !!audio,
    audio_codec: audio ? audio.codec_name : null,
    audio_sample_rate: audio ? Number(audio.sample_rate) : null,
    audio_channels: audio ? audio.channels : null,
    audio_duration: audio ? Number(audio.duration) : null,
  };
  return summary;
}

export function verifyProbe(summary, opts = {}) {
  const width = opts.width ?? 1080;
  const height = opts.height ?? 1920;
  const frames = opts.frames ?? 450;
  const durationS = opts.durationS ?? 15.0;
  const tol = opts.toleranceS ?? 0.05;
  const checks = [
    ['width', summary.width === width, summary.width],
    ['height', summary.height === height, summary.height],
    ['pix_fmt', summary.pix_fmt === 'yuv420p', summary.pix_fmt],
    ['codec', summary.codec === 'h264', summary.codec],
    ['nb_frames', summary.nb_frames === frames, summary.nb_frames],
    ['duration_s', Math.abs(summary.format_duration - durationS) <= tol, summary.format_duration],
    ['r_frame_rate', summary.r_frame_rate === '30/1', summary.r_frame_rate],
    ['audio_present', summary.has_audio === true, summary.has_audio],
    ['audio_codec', summary.audio_codec === 'aac', summary.audio_codec],
  ];
  return {
    ok: checks.every((c) => c[1]),
    checks: checks.map(([name, pass, value]) => ({ name, pass, value })),
  };
}

export function decodePngToRgba(pngBuffer, expectedBytes = 1080 * 1920 * 4) {
  const r = spawnSync(
    'ffmpeg',
    ['-v', 'error', '-f', 'image2pipe', '-vcodec', 'png', '-i', 'pipe:0', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'],
    { input: pngBuffer, maxBuffer: 64 * 1024 * 1024 },
  );
  if (r.status !== 0) throw new Error('png decode failed: ' + r.stderr.toString());
  if (r.stdout.length !== expectedBytes) throw new Error(`unexpected decoded size ${r.stdout.length} (expected ${expectedBytes})`);
  return r.stdout;
}

export function rawHash(buf) {
  return createHash('sha256').update(buf).digest('hex');
}

export function compareRgba(a, b) {
  if (a.length !== b.length) return { differingPixels: null, maxChannelDelta: null, differingBytes: Math.abs(a.length - b.length) };
  let differingPixels = 0;
  let maxChannelDelta = 0;
  const pixels = a.length / 4;
  for (let i = 0; i < a.length; i += 4) {
    let diff = false;
    for (let c = 0; c < 4; c++) {
      const d = Math.abs(a[i + c] - b[i + c]);
      if (d > 0) diff = true;
      if (d > maxChannelDelta) maxChannelDelta = d;
    }
    if (diff) differingPixels++;
  }
  return { differingPixels, totalPixels: pixels, fraction: differingPixels / pixels, maxChannelDelta };
}

