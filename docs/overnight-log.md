# Build log

Decisions made while building without David present, and what was observed. Newest last. All are reversible unless marked.

## 2026-12-16

- **Order:** P0 spikes and the capture backend first, then capture UI, director, video, review, publish.
- **No-speech rule:** a recording counts as empty only if the browser and the server both hear no speech.
- **Recorder segments:** each page reload starts a new audio container, so captures carry explicit segments.
- **First topic (David):** n-gram / PLE weights: what they are, how they work, DeepSeek's way versus Qwen's, if they differ.
- **Speech, observed on one 6.6 s technical sentence (not a benchmark):** `kokoro-82m` (voice `af_heart`) and
  `phonon-31m` (voice `alloy`) return 24 kHz WAV in about 1 s. `qwen3-asr-1-7b` transcribed Kokoro's audio correctly apart from
  writing "ngram", with segment times only. `nemotron-3-5-asr-0-6b` returned word times but heard "eng" for "n-gram".
  `kitten-asr-medium` heard "engram".
- **Working choice:** words checked with Qwen ASR, timing from Nemotron words aligned to the approved script. To be tested properly.
- **Tooling (David):** uv, pnpm, React + TypeScript + Vite, Biome for linting, Postgres in a container.
- **Capture backend, first review:** 32 tests passed on rerun, but reading the code found audio-loss risks the tests missed (overlapping
  finalize, chunks arriving during joining, permanent gaps blocking a note, undeleted PCM). Sent back for fixes; not merged yet.
- **Sending with gaps:** if chunks are permanently lost, David can still send the rest, after being told what is missing.
- **Capture backend merged:** 44 tests pass, including SIGKILL recovery, five overlapping finalize calls and a chunk arriving during joining.
  Not tested yet: real phone audio (iOS records MP4, not WebM), real ASR. Known small gaps: after `accept_gaps`, chunks lost from the very end are not
  listed in `missing_seqs`; a recording segment that cannot be decoded is skipped without telling anyone.
- **Render spike merged:** 15 s, 1080x1920, 450 frames rendered in about 28 s on software GL; 40 frames identical in shuffled order; click sync
  within 0.5 ms. Reran typecheck, tests and ffprobe, and looked at frames from the MP4. Decision: direct Three.js + headless Chromium + ffmpeg, no Remotion.
  Software GL is pinned, because GPU pixels differ. **Still missing:** a real sandbox (Chromium ran with `--no-sandbox`; only page-level blocking was shown).
  For the real videos: labels closer to what they name, and use the whole portrait frame.
- **Model split (David):** use Qwen4 more, including for web research. DeepSeek keeps work that needs to see images.
- **Worker limits (David):** 1 DeepSeek, up to 4 Qwen4, 1 AGY on Gemini 4 Hydrogen, six in total. This replaces the earlier limit of 3.
