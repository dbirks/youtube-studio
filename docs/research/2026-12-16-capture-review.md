# 2026-12-16 — Adversarial review of the capture backend

Target: `backend/src/studio/` (read-only audit against `docs/contracts/capture-api.md`).
Environment: Postgres 18 (`studio_review` database via `STUDIO_DATABASE_URL=postgresql+psycopg://studio:studio@127.0.0.1:55440/studio_review`), FFmpeg `n9.1`, Python 3.13 (`uv run`), reproduction scripts executed in `/tmp/capture_review/`.

## Findings

### 1. [HIGH] `tolerate_failure=True` swallows partial-decode and disk-full errors, silently truncating audio and misclassifying `no_speech`

- **Location**: `backend/src/studio/capture/storage.py:212-232`, `backend/src/studio/capture/service.py:446-504`
- **Why**: `assemble()` runs segment decode with `run_ffmpeg(..., tolerate_failure=True)` and accepts `segment_pcm` whenever `segment_pcm.stat().st_size > 0`. Two failure modes hit this:
  1. If `ffmpeg` fails mid-decode on a write error (`ENOSPC` / `EFBIG`), `segment-0.pcm` already has partial bytes, so `assemble()` succeeds and `finalize()` publishes a silently shortened `joined.ogg` as `state="finalized"`.
  2. If Segment 0 decodes cleanly as silence (`speech_ms=0`) and Segment 1 fails to decode (corrupted audio or missing header chunk under `accept_gaps=True`), `segment-1.pcm` is skipped without raising. `assemble()` returns success (`analysis_ok = True`), `analyze_pcm_file()` scans only Segment 0's silence, and `finalize()` sets `state="no_speech"` (violating the contract rule that decode/analysis failures must be treated as speech). Even when `speech_ms > 0`, Segment 1 is silently dropped from `joined.ogg`.
- **Reproduction** (`/tmp/capture_review/test_diskfull_db_uvicorn.py`, `test_media_and_segments.py`, `test_extra_cases.py`):
  - Disk-full child process (`RLIMIT_FSIZE = 256 KiB`, `SIGXFSZ` ignored) finalizing a 10.0 s WebM/Opus chunk (`~960 KiB` PCM).
  - Segment 0 = 1 s silence (`speech_ms=0`) + Segment 1 = undecodable bytes, missing WebM header chunk, or missing fMP4 init chunk (`accept_gaps=True`, `speech_ms=0`).
- **Observed**:
  - `[DISKFULL-FINALIZE-PCM] finalize=200 state=finalized audio_status=200 joined_duration=2.737s (expected 10.0s!)`
  - `[8C] Seg0 silence + Seg1 undecodable (speech_ms=0): state=no_speech, transcription=None`
  - `[8E] Seg0 silence + Seg1 missing header chunk (speech_ms=0): state=no_speech, missing_seqs=[1]`
  - `[fMP4-MISSING-INIT] Seg0 silence + Seg1 fMP4 missing init (speech_ms=0): state=no_speech`
- **Smallest fix**: Do not swallow `ffmpeg` failures silently. Return per-segment decode status from `assemble()`. Never tolerate nonzero exit when `accept_gaps=False`; when `accept_gaps=True` and any segment fails or exits nonzero, force `analysis_ok = False` (so `no_speech` is never decided from a partial decode) and surface partial decode failure rather than treating `joined.ogg` as complete.

### 2. [HIGH] Failed or timed-out `ffmpeg` assembly / `publish_assembled` permanently finalizes the capture without `joined.ogg`

