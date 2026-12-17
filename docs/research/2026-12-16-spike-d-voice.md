# 2026-12-16 — Spike D: speech module (TTS, ASR, verification, alignment, captions)

Status: executed live on 2026-12-16 against the self-hosted inference endpoint. All audio measurements below are from this machine; **naturalness was not judged — nobody involved could listen to the audio.** Voice selection here is based on measured ASR legibility plus published voice grades, not on hearing anything. Fixture audio is labelled test data under `backend/out/voice/` (gitignored).

## Sources and observed versions

- Endpoint: `providers.collective.baseUrl` from `~/.pi/agent/models.json` (not committed); API key from the `LLMC_API_KEY` environment variable (never printed, never committed).
- Models observed via `GET /models` (2026-12-16): TTS `kokoro-82m`, `phonon-31m`; ASR `qwen3-asr-1-7b`, `nemotron-3-5-asr-0-6b`, `kitten-asr-medium` (not used further).
- `GET /audio/voices` → **404 "unsupported path"**; there is no voices listing endpoint. The phonon voice list (38 values incl. `default`) was recovered from 400 error messages that leak the accepted list. The 28 English Kokoro voices and their published quality grades come from `hexgrad/Kokoro-82M` `VOICES.md` (retrieved 2026-12-16, documentation only — not re-verified against the live model).
- `POST /audio/speech` (OpenAI-compatible) works for both TTS models. Kokoro returns 24 kHz mono 16-bit WAV. **phonon WAVs carry corrupt RIFF size fields** (`RIFF ffff ffff WAVE`), which Python's `wave` module rejects; every decode in this module goes through ffmpeg (n9.1).
- **phonon is non-deterministic**: two identical requests produced 62,107 differing bytes. Fixture mismatch counts for the same phonon voice varied across runs (5 vs 6 diffs). Kokoro was stable across reruns.
- `qwen3-asr-1-7b`: `response_format=json` → `{"text": ...}`; `verbose_json` adds `segments` (start/end only — no word times), `duration`, `tokens`. Heard spoken "P L E" correctly.
- `nemotron-3-5-asr-0-6b` with `verbose_json` + `timestamp_granularities[]=word` → `words[]` with `word/start/end/confidence`. This is the only model on the endpoint that returned word times.
- Local: Python 3.13, uv, httpx 0.29.0 (pinned in `backend/pyproject.toml`), ffmpeg n9.1.

## What was built

`backend/src/studio/voice/` — public API re-exported from `__init__.py`:

| Module | Contract |
|---|---|
| `client.py` | async httpx client; connect/read timeouts; bounded retries (429/5xx/connection errors, capped); plain error types `InferenceRateLimitedError`, `InferenceServerError`, `InferenceRequestError`, `InferenceTimeoutError`. |
| `textnorm.py` | explicit spoken-text normalization (numbers, letter runs, units) shared by verify/align; deterministic; never merges across unrelated tokens. |
| `glossary.py` | written → spoken expansion with per-word spans; multi-word entries split spoken tokens evenly across written words; case-insensitive matching; punctuation re-attached. |
| `tts.py` | one WAV per segment + joined narration with pauses; `SegmentTiming` carries sample offsets and written vs spoken text; `global_written_spans()` maps written words → spoken token ranges. |
| `asr.py` | transcribe with chunking >10 min at silence midpoints (5 s overlap, overlap reconciled, unmatched overlap words kept and flagged, tail never dropped); returns words/segments/model/raw. |
| `verify.py` | compares expected spoken text vs ASR after explicit normalization; reports omitted/added/substituted with positions; normalization can merge "P L E"→"ple" but **never hides a substitution** (different canonical forms always surface). |
| `align.py` | sequence-aligns script words to ASR word times; interpolates only between matched neighbours and marks interpolated; reports coverage, largest gap; times monotonic and inside audio (clamped); projects onto written words via span/source-index maps. |
| `captions.py` | 2–7 word cues, ≤2 lines of 32 chars, ≥0.8 s, no overlaps, written text verbatim; SRT + WebVTT export; `validate_cues` enforces the rules. |
| `audio.py` | ffmpeg-based PCM decode, silence split points, energy-onset heuristic for the alignment spot check. |

Tests: `backend/tests/voice/` — 111 offline tests (fake HTTP transport + synthetic audio), 5 live tests (marker `live`).

## Commands and results

Run from `backend/` on 2026-12-16; literal summary lines:

```
$ uv run ruff check .
Found 1 error.            <- tests/publish/test_review_findings.py (another worker's file, not fixed here)

$ uv run ruff format --check .
4 files would be reformatted, 59 files already formatted
                          <- 3 files are other workers' (capture/runner.py, test_capture_api.py,
                          test_capture_review_regressions.py); tests/voice/conftest.py was mine and
                          was reformatted; my files now pass both checks cleanly.

$ uv run pytest -q -m "not live" tests/voice
111 passed, 5 deselected in 0.87s

$ uv run pytest -q -m live tests/voice
5 passed, 111 deselected in 167.83s (0:02:47)
```

