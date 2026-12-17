# 2026-12-16 — Adversarial review of the YouTube publisher

Status: executed adversarial test suite against `studio.publish` and `FakeYouTube` over HTTP; 0 live Google API calls.

- Test suite: `backend/tests/publish/test_adversarial.py`
- Verify command: `cd backend && timeout 600 uv run pytest -q tests/publish/test_adversarial.py`
- Literal summary: `24 failed, 11 passed in 40.64s` (after `ruff check tests/publish/test_adversarial.py` -> `All checks passed!`)
- Baseline before adversarial review: `cd backend && timeout 300 uv run pytest -q tests/publish/` -> `102 passed in 57.91s`.

All 24 failing tests assert the safe/documented behaviour that the current publisher violates; all 11 passing tests cover attacks where the current publisher held.

---

## Findings by severity

### Critical (duplicate upload, token leak, silent loss of cross-process/claim guards)

1. **Paused lease holder wakes up after lease expiry, sends HTTP requests before heartbeat notices, and clobbers completed state (`Suspected (b)` — confirmed)**
   - **Failing tests**:
     - `test_paused_holder_waking_after_lease_expired_sends_http_before_heartbeat_notices` (real OS processes via `SIGSTOP`/`SIGCONT` over HTTP proxy; Process A sends `POST /upload/youtube/v3/videos` after Process B already completed the operation).
     - `test_stale_holder_whose_heartbeat_has_not_fired_clobbers_completed_state` (deterministic race where Process B finishes and releases the lease before Process A's heartbeat fires; Process A overwrites `complete` state in `op1.json` and creates a second video).
   - **Why**: `PublishOperation` (`operation.py:549-555`, `585-597`) only checks the in-memory `self._lease_lost` event inside `_save()`, never before sending HTTP requests (`create_upload_session`, `put_chunk`, `captions_insert`, `playlist_items_insert`), and `_save()` never re-verifies lease ownership in the store. Because Process B deletes the lease file on release, Process A's `_save()` sees `_lease_lost == False` until the background thread's next `lease_ttl_s / 3.0` wakeup.
   - **Impact for David**: Uploads a second copy of the video and overwrites the `"complete"` operation record.
   - **Smallest fix**: Add a `_check_lease()` guard that verifies `renew_lease` (or store lease ownership) synchronously right before every remote write (`create_upload_session`, `put_chunk`, `captions_insert`, `playlist_items_insert`) and inside `_save()`, and check `expires_at > now` inside `JsonFileStore.renew_lease` (`operation.py:291-303`).

2. **`_claim` and `_acquire_lease` silently do nothing when a store lacks those methods (`Suspected (a)` — confirmed)**
   - **Failing tests**:
     - `test_store_without_claim_must_not_silently_allow_duplicate_upload` (`assert 2 == 1` — two `operation_id`s with the same approved intent upload twice on `_BareStore`).
     - `test_store_without_acquire_lease_must_not_silently_allow_concurrent_processes` (`assert 2 == 1` — two real processes on one `operation_id` upload twice when `acquire_lease` is absent).
   - **Why**: `OperationStore` (`operation.py:93-129`) only requires `load` and `save`. `_claim` (`operation.py:557-566`) and `_acquire_lease` (`operation.py:568-597`) use `getattr(..., None)` and silently return when missing.
   - **Impact for David**: Any Postgres or custom `OperationStore` that forgets or misnames `claim`/`acquire_lease`/`renew_lease`/`release_lease` silently disables duplicate-upload and concurrency locks, uploading twice without any error.
   - **Smallest fix**: Require `claim`, `acquire_lease`, `renew_lease`, and `release_lease` on `OperationStore` and raise `TypeError` / `PublishError` in `PublishOperation.__init__` when a store lacks them (with an explicit opt-out flag only for single-process unit mocks if needed).

3. **Session URI / `Location` host allowlist ignores port and scheme, leaking Bearer tokens**
   - **Failing tests**:
     - `test_session_uri_on_different_loopback_port_must_not_receive_token` (`Did NOT raise LiveYouTubeDisabled`; `YouTubeClient` sent `Authorization: Bearer ...` to `http://localhost:<other_port>/steal`).
     - `test_allow_live_must_not_send_token_to_loopback_or_http_downgrade` (`Did NOT raise LiveYouTubeDisabled`; `YouTubeClient("https://www.googleapis.com", ..., allow_live=True)` sent the live Bearer token to `http://127.0.0.1:<port>/steal`).
   - **Why**: `YouTubeClient._request` (`client.py:114-122`) checks only `urlsplit(url).hostname in allowed`, where `allowed` always includes all `LOOPBACK_HOSTS` even when `allow_live=True`, and ignores both `port` and `scheme`.
   - **Impact for David**: A compromised/rogue `Location` header can redirect `Authorization: Bearer <token>` to another local service port or downgrade `https://` to plaintext `http://`.
   - **Smallest fix**: Pin `(scheme, hostname, port)` of absolute session URIs to the exact `(scheme, hostname, port)` of `self.base_url` (removing `LOOPBACK_HOSTS` when `allow_live=True` and requiring `https` when `base_url` is `https`).

---

### High (duplicate videos, premature public release, infinite loops, bricked/corrupted recovery)

4. **Same render file approved with two different titles uploads a second copy (`Suspected (c)` — confirmed)**
   - **Failing test**: `test_same_file_approved_with_two_different_titles_uploads_only_once` (`assert 2 == 1`).
   - **Why**: `PublishIntent.digest()` (`intent.py:107-109`) hashes all fields, and `JsonFileStore.claim` (`operation.py:196`) keys solely on `intent_digest`. Changing `title` produces a new digest and bypasses `ClaimConflict`.
   - **Impact for David**: Re-approving a title or description tweak for an already-published render silently uploads a duplicate video to the channel.
   - **Smallest fix**: Also record and check a `(channel_id, render_sha256)` claim in `claim()`, failing with `ClaimConflict` unless an explicit `allow_duplicate_render` override is approved.

5. **Deleted operation state file allows the same `operation_id` + `intent_digest` to upload twice**
   - **Failing test**: `test_deleted_operation_state_file_must_not_reupload_same_claimed_intent` (`assert 2 == 1`).
   - **Why**: `JsonFileStore.claim` (`operation.py:218`) returns `True` whenever `existing["operation_id"] == operation_id`. If `<op_id>.json` is lost/deleted, `run()` sees `fresh = True`, passes `_claim()`, and uploads a second video.
   - **Impact for David**: Losing or rotating `<op_id>.json` causes a re-run of the same operation ID to upload a duplicate video.
   - **Smallest fix**: Persist `video_id` / completion status in the claim record (or refuse `fresh=True` when `claims/<digest>.json` already exists unless the claim explicitly has no started session/video).

6. **Half-written claim file bricks the owning operation; half-written or deleted lease file breaks mutual exclusion**
   - **Failing tests**:
     - `test_half_written_claim_file_does_not_brick_owning_operation` (partial JSON in `claims/<digest>.json` raises `ClaimConflict("already claimed by operation 'unknown'")`).
     - `test_half_written_lease_file_must_not_allow_second_runner` (`_locked_lease` treats corrupt JSON as `lease = None`, immediately granting the lease to a second runner).
     - `test_deleted_lease_file_must_not_allow_concurrent_runner` (deleting `leases/<op_id>.json` lets a second runner acquire while the first is live).
   - **Why**: `JsonFileStore.claim` (`operation.py:211-228`) uses `os.open(O_CREAT | O_EXCL)` then writes JSON non-atomically; `_locked_lease` (`operation.py:244-250`) swallows `(ValueError, OSError)` as `lease = None`; `acquire_lease` releases the `flock` after writing the JSON file.
   - **Impact for David**: A crash between `open` and `write` permanently locks out that intent digest; a corrupted or deleted lease allows two runners to upload concurrently.
   - **Smallest fix**: Write claim JSON to a unique temp file + `fsync`, then `os.link(tmp, path)` (`FileExistsError` only ever sees complete JSON); fail closed on corrupt lease JSON; hold a non-blocking `flock` on `<op_id>.lock` for the lifetime of the operation on the same host.

7. **Schedule (`publish_at`) passing while upload is paused publishes immediately; local clock jump masks early-public video**
   - **Failing tests**:
     - `test_schedule_passing_while_paused_before_session_start_must_not_publish` (`assert 1 == 0`: backoff sleep pushed `now` past `publish_at`, yet `create_upload_session` still sent the now-past `publishAt`).
     - `test_local_clock_jump_during_upload_masks_privacy_override_on_scheduled_video` (`assert 'complete' == 'needs_attention'`: local clock jumping past `publish_at` makes `_scheduled_public_ok` accept an unexpected `privacyStatus="public"`).
   - **Why**: `assert_publish_at_future` is called only in `_verify` (`operation.py:675`), never before `create_upload_session` (`operation.py:784`), and `_scheduled_public_ok` (`operation.py:1199-1204`) trusts `self._now() >= self.intent.publish_at` rather than flagging an unconfirmed transition to `public`.
   - **Impact for David**: A scheduled private video whose upload paused past `publish_at` is published immediately by YouTube (`§4`), and a forward local clock jump hides a private-to-public breach as `"complete"`.
   - **Smallest fix**: Re-check `assert_publish_at_future` immediately before `create_upload_session` (and before sending the final chunk if scheduled), and require explicit reconciliation (`needs_attention`) if `actual == "public"` when `publish_at` had not passed when the upload started (or was overridden).

8. **`resume()` after `privacy_mismatch` in `_adopt_video` uploads captions and inserts into playlists**
   - **Failing test**: `test_resume_after_privacy_mismatch_must_not_add_to_playlists_or_captions` (`assert 'complete' == 'needs_attention'` and `len(playlist_items) == 1`).
   - **Why**: `_adopt_video` (`operation.py:915-920`) sets `state.privacy_mismatch = True` and halts before captions/playlists, but `resume()` (`operation.py:476-478`) checks only `state.video_id` and executes `_wait_processing`, `_captions`, and `_playlists` before `_complete` re-checks privacy.
   - **Impact for David**: Calling `resume()` on a privacy-mismatched video adds captions and links the mistakenly-public video into playlists.
   - **Smallest fix**: In `resume()`, refuse (or go straight to `_complete` / re-check privacy via `videos_list`) when `state.privacy_mismatch` is `True` before touching captions or playlists.

9. **Malformed or non-advancing `308` `Range` headers cause infinite loops or bad resume offsets**
   - **Failing tests**:
     - `test_wrong_range_at_or_beyond_total_must_not_infinite_loop` (`assert 13 <= 10`: `Range: bytes=0-<total>` makes `received_bytes > total`, `_send_chunks` exits without `video_id`, and `_drive` loops forever).
     - `test_smaller_range_than_before_on_put_chunk_must_not_infinite_loop` (`assert 13 <= 10`: `308` returning `bytes=0-100` after `bytes=0-262143` resets `state.received_bytes` backwards inside `_send_chunks` without incrementing `stalled`).
     - `test_malformed_nonzero_start_range_must_be_rejected` (`Did NOT raise YouTubeAPIError`: `Range: bytes=100-50` is accepted as `received_bytes=51`).
   - **Why**: `_RANGE_RE` (`client.py:31`, `244-246`) matches any `bytes=(\d+)-(\d+)` without checking `start == 0`, `end >= start`, or `received_bytes <= total_bytes`; `_send_chunks` (`operation.py:903`) overwrites `state.received_bytes` with `status.received_bytes or 0` without enforcing forward progress (`> start` and `< total`).
   - **Impact for David**: A misbehaving server/proxy puts the publisher into an infinite upload/poll loop consuming quota and CPU.
   - **Smallest fix**: Validate `start == 0`, `end >= start`, and `received_bytes <= total_bytes` in `_status_from_response` (raising `YouTubeAPIError` otherwise), and in `_send_chunks` require `status.received_bytes > start` (otherwise treat as stalled/retry or `_give_up`).

---

### Medium (unhandled crashes, recovery bugs, lease clock sensitivity, bulk retry false skip)

10. **Empty (or non-JSON) body on `200`/`201` crashes `PublishOperation` unhandled instead of halting safely**
    - **Failing test**: `test_empty_body_on_201_must_halt_safely_not_crash` (raises `json.decoder.JSONDecodeError` at `client.py:236`, leaving `state.state == "uploading"` even with `all_bytes_sent=True`).
    - **Why**: `YouTubeClient._status_from_response`, `_items`, `_list_all`, `videos_update`, `captions_insert`, and `playlist_items_insert` call `response.json()` directly without catching `ValueError`, and `PublishOperation` only catches `(YouTubeAPIError, httpx.TransportError)`.
    - **Smallest fix**: Wrap `response.json()` in `client.py` to raise a retriable/classified `YouTubeAPIError(response.status_code, "invalidJson", ...)` (and treat `5xx`/empty `201` cleanly so `_give_up` halts to `needs_attention` when `all_bytes_sent=True`).

11. **`302` redirect on `create_upload_session` persists an unvalidated `Location` and crashes unhandled**
    - **Failing test**: `test_302_redirect_on_session_start_must_halt_not_persist_poisoned_uri` (raises `LiveYouTubeDisabled` after saving `session_uri = "https://evil.example/steal"`).
    - **Why**: `create_upload_session` (`client.py:187-201`) accepts any `< 400` status with a `Location` header without checking `status_code == 200` or validating the `Location` origin against `self.base_url`.
    - **Smallest fix**: Require `response.status_code == 200` and validate the `Location` origin in `create_upload_session` before returning it.

12. **Wall-clock (`time.time()`) forward jump breaks `JsonFileStore` lease exclusion**
    - **Failing test**: `test_clock_jump_forward_must_not_break_live_lease` (after `time.time` jumps +60s, a second holder acquires `op1` while the first holder is alive).
    - **Why**: `JsonFileStore._write_lease` and `acquire_lease` (`operation.py:257`, `277`) compare `expires_at` against `time.time()` (wall clock).
    - **Smallest fix**: On same-host file locks, also hold a non-blocking `flock` on `<op_id>.lock` (for cross-process truth on the host) or store `time.monotonic()` alongside boot/process identity for same-host leases.

13. **Other `resume()` halts: `WrongChannel` erases terminal state; `MAX_SESSION_ATTEMPTS` deadlocks `resume()`; deleted render crashes `stat()`**
    - **Failing tests**:
      - `test_resume_with_wrong_channel_must_not_erase_terminal_state` (`assert 'uploading' == 'failed'`: `resume()` at `operation.py:481` overwrites the saved terminal state with `'uploading'` and clears `error` *before* `_verify()` -> `_check_channel()` raises `WrongChannel`).
      - `test_resume_after_repeated_expired_sessions_can_recover` (`assert 'needs_attention' == 'complete'`: `session_attempts` stays at `MAX_SESSION_ATTEMPTS == 2` so `resume()` immediately halts again without trying a session).
      - `test_resume_after_all_bytes_sent_with_deleted_render_queries_session_not_stat_crash` (`FileNotFoundError` at `operation.py:493` before querying the session or checking `state.session_uri`).
    - **Smallest fix**: Run `_verify()` (except file checks when `video_id` is set) before saving `state` in `resume()`; reset `session_attempts = 0` in `resume()` when `not (all_bytes_sent or received_bytes >= total)` and `video_id is None`; persist `total_bytes` on `OperationState` so `resume()` can query `session_uri` even if `render_path` was removed after `all_bytes_sent=True`.

14. **Bulk retry falsely skips (`skipped_changed`) when `defaultAudioLanguage` was initially unset and update response was lost**
    - **Failing test**: `test_bulk_retry_after_lost_response_when_default_audio_language_was_unset` (`assert ['skipped_changed'] == ['ok']`).
    - **Why**: `_update_body` (`bulk.py:161-162`) omits `defaultAudioLanguage` when `None`. YouTube (`§3`) and `FakeYouTube` (`fake_youtube.py:1169`) reset omitted `defaultAudioLanguage` to `"en-US"`. After a lost response, `_already_applied` (`bulk.py:172`) sees `"en-US" != None` and `_changed_since_preview` skips the video.
    - **Smallest fix**: Record the effective post-update `defaultAudioLanguage` (or treat `None -> "en-US"` on retry as matching when all other compared fields match `change.after`).

---

## Attacks that held (11 passing tests)

- **Two real processes on one operation with `JsonFileStore`**: `test_two_processes_on_one_operation_with_json_store_holds` — Process A wins, Process B exits with `OperationBusy` (`exit 3`), `video_count == 1`.
- **Reused PID within lease TTL**: `test_reused_pid_blocks_until_expiry_then_allows_takeover_holds` — `_pid_alive` errs on the safe side (`OperationBusy`) while `expires_at > now`, then allows takeover once `expires_at <= now`.
- **Crash (`KeyboardInterrupt`) between remote HTTP effect and `_save()`**: `test_crash_between_remote_effect_and_save_holds` across all 4 boundaries (`after_session_start`, `after_first_chunk`, `after_caption_insert`, `after_playlist_insert`) — re-running `run()` recovers via status query / `409` + membership checks with `1` video, `1` caption, `1` playlist item.
- **`resume()` after caption, playlist, and complete halts**: `test_resume_after_caption_and_playlist_and_complete_halts_holds` — recovers cleanly from `pending_step` `"captions"` and `"playlists"` without duplicating tracks or playlist items.
- **Server answers `200` instead of `201` with valid JSON**: `test_server_answers_200_instead_of_201_on_upload_completion_holds` — completes with `1` video.
- **External `302` redirect on `GET` (`channels_list`)**: `test_redirect_to_external_host_does_not_leak_token_holds` — default `httpx.Client(follow_redirects=False)` does not follow `302` to `evil.example` and does not send the token there.
- **Token secrecy in logs, errors, `repr`, and stored state**: `test_token_never_appears_in_logs_errors_or_stored_state_holds` — `TOKEN_MARKER` absent from `DEBUG` logs, `YouTubeAPIError`, `repr(client)`, all `.json` files under `store.directory`, and `FakeYouTube` request logs.
- **Bulk edit on 60 videos with failure on video #30 and `retry_failures()`**: `test_bulk_edit_60_videos_failure_in_middle_keeps_all_writable_snippet_fields_holds` — when `defaultAudioLanguage` is already populated, all 60 videos are updated and all 6 writable snippet fields (`title`, `description`, `tags`, `categoryId`, `defaultLanguage`, `defaultAudioLanguage`) are preserved.

---

## Fake vs YouTube documentation audit (`docs/research/2026-12-16-youtube-api.md`)

| Area | Research doc quote / rule | `fake_youtube.py` behaviour | Tests that pass only because fake is kinder |
|---|---|---|---|
| `videos.list` filter & pagination | §14.5: "`GET /youtube/v3/videos?part=…&id=…`"; real YouTube requires `id`/`chart`/`myRating` and paginates multi-item responses (`nextPageToken`, max 50 `id`s per call). | `_videos_list` (`786-809`) allows `videos.list("snippet")` with no `id` filter, returns all videos unpaginated, and `YouTubeClient.videos_list` (`client.py:255-257`) uses `_items()` instead of `_list_all()`. | `test_client.py`: `test_token_fetched_from_callable_per_request`, `test_error_and_repr_never_contain_token`; `test_bulk.py`: all 8 `test_*` tests calling `client.videos_list("snippet")` without `id`; `test_adversarial.py`: `test_bulk_edit_60_videos_failure_in_middle_keeps_all_writable_snippet_fields_holds` (60 videos in 1 page). |
| Chunk size & `Content-Type` on chunk `PUT` | §1.6: `"The chunk size must be a multiple of 256 KB"` (last chunk exempt); `"The chunk size must be the same for each request in the upload sequence with the exception of the last request."` §1.3: `PUT` includes `Content-Type`. | `_session_put` (`593-626`) accepts any chunk size (e.g. `1024` bytes), does not enforce uniform chunk sizes, and ignores missing `Content-Type` on `put_chunk`. | `test_faults.py::test_noncontiguous_range_is_rejected_and_range_header_rules` (line 307 sends non-final `1024`-byte chunk). Every upload test passes without `Content-Type` on chunk `PUT`s. |
| Past `status.publishAt` | §4: `"Scheduling a time in the past publishes the video immediately."` | `_complete_upload` (`670`) and `video_view` (`1150-1151`) never compare `publish_at` against time and keep `privacyStatus: "private"` even when `publish_at` is in the past. | `test_review_repairs_part2.py::test_deleted_render_and_passed_publish_at_do_not_fail_remaining_steps` (seeds past `publish_at` with `privacy: "private"` and gets `"private"` back, though `_scheduled_public_ok` would also allow `"public"`). |
| Metadata validation on insert/update | §2 / §3: `invalidTitle`, `invalidDescription`, `invalidTags`, `invalidCategoryId`, `invalidPublishAt`; §2: omitted `snippet.title` defaults to `"unknown"` or `Slug`. | `_session_start` (`479-567`) does not validate title/description/tags/categoryId/publishAt formats or default omitted title; `_videos_update` (`768-777`) only checks truthiness of `title` and `categoryId`. | `test_faults.py::test_noncontiguous_range_is_rejected_and_range_header_rules` (line 297 sends `"snippet": {}`). |
| Quota on errors & per-minute upload cap | §9: `"All API requests, including invalid requests, incur a quota cost of at least one point."` §2: `"100 uploads per day and 100 per minute per project"`. | Charges quota only after validation/409 checks pass (`547`, `779`, `876`, `983`); no per-minute upload rate limit. | Quota-exhaustion tests in `test_faults.py` don't account for failed/409/400 requests charging quota. |
| `captions.insert` `part`, `isDraft`, `playlistItems.insert` `position`, channel ownership | §7: "`part[]` must be `snippet` (or `id,snippet`)"; §8: optional `snippet.position` (unsigned int); §14.1/§14.5: owner checks. | `_captions_insert` ignores missing `part` query param and hardcodes `isDraft: False`; `_playlist_items_insert` ignores `snippet.position` (which `client.py:333` sends as `str(position)`); `_videos_update`, `_captions_insert`, `_captions_list`, `_playlist_items_insert` do not verify token `channel` owns the target video. | Any test mutating/reading captions or playlists does not exercise cross-channel `403` rejection or `position` integer typing. |