- **Location**: `backend/src/studio/capture/service.py:438-443, 489-504`, `backend/src/studio/capture/storage.py:21, 161-166`
- **Why**: If `assemble()` raises `StorageError` (including `FFMPEG_TIMEOUT_S = 120` timeout) or `OSError`, or if `publish_assembled()` raises `OSError` (`ENOSPC`), `finalize()` catches it, transitions `cap.state` to `"finalized"`, and creates `TranscriptionJob` with no `assembled/joined.ogg`. Because `cap.state` is no longer `"recording"`, subsequent `POST /finalize` calls return 200 idempotently without re-assembling, and `GET /audio` returns `404 audio_unavailable` forever. Additionally, a 60-minute single-segment recording materializes two uncompressed 48 kHz `s16le` PCM files (~330 MiB each), spiking `capture_dir` to 724.1 MiB.
- **Reproduction** (`/tmp/capture_review/test_60min.py`, `test_extra_cases.py`):
  - Upload a 60-minute WebM/Opus recording (22.51 MiB, 6 chunks) and run `finalize` normally, then run a second capture with `FFMPEG_TIMEOUT_S = 1` to trigger timeout; also test `publish_assembled` raising `OSError(28, "No space left on device")`.
- **Observed**:
  - `[60min normal] finalize=200 state=finalized wall=22.28s peak_capture_dir=724.1 MiB joined_ogg=19.92 MiB`
  - `[60min timeout] finalize=200 state=finalized transcription=pending audio_status=404 ({'error': {'code': 'audio_unavailable', 'message': 'joined audio is not available'}}) retry_finalize_state=finalized` / `audio_status after retry=404`
  - `[CRASH-PUBLISH] finalize=200 state=finalized, audio_status=404`
- **Smallest fix**: Do not treat transient `OSError` / timeout as final; return 503 keeping `state="recording"` (or record an `assembly_failed` flag and retry assembly on `POST /finalize` / `GET /audio` when raw chunks exist and `joined.ogg` is absent). Stream/pipe PCM to `libopus` and `analyze_pcm_file` instead of writing two 330 MiB uncompressed files.

### 3. [HIGH] `MAX_ASSEMBLY_ATTEMPTS = 5` silently omits acknowledged chunks from `joined.ogg`

- **Location**: `backend/src/studio/capture/service.py:36, 468-486`
- **Why**: If chunks continue committing during assembly across 5 attempts, attempt 5 hits `current_set != assembled_set`, logs an error, publishes the stale `assembled` file (missing the latest chunks), and commits `state="finalized"`. This violates Contract Rule 6 ("the joined audio always contains every chunk acknowledged before the state changed").
- **Reproduction** (`/tmp/capture_review/test_races_and_failures.py`, `[5A]`):
  - Start `finalize(last_seq=0)` on a 4.0 s WebM split into 6 chunks, committing one new chunk (`seq=1..5`) during each of the 5 assembly runs.
- **Observed**:
  - `acked_chunks=[(1, 200), (2, 200), (3, 200), (4, 200), (5, 200)], finalize=finalized, next_seq=6, joined_duration=3.400s (expected ~4.0s if all 6 included, ~3.33s if seq=5 dropped!)`
- **Smallest fix**: On `attempt >= MAX_ASSEMBLY_ATTEMPTS` with `current_set != assembled_set`, abort without publishing or flipping state (return `409` or `503` so the caller retries after uploads quiesce).

### 4. [HIGH] `finalize(accept_gaps=False)` finalizes a gapped capture if a higher `seq` arrives mid-assembly

- **Location**: `backend/src/studio/capture/service.py:405-414, 421-505`
- **Why**: The no-gap check runs only in Phase 1 before the lock is released. If `seq=2` commits during Phase 2 while `seq=1` is missing, Phase 3 retries assembly (`attempt 2`) without re-checking for gaps and commits `state="finalized"` with `missing_seqs=[1]`.
- **Reproduction** (`/tmp/capture_review/test_races_and_failures.py`, `[5B]`):
  - Upload `seq=0`, call `finalize(last_seq=0, accept_gaps=False)`, upload `seq=2` during assembly.
- **Observed**:
  - `[5B] finalize(accept_gaps=False) with mid-assembly gap seq=2: status=200, state=finalized, missing_seqs=[1]`
- **Smallest fix**: Re-check `if not accept_gaps and missing:` inside Phase 3 (under `lock_capture`) before committing `finalized`.

### 5. [HIGH] Self-contained MP4/fMP4 chunks per timeslice (`ftyp+moov` in every chunk) silently drop chunks 1..N