Full-suite `-m "not live"` was **not green** at measurement time, for reasons outside this module: `tests/test_crash_recovery.py` vs `tests/publish/test_crash_recovery.py` basename collision interrupts collection (another worker's files), and with `--ignore=tests/publish` the in-progress `tests/core/` fails (`MissingGreenlet`) while capture tests hit FK/TRUNCATE issues from migration `0003_app_core.py`. None of these are in `src/studio/voice` or `tests/voice`; they are reported, not fixed.

### Voice sweep — every voice × one term-heavy sentence

Sentence (written): "The PLE weights, FP8, INT4, the KV cache, softmax, and 2.5 GB of context with 262,144 tokens." spoken via glossary. 66 voices (28 Kokoro English + 38 phonon), each synthesized once and transcribed by `qwen3-asr-1-7b`, then `verify()` against the expected spoken text. Audio: `backend/out/voice/sweep/<model>__<voice>.wav`.

Summary: all 66 synthesized OK. Duration 9.41–19.03 s (median 12.48). Generation time: Kokoro median 0.60 s, phonon median 1.98 s per sentence. ASR match: Kokoro 24/28 perfect, phonon 21/38 perfect; the 0.882 group is mostly phonon reading spelled-out terms as one string (ASR writes `FP8INT4`/`fp8int4` — tokenization, see findings). Full table in `backend/out/voice/ranking.json`.
| Model | Voice | Duration (s) | Gen (s) | ASR match |
|---|---|---|---|---|
| kokoro-82m | af_alloy | 10.88 | 0.86 | 1.000 |
| kokoro-82m | af_aoede | 11.78 | 0.79 | 1.000 |
| kokoro-82m | af_bella | 12.95 | 0.72 | 1.000 |
| kokoro-82m | af_heart | 12.31 | 0.63 | 1.000 |
| kokoro-82m | af_jessica | 9.96 | 0.56 | 1.000 |
| kokoro-82m | af_kore | 12.67 | 0.66 | 1.000 |
| kokoro-82m | af_nicole | 19.03 | 0.97 | 1.000 |
| kokoro-82m | af_river | 9.69 | 0.51 | 1.000 |
| kokoro-82m | af_sky | 11.46 | 0.58 | 1.000 |
| kokoro-82m | am_adam | 11.39 | 0.60 | 1.000 |
| kokoro-82m | am_echo | 10.79 | 0.56 | 1.000 |
| kokoro-82m | am_eric | 9.41 | 0.49 | 1.000 |
| kokoro-82m | am_fenrir | 11.95 | 0.60 | 1.000 |
| kokoro-82m | am_liam | 9.86 | 0.48 | 1.000 |
| kokoro-82m | am_michael | 13.50 | 0.67 | 1.000 |
| kokoro-82m | am_onyx | 10.96 | 0.56 | 1.000 |
| kokoro-82m | am_puck | 12.29 | 0.61 | 1.000 |
| kokoro-82m | am_santa | 12.20 | 0.59 | 1.000 |
| kokoro-82m | bf_emma | 10.54 | 0.53 | 1.000 |
| kokoro-82m | bf_isabella | 10.94 | 0.53 | 1.000 |
| kokoro-82m | bm_daniel | 9.94 | 0.51 | 1.000 |
| kokoro-82m | bm_fable | 10.64 | 0.56 | 1.000 |
| kokoro-82m | bm_george | 12.95 | 0.62 | 1.000 |
| kokoro-82m | bm_lewis | 12.44 | 0.61 | 1.000 |
| kokoro-82m | af_nova | 10.73 | 0.54 | 0.882 |
| kokoro-82m | bf_alice | 11.26 | 0.68 | 0.882 |
| kokoro-82m | af_sarah | 11.82 | 0.61 | 0.824 |
| kokoro-82m | bf_lily | 10.73 | 0.57 | 0.824 |
| phonon-31m | Azgorath | 17.12 | 2.45 | 1.000 |
| phonon-31m | Captain Silas Blackwater | 13.36 | 2.03 | 1.000 |
| phonon-31m | Easton | 11.52 | 1.74 | 1.000 |
| phonon-31m | Everly | 13.12 | 1.96 | 1.000 |
| phonon-31m | Fennick the Young Elf | 12.80 | 1.93 | 1.000 |
| phonon-31m | Grub the Ogre | 14.72 | 2.19 | 1.000 |
| phonon-31m | Hadley | 12.64 | 1.98 | 1.000 |
| phonon-31m | Harper | 12.24 | 1.89 | 1.000 |
| phonon-31m | Hugh | 12.80 | 2.00 | 1.000 |
| phonon-31m | Juniper | 12.40 | 1.90 | 1.000 |
| phonon-31m | Lottie | 12.00 | 1.88 | 1.000 |
| phonon-31m | Micah | 12.80 | 1.97 | 1.000 |
| phonon-31m | Miles | 12.24 | 1.86 | 1.000 |
| phonon-31m | Morwenna of the Deep | 15.52 | 2.30 | 1.000 |
| phonon-31m | Old Mortlake | 15.76 | 2.41 | 1.000 |
| phonon-31m | Pippa | 12.64 | 1.95 | 1.000 |
| phonon-31m | Teddy | 12.48 | 1.95 | 1.000 |
| phonon-31m | The Snow Queen | 13.28 | 2.12 | 1.000 |
| phonon-31m | The Thing Under the Stairs | 16.72 | 2.51 | 1.000 |
| phonon-31m | Trevor | 13.36 | 2.06 | 1.000 |
| phonon-31m | default | 12.48 | 1.88 | 1.000 |
| phonon-31m | Sir Bramwell | 14.56 | 2.30 | 0.941 |
| phonon-31m | Alfie | 11.60 | 1.78 | 0.882 |
| phonon-31m | Bryony | 12.40 | 1.99 | 0.882 |
| phonon-31m | Delia | 12.72 | 1.96 | 0.882 |
| phonon-31m | Edwin | 12.96 | 1.95 | 0.882 |
| phonon-31m | Elodie-Rose | 12.32 | 1.91 | 0.882 |
| phonon-31m | Fairy Godmother | 16.96 | 2.57 | 0.882 |
| phonon-31m | Freya | 12.88 | 2.10 | 0.882 |
| phonon-31m | Imogen | 12.24 | 1.88 | 0.882 |
| phonon-31m | Maeve | 12.56 | 1.95 | 0.882 |
| phonon-31m | Master Aldric | 16.80 | 2.45 | 0.882 |
| phonon-31m | Preston | 13.12 | 2.05 | 0.882 |
| phonon-31m | Russell | 11.92 | 1.93 | 0.882 |
| phonon-31m | Spencer | 13.36 | 2.13 | 0.882 |
| phonon-31m | Toby | 12.48 | 1.87 | 0.882 |
| phonon-31m | Vyrmathrax the Ancient | 16.00 | 2.51 | 0.882 |
| phonon-31m | Zoey | 12.80 | 2.06 | 0.882 |

### Selection of the best 4 (documented rule, not listening)

45 of 66 voices scored a perfect ASR match on the short sweep sentence, so legibility alone cannot discriminate. The recorded rule (`tests/voice/test_live_pipeline.py`): among voices with match ≥ 0.95, take the three best **published-grade** Kokoro voices (VOICES.md grades; ties by measured generation time) plus the best measured phonon voice. Result: `af_heart` (A), `af_bella` (A-), `bf_emma` (B-), `Easton` (best phonon: 1.000, 1.74 s). All 66 sweep WAVs remain on disk for David's own listening; this selection does not claim any of them sounds better.

### Full fixture in the best 4 voices (~60 s script, 4 segments, glossary applied)

Script covers: PLE, n-gram, Engram, Gemma 3n, Qwen, DeepSeek, KV cache, FP8, INT4, 2.5 GB, 262,144, softmax, per-layer embeddings. Expected spoken text = 116 canonical tokens. Check = `qwen3-asr-1-7b` + `verify()`; timing = `nemotron-3-5-asr-0-6b` word times + `align()` + captions. Audio/captions under `backend/out/voice/fixture/<model>__<voice>/` (`narration.wav`, `segment-s*.wav`, `narration.srt`, `narration.vtt`); measurements in `backend/out/voice/fixture-measurements.json`.

| Voice | Duration (s) | Spoken WPM | TTS gen (s) | ASR mismatches | Align coverage | Largest gap (s) | Caption cues | Cue violations |
|---|---|---|---|---|---|---|---|---|
| kokoro-82m/af_heart | 51.63 | 156.9 | 2.7 | 3 | 0.931 | 1.04 | 28 | 0 |
| kokoro-82m/af_bella | 52.74 | 153.6 | 2.4 | 3 | 0.905 | 0.96 | 27 | 0 |
| kokoro-82m/bf_emma | 46.77 | 173.2 | 2.3 | 3 | 0.905 | 1.04 | 25 | 0 |
| phonon-31m/Easton | 46.18 | 175.4 | 6.8 | 5 | 0.922 | 1.28 | 25 | 0 |

Mismatches per voice (expected → heard):

- All three Kokoro voices, identical set: `Engram` → "Ingram"; `a K V` → "a" + added "KV" (ASR wrote the spoken letters "K V" as one token "KV" — tokenization, not a mispronunciation); no other diffs.
- Easton additionally: `Engram` → "nGram"/"Ngram" (varies run to run); `three n` → "3"; `Qwen` → "Quan" (seen in one of two runs); extra words "Ned"/"An". phonon's non-determinism made its diff count vary between runs (5 then 6).

### Negative tests (real TTS + real ASR, kokoro af_heart)

Base sentence: "The model stores keys in a small table." Each variant synthesized, transcribed, verified:

| Variant | Spoken | ASR heard | verify() result |
|---|---|---|---|
| omitted word | "…keys in table." | "The model stores keys in table." | caught: omitted `a`, `small` (ratio 0.75) |
| substituted word | "…keys in a large table." | "The model stores keys in a large table." | caught: substituted `small`→`large` at position 6 (ratio 0.875) |
| added word | "…keys in a very small table." | "The model stores keys in a very small table." | caught: added `very` at position 6 (ratio 1.0 but `ok=False`) |

All three caught; audio under `backend/out/voice/negative/<variant>/narration.wav`.

### Alignment and onset spot check (kokoro af_heart fixture)

116 expected words vs 122 ASR words; coverage 0.931 (8 words interpolated between matched neighbours, all marked); largest gap 1.04 s after word index 71 (a segment pause); times monotonic and inside audio. 10 matched word starts sampled against audio energy onsets (heuristic, not ground truth): 7/10 found an onset within the 0.4 s window, mean error 0.134 s, max 0.27 s; 3 misses ("How" at 0.32 s near audio start, "n-gram" at 11.84 s, "cache:" at 30.80 s) where the onset threshold found nothing. Full payload: `backend/out/voice/alignment.json`.

## Findings

1. **"Engram" is consistently heard as "Ingram"** by qwen3-asr across all three Kokoro voices. Either Kokoro pronounces the initial vowel differently or the ASR prefers "Ingram"; this needs a human ear to decide. It is exactly the class of error the verify step exists to surface.
2. **Spelled-out letters survive but get re-tokenized**: glossary "K V cache" is heard correctly, yet ASR writes "KV cache", so verify flags it (expected `a K V` vs heard `a` + added `KV`). This is by design — normalization merges only unambiguous forms and never hides a difference; harmless tokenization variants need human review, not looser normalization.
3. **phonon reads spelled-out terms as continuous strings**: 16 of 38 phonon voices scored 0.882 on the sweep, almost all because "F P eight I N T four" came back as one token `FP8INT4`/`fp8int4`. Kokoro's equivalent failures (af_nova, bf_alice at 0.882; af_sarah, bf_lily at 0.824) are genuine term misreads.
4. **262,144 spoken as full number words** worked on every voice in the sweep; one phonon voice (Sir Bramwell, 0.941) was heard as "262 thousand 144" — correct pronunciation, different ASR writing.
5. **Speed**: Kokoro generates ~3× faster than phonon per second of audio (fixture: 2.3–2.7 s vs 6.8 s). Spoken rate: Kokoro 153–173 WPM, phonon ~177 WPM on this script.
6. **qwen3-asr has no word times** (`verbose_json` segments are start/end only); alignment therefore depends on nemotron-0.6b word times, which are coarser (coverage 0.91–0.93, gaps up to ~1.2 s at pauses).
7. One **transient server 400** ("not found. Use POST /v1/audio/transcriptions") hit a single ASR call during one full-suite rerun; an immediate manual rerun of all 66 calls succeeded. The client correctly does not retry 400s.

## Limitations

- **Naturalness was not judged — by anyone.** No human listened; the agent cannot hear. Rankings use measured ASR legibility plus published voice grades only.
- The onset check is an energy heuristic, not forced alignment; its errors bound nothing.
- One sentence + one ~60 s fixture; no prosody, expressiveness or long-form drift evaluation.
- phonon non-determinism means its per-run numbers are not reproducible byte-for-byte.
- Caption timing inherits nemotron word times; cue boundaries at pauses may sit up to ~1 s from the true speech boundary.

## Recommendations

- Default narration voice: `kokoro-82m/af_heart`, with `af_bella`/`bf_emma` as alternates — pending David's listening session; all 66 sweep WAVs are on disk for that.
- Keep the glossary mandatory for acronyms/numbers in scripts, and keep `verify()` strict; review its flags by hand (finding 2 shows it over-flags tokenization variants, which is the safe direction).
- Use `phonon-31m` for character/fantasy voices, not for term-heavy narration without review.
- If caption timing precision matters later, evaluate a dedicated forced aligner; nemotron word times + interpolation are adequate for the current cue rules.
- Resulting ADRs: none yet (spike findings only). Candidate next ADRs: TTS provider contract + glossary workflow; caption timing source and cue rules.
