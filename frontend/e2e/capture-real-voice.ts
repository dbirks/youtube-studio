/**
 * Real-words capture fixture (task item 10): a ~40 s Kokoro clip synthesized
 * through backend/src/studio/voice and a real-recogniser transcription of the
 * stored audio. The key comes from LLMC_API_KEY; only a missing key skips.
 *
 * Generated audio and metadata live under frontend/out/ (gitignored).
 */

import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const FRONTEND_DIR = resolve(HERE, '..');
const BACKEND_DIR = resolve(FRONTEND_DIR, '..', 'backend');
const OUT_DIR = resolve(FRONTEND_DIR, 'out', 'e2e-audio', 'real-words');
const META_PATH = join(OUT_DIR, 'clip.json');
const WAV_NAME = 'narration-v3.wav';

/** Five sentences (~40 s at Kokoro af_heart speed 0.84). */
export const REAL_WORD_SENTENCES = [
  'When you talk to the director, the studio keeps every word of your recording safe on the server while you keep speaking.',
  'The phone can lose its connection in the middle of a note, and that should never make the recording lose any audio.',
  'Each short chunk carries its own sequence number so the server can see that every piece of the recording arrived in order.',
  'After the note is complete, a recognizer reads the stored audio and checks that every sentence you said is still there.',
  'A stored recording keeps every chunk in order even when the browser crashes and opens the same profile again.',
];

export interface RealWordClip {
  path: string;
  durationMs: number;
  segments: Array<{ id: string; start_s: number; end_s: number }>;
  sentences: string[];
}

export interface RealTranscription {
  text: string;
  canonical: string;
  sentences: Array<{ text: string; canonical: string }>;
}

/** Clear skip reason only when the inference key is missing. */
export function realVoiceSkipReason(): string | null {
  if (!process.env.LLMC_API_KEY) {
    return 'LLMC_API_KEY is not set; the live Kokoro/ASR check needs the inference key';
  }
  return null;
}

/** Return the cached real-word clip, synthesizing it once with Kokoro. */
export function ensureRealWordClip(): RealWordClip {
  const cachedWav = join(OUT_DIR, WAV_NAME);
  if (existsSync(META_PATH) && existsSync(cachedWav)) {
    const meta = JSON.parse(String(readFileSync(META_PATH))) as RealWordClip;
    if (
      meta.sentences?.length === REAL_WORD_SENTENCES.length &&
      meta.sentences.every((sentence, index) => sentence === REAL_WORD_SENTENCES[index])
    ) {
      return { ...meta, path: cachedWav };
    }
  }
  mkdirSync(OUT_DIR, { recursive: true });
  const script = [
    'import asyncio, json, os',
    'from pathlib import Path',
    'from studio.voice.client import InferenceClient',
    'from studio.voice.tts import ScriptSegment, VoiceProfile, synthesize',
    'sentences = json.loads(os.environ["STUDIO_REAL_WORD_SENTENCES"])',
    'url = os.environ.get("STUDIO_INFERENCE_BASE_URL")',
    'if not url:',
    '    models = Path.home() / ".pi" / "agent" / "models.json"',
    '    if not models.exists():',
    '        print(json.dumps({"error": "no STUDIO_INFERENCE_BASE_URL or models.json"})); raise SystemExit(0)',
    '    data = json.loads(models.read_text())',
    '    url = data["providers"]["collective"]["baseUrl"]',
    'url = url.rstrip("/")',
    'async def main():',
    '    client = InferenceClient(url, api_key=os.environ["LLMC_API_KEY"], timeout_s=300.0, connect_timeout_s=15.0, max_retries=2)',
    '    out = Path(os.environ["STUDIO_REAL_WORD_OUT"])',
    '    segments = [ScriptSegment(id=f"s{i + 1}", written=s) for i, s in enumerate(sentences)]',
    '    profile = VoiceProfile(model="kokoro-82m", voice="af_heart", speed=0.84)',
    '    result = await synthesize(client, segments, profile, out_dir=out)',
    '    print(json.dumps({"wav": result.joined_path.name, "duration_s": result.duration_s, "segments": [{"id": s.id, "start_s": s.start_s, "end_s": s.end_s} for s in result.segments]}))',
    'asyncio.run(main())',
  ].join('\n');
  const out = execFileSync('uv', ['run', 'python', '-'], {
    cwd: BACKEND_DIR,
    encoding: 'utf8',
    timeout: 300_000,
    env: {
      ...process.env,
      STUDIO_REAL_WORD_SENTENCES: JSON.stringify(REAL_WORD_SENTENCES),
      STUDIO_REAL_WORD_OUT: OUT_DIR,
    },
    input: script,
  });
  const lines = out.trim().split('\n');
  const result = JSON.parse(lines[lines.length - 1] ?? '{}') as {
    error?: string;
    wav?: string;
    duration_s?: number;
    segments?: RealWordClip['segments'];
  };
  if (result.error || !result.wav) {
    throw new Error(result.error ?? 'Kokoro synthesis returned no path');
  }
  // The synthesize helper writes narration.wav; rename through a cached copy
  // so a regenerated clip gets its own versioned file.
  const source = join(OUT_DIR, result.wav);
  if (source !== cachedWav) {
    execFileSync('mv', [source, cachedWav]);
  }
  const clip: RealWordClip = {
    path: cachedWav,
    durationMs: Math.round((result.duration_s ?? 0) * 1000),
    segments: result.segments ?? [],
    sentences: REAL_WORD_SENTENCES,
  };
  writeFileSync(META_PATH, JSON.stringify(clip, null, 2));
  return clip;
}

/** Transcribe an audio file with the real recogniser (qwen3-asr-1-7b). */
export function transcribeRealAudio(audioPath: string, sentences: string[]): RealTranscription {
  const script = [
    'import asyncio, json, os, sys',
    'from pathlib import Path',
    'from studio.voice.client import InferenceClient',
    'from studio.voice.asr import transcribe',
    'from studio.voice.textnorm import canonical_text',
    'url = os.environ.get("STUDIO_INFERENCE_BASE_URL")',
    'if not url:',
    '    models = Path.home() / ".pi" / "agent" / "models.json"',
    '    data = json.loads(models.read_text())',
    '    url = data["providers"]["collective"]["baseUrl"]',
    'url = url.rstrip("/")',
    'async def main():',
    '    client = InferenceClient(url, api_key=os.environ["LLMC_API_KEY"], timeout_s=300.0, connect_timeout_s=15.0, max_retries=2)',
    '    result = await transcribe(client, Path(sys.argv[1]), model="qwen3-asr-1-7b")',
    '    expected = json.loads(os.environ["STUDIO_REAL_WORD_SENTENCES"])',
    '    print(json.dumps({"text": result.text, "canonical": canonical_text(result.text), "sentences": [{"text": s, "canonical": canonical_text(s)} for s in expected]}))',
    'asyncio.run(main())',
  ].join('\n');
  const out = execFileSync('uv', ['run', 'python', '-', audioPath], {
    cwd: BACKEND_DIR,
    encoding: 'utf8',
    timeout: 300_000,
    input: script,
    env: { ...process.env, STUDIO_REAL_WORD_SENTENCES: JSON.stringify(sentences) },
  });
  const lines = out.trim().split('\n');
  return JSON.parse(lines[lines.length - 1] ?? '{}') as RealTranscription;
}