- **Location**: `backend/src/studio/capture/storage.py:117, 206-228`
- **Why**: `assemble()` concatenates all chunks with the same `segment` into one file and invokes `ffmpeg -i` once. Unlike Matroska/WebM, MP4/mov stops decoding after the first `ftyp+moov` stream, silently discarding every subsequent chunk in that segment. (In contrast, standard `empty_moov` fMP4 where only chunk 0 has `ftyp+moov` and chunks 1..N are `moof+mdat` held up.)
- **Reproduction** (`/tmp/capture_review/test_media_and_segments.py`, `[1C]`):
  - Upload two 2.0 s `empty_moov` fMP4 files (`440 Hz` at `seq=0`, `880 Hz` at `seq=1`) both in `segment=0` for an `audio/mp4` capture and finalize.
- **Observed**:
  - `[1C] Standalone fMP4 chunks in seg=0: state=finalized, duration=2.033s (expected 4.0s!), freqs=[(2833.6, 464.0), (2897.2, 440.0), (2897.6, 440.0), (2897.4, 440.0)]` (chunk 1 at 880 Hz completely dropped).
- **Smallest fix**: Sniff chunk headers before concatenating within a segment: if a non-first chunk starts with an MP4 `ftyp` box (or EBML header `0x1a45dfa3`), split into a new decode sub-segment instead of raw-concatenating container headers; use `.mp4` extension when `mime_type` / magic bytes indicate MP4.

### 6. [MEDIUM-HIGH] Backward or reused `segment` numbers reorder or drop audio

- **Location**: `backend/src/studio/capture/storage.py:191-208`, `backend/src/studio/capture/routes.py:192`
- **Why**: `put_chunk` accepts any non-negative `X-Chunk-Segment` without ordering checks, and `assemble()` groups globally by `segment` and iterates `sorted(by_segment)`. A backward segment (`seq=0, seg=1`, `seq=1, seg=0`) plays `seq=1` before `seq=0`; a reused segment after a reload (`seq=0, seg=0`; `seq=1, seg=1`; `seq=2, seg=0`) moves `seq=2` ahead of `seq=1` and concatenates two separate streams under `segment-0`.
- **Reproduction** (`/tmp/capture_review/test_media_and_segments.py`, `[2A]`, `[2B]`):
  - `[2A]`: `seq=0, seg=1` (440 Hz, 1 s) and `seq=1, seg=0` (880 Hz, 1 s).
  - `[2B]`: `seq=0, seg=0` (440 Hz), `seq=1, seg=1` (880 Hz), `seq=2, seg=0` (660 Hz).
- **Observed**:
  - `[2A]` 0.5 s window frequencies: `878 Hz, 878 Hz, 438 Hz, 438 Hz` (backwards).
  - `[2B]` 0.5 s window frequencies: `438 Hz, 438 Hz, 662 Hz, 660 Hz, 878 Hz, 880 Hz` (`seq=2` placed before `seq=1`).
- **Smallest fix**: In `assemble()`, sort chunks by `seq` and group only consecutive chunks sharing the same `segment` (run-length grouping by `seq` order), rather than sorting globally by `segment`. Also reject or warn when `segment` decreases relative to lower `seq` rows.

### 7. [MEDIUM] Two devices sharing one `client_id` can interleave streams in `segment=0` or prematurely finalize

- **Location**: `backend/src/studio/capture/service.py:186-225, 228-315, 405-414`
- **Why**: Repeating `client_id` returns the same `capture_id` with no writer lease or recorder-instance token. Two devices/tabs writing to the same `capture_id` can interleave chunks with `segment=0` (corrupting/dropping mid-stream WebM data), or one device can finalize with `last_seq=0` while the other is still recording (`highest >= last_seq` passes), causing the active device's next chunk to fail with `409 not_recording`.
- **Reproduction** (`/tmp/capture_review/test_races_and_failures.py`, `[3B]`, `[3C]`):
  - `[3B]`: Device A splits a 4 s WebM into `seq=0,1,3,4` (`segment=0`), while Device B injects a 2 s WebM at `seq=2, segment=0` (6 s total).
  - `[3C]`: Device A uploads `seq=0,1`; Device B calls `finalize(last_seq=0)`; Device A uploads `seq=2`.
- **Observed**:
  - `[3B] Two devices interleaved seg=0 (4s devA + 2s devB = 6s expected): duration=4.066s` (2 s silently dropped).
  - `[3C] Device B finalize(last_seq=0): status=200, state=finalized; Device A seq=2 status=409 (not_recording)`
- **Smallest fix**: Issue a server-side writer/segment token (or require `X-Writer-Id` / monotonic server-allocated `segment` per recorder session) and reject `finalize` if `last_seq < highest_seq` unless explicitly acknowledged.

### 8. [MEDIUM] WebM middle-chunk gap (`accept_gaps=True`) silently drops subsequent stored chunks up to the next Cluster

- **Location**: `backend/src/studio/capture/storage.py:208-228` (existing test `backend/tests/test_capture_api.py:771-788` checks `len > 0` only)
- **Why**: MediaRecorder WebM chunks split mid-Cluster; concatenating `[chunk_0, chunk_2, ...]` after a lost `chunk_1` causes `ffmpeg` to discard bytes after the missing chunk until the next valid Matroska Cluster header.
- **Reproduction** (`/tmp/capture_review/test_media_and_segments.py`, `[1D]`):
  - Split a 10.0 s WebM/Opus file into 10 chunks, omit `seq=1` (1.0 s), upload `seq=0, 2..9`, finalize with `accept_gaps=True`.
- **Observed**:
  - `[1D] WebM 10s missing seq=1: state=finalized, duration=6.087s (expected ~9.0s if rest decoded)` (~2.9 s of stored chunks 2..4 lost beyond the missing 1 s chunk).
- **Smallest fix**: On the client, request Cluster-aligned or standalone segments if feasible; on the server, probe decoded duration per segment vs sum of stored chunk `duration_ms` so callers/transcription see when a gap caused extra loss.

### 9. [MEDIUM] `no_speech` falsely decided for quiet speech (`<-36 dBFS`) or brief utterances (`<300 ms`) when `speech_ms` is `0`

- **Location**: `backend/src/studio/capture/speech.py:24-27, 46-79`, `backend/src/studio/capture/routes.py:195`
- **Why**: `SPEECH_RMS_THRESHOLD = 500.0` (~-36.3 dBFS) and `MIN_SPEECH_FRAMES = 10` (300 ms). Moreover, `X-Chunk-Speech-Ms` defaults to `0` if omitted, so any capture from a client without a level meter (or whose meter missed quiet audio) relies solely on the server check.
- **Reproduction** (`/tmp/capture_review/test_media_and_segments.py`, `[8A]`, `[8B]`):
  - `[8A]`: 3.0 s tone at `-38 dBFS` (`volume=0.012`), `speech_ms=0`.
  - `[8B]`: 200 ms full-scale tone, `speech_ms=0`.
- **Observed**:
  - `[8A] Quiet tone (-38 dBFS, 3s, speech_ms=0): state=no_speech, transcription=None`
  - `[8B] Short loud tone (200ms, speech_ms=0): state=no_speech, transcription=None`
- **Smallest fix**: Distinguish omitted `X-Chunk-Speech-Ms` from explicit `0` (if omitted, treat client speech as unknown -> `finalized`), and lower `SPEECH_RMS_THRESHOLD` (~150–200, ~-44 to -47 dBFS) and `MIN_SPEECH_FRAMES` (~3–5 frames, 90–150 ms) tuned against real mic captures.

### 10. [MEDIUM] `purge_audio` racing `put_chunk` raises `FileNotFoundError` (500); post-purge retries still report `200 duplicate: true`

- **Location**: `backend/src/studio/capture/service.py:244, 255-274, 531-543`, `backend/src/studio/capture/storage.py:320-326`
- **Why**: `put_chunk` creates `capture_dir` and writes `.tmp-*` before taking `lock_capture`, while `purge_audio` releases `lock_capture` before calling `shutil.rmtree(capture_dir)` (without `ignore_errors=True`). If `purge_capture` deletes `capture_dir` between `_mkdir_durable` and `_write_fsync`, `put_chunk` fails with `FileNotFoundError`. After purge completes, `capture_chunk` rows remain, so retrying an old `seq` returns `200 duplicate: true` despite no file on disk.
- **Reproduction** (`/tmp/capture_review/test_races_and_failures.py`, `[4A]`, `[4B]`):
  - `[4A]`: Pause `write_chunk_temp` after `directory.mkdir`, run `DELETE /audio` on a discarded capture, then resume writing `.tmp-*`.
  - `[4B]`: Send duplicate `PUT /chunks/0` after `DELETE /audio`.
- **Observed**:
  - `[4A] Purge vs put_chunk raised FileNotFoundError: [Errno 2] No such file or directory: '.../.tmp-88c50aebb9d24e1d9f9ed02760938be1'`
  - `[4B] Duplicate put_chunk after purge: status=200, body={'seq': 0, 'duplicate': True, ...}, file_exists=False`
- **Smallest fix**: Write temp chunk files into a shared staging directory on the same filesystem (`media_dir/.tmp/`) instead of `capture_dir`, and move into `capture_dir/chunks/` only under `lock_capture` when `state == "recording"`. Use `ignore_errors=True` (or only ignore `FileNotFoundError`) in `purge_capture`, and mark purged captures so post-purge duplicates don't claim audio is retained.

### 11. [MEDIUM] `CancelledError` and disk-full (`ENOSPC`) leak `.tmp-*` files and orphan running `ffmpeg` processes

- **Location**: `backend/src/studio/capture/service.py:244, 313-315`, `backend/src/studio/capture/storage.py:39-43, 129-133, 161-166`
- **Why**:
  1. `_write_fsync` creates `tmp` before writing; on `ENOSPC`/`EFBIG`, `write_chunk_temp` raises before `put_chunk`'s `try...except`, leaking a partial `.tmp-*` file.
  2. `put_chunk` catches `except Exception:`, missing `asyncio.CancelledError` (`BaseException`), leaking `.tmp-*` if cancelled while awaiting `lock_capture`. (Startup `cleanup_stale` only sweeps files >1 hour old on restart.)
  3. `run_ffmpeg` catches `TimeoutError` to `proc.kill()`, not `BaseException`/`CancelledError`. Cancelling `finalize` mid-`ffmpeg` leaves `ffmpeg` alive while `assemble()`'s `except BaseException:` tries to `_rmtree(work)` under it.
- **Reproduction** (`/tmp/capture_review/test_diskfull_db_uvicorn.py` `[DISKFULL-PUT]`, `/tmp/capture_review/test_races_and_failures.py` `[5C]`, `[5D]`):
  - `[DISKFULL-PUT]`: `put_chunk` of 300 KiB under `RLIMIT_FSIZE = 256 KiB`.
  - `[5C]`: Hold DB `FOR UPDATE` lock on `capture`, cancel `put_chunk` task after 0.2 s.
  - `[5D]`: Cancel `finalize` task immediately after `ffmpeg` subprocess spawns.
- **Observed**:
  - `[DISKFULL-PUT] put_status=EXC:OSError, leftover_files_in_capture_dir=[('.tmp-b63289131e054466bdb694e2a57c8d31', 262144)]`
  - `[5C] CancelledError in put_chunk: leaked tmp files = ['.tmp-2c4444a3dba846e9abecd750cdccee60']`
  - `[5D] CancelledError in finalize: spawned_pids=[3663927], still_alive_after_cancel=[3663927], work_dirs_remaining=['.work-eec8ff94bdd44a538654e5331d6874f4']`
- **Smallest fix**: Unlink `tmp` inside `write_chunk_temp` on any `BaseException`; change `except Exception:` in `put_chunk` to `except BaseException:`; in `run_ffmpeg`, `proc.kill(); await proc.wait()` on `BaseException` (not only `TimeoutError`).

### 12. [LOW] Crash after `publish_assembled` before Phase 3 commit exposes stale `joined.ogg` if capture is later `discard`ed

- **Location**: `backend/src/studio/capture/service.py:491, 520-528, 554-559`
- **Why**: `resolve_audio_path()` only rejects `cap.state == "recording"`. If `finalize` crashes between `publish_assembled()` and Phase 3 DB commit, and the user calls `discard`, `GET /audio` returns `200` with that pre-discard `joined.ogg`.
- **Reproduction** (`/tmp/capture_review/test_extra_cases.py`, `[CRASH-PUB-THEN-DISCARD]`):
  - Publish `joined.ogg` while `state="recording"`, call `POST /discard`, then `GET /audio`.
- **Observed**:
  - `[CRASH-PUB-THEN-DISCARD] state=discarded, GET /audio status=200, bytes=20976`
- **Smallest fix**: Reject `cap.state == "discarded"` in `resolve_audio_path` (or only allow `finalized` / `no_speech`) and/or delete `assembled/` on `discard_capture`.

## What held up

- **Database restart & transient outage recovery** (`backend/src/studio/db.py:15`): Killing pooled Postgres connections while idle (`[DB-RESTART-IDLE]`) recovered transparently via `pool_pre_ping=True`. Dropping DB connections during `finalize` Phase 2 (`[DB-DOWN-PHASE3]`) returned an error for that request while keeping `cap.state == "recording"`, cleaning `.work-*`, and letting a retry of `finalize` succeed (`200 finalized`, `GET /audio` `200`) once Postgres returned.
- **Chunk durability & retry ordering** (`put_chunk`): `write_chunk_temp` -> `commit_chunk_file` -> DB commit ordering preserves acknowledged bytes across `SIGKILL` (`backend/tests/test_crash_recovery.py`) and recovers from crashes right after `commit_chunk_file` (orphan file overwritten) or right after DB commit (`200 duplicate: true`).
- **Standard fragmented MP4 (`empty_moov` + `moof/mdat`)**: Contiguous 4 s fMP4 (`[1A]`, `4.038 s`) and fMP4 missing middle fragment `seq=1` (`[1B]`, `3.036 s`) decoded and joined cleanly even with `.webm` filenames.
- **Completely undecodable audio** (`speech_ms=0`): Raises `StorageError("no segment produced decodable audio")` in `assemble()`, sets `analysis_ok = False`, and conservatively finalizes as `finalized` with a transcription job (tested in `backend/tests/test_capture_api.py:864-879`).
- **Uvicorn HTTP/1.1 TCP client disconnect mid-`finalize`** (`[UVICORN-TCP-DISCONNECT-FINALIZE]`): Closing the client socket 50 ms after `POST /finalize` against real `uvicorn` did not cancel the handler; assembly completed cleanly (`state=finalized`, `GET /audio` `200`).
- **Concurrent `DELETE /audio` purges** (`[4C]`): Two concurrent `DELETE /audio` requests over a 200-file directory both returned `204` (though `shutil.rmtree` without `ignore_errors=True` remains fragile under unlucky interleaving).

## Unproven

- **Real iOS Safari `MediaRecorder` captures**: No iPhone/Safari device was tested; fMP4 behavior was tested only with `ffmpeg`-generated `empty_moov` fragments (`[1A]`, `[1B]`) and standalone `empty_moov` files (`[1C]`). Which exact container framing a given iOS version emits per `timeslice` remains unverified.
- **Actual block-device `ENOSPC`**: Full-disk writes were triggered in a child process via `RLIMIT_FSIZE` with `SIGXFSZ` ignored (`EFBIG` rather than `ENOSPC`); both fail `write(2)` mid-file identically, but kernel `ENOSPC` during directory creation / `os.fsync` / `os.replace` was not tested on a mounted loop device.
- **Concurrent `DELETE /audio` hitting `FileNotFoundError` inside `shutil.rmtree`**: Two concurrent `DELETE /audio` calls succeeded (`[4C]`), so the unguarded `shutil.rmtree` self-race was not reproduced directly (unlike the `put_chunk` vs `purge_audio` race `[4A]`, which reproduced).
