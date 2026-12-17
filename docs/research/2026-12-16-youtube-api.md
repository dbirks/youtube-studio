# 2026-12-16 — YouTube Data API facts for the publisher

Status: documentation research only, completed 2026-12-16. All quotes below were retrieved from official Google documentation (developers.google.com/youtube/data, support.google.com/youtube) on 2026-12-16. Per the task rules the YouTube API itself was never called; nothing here was verified against a live provider. Facts marked **unknown** could not be confirmed from official docs in this pass.

Inputs read first: [publishing.md](../publishing.md) and [ADR 0009](../adr/0009-publishing-boundaries.md).

Method: `web_search` + direct fetch of official pages only (including the live discovery document `https://www.googleapis.com/discovery/v1/apis/youtube/v3/rest`, revision `20261216`, fetched 2026-12-16). Third-party pages surfaced by search were not used as sources except where explicitly flagged.

## 1. Resumable upload protocol

Source: https://developers.google.com/youtube/data/guides/using_resumable_upload_protocol (retrieved 2026-12-16).

### 1.1 Step 1 — start a resumable session

`POST https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=PARTS`

Required request headers (doc list): `Authorization` (bearer token), `Content-Length` (optional if chunked transfer encoding), `Content-Type: application/json; charset=UTF-8`, `X-Upload-Content-Length` (total file bytes to come), `x-upload-content-type` (MIME of the file).

> "You can upload files with any video MIME type (`video/*`) or a MIME type of `application/octet-stream`."

The request body is the `video` resource (metadata only, no media bytes). `part` identifies both the parts written and the parts returned.

### 1.2 Step 2 — save the session URI

> "If your request succeeds, the API server will respond with a `200` (`OK`) HTTP status code, and the response will include a `Location` HTTP header that specifies the URI for the resumable session."

Example response body is empty (`Content-Length: 0`). The `Location` URI (containing an `upload_id`) must be persisted by the publisher before any bytes are sent — this is the recovery anchor for the whole pipeline.

### 1.3 Step 3 — upload the file

`PUT <session URI>` with headers `Authorization`, `Content-Length` (same value as `X-Upload-Content-Length`), `Content-Type` (same as `X-Upload-Content-Type`), body = binary file content. The step-3 example sends the whole file in one request; chunking is an option (1.6).

### 1.4 Step 4 — outcome classes

- Success: "The API server responds with an HTTP `201` (`Created`) response code. The body of the response is the `video` resource that you created."
- Resumable failure: connection lost (no response received), or `5xx` codes `500`, `502`, `503`, `504`. "Your code should use an exponential backoff strategy when resuming uploads after receiving any of these response codes."
- Permanent failure: "the API response will have a `4xx` response code or a `5xx` response code other than the preceding ones" with an error response body.
- Session expiry: "If you send a request with an expired session URI, the server returns a `404` HTTP response code (`Not Found`). In this case, you will need to start a new resumable upload, obtain a new session URI, and start the upload from the beginning using the new URI."
- Session lifetime: "each resumable session URI has a finite lifetime and eventually expires… we recommend starting a resumable upload as soon as you obtain the session URI and resuming an interrupted upload shortly after the interruption occurs." The exact expiry duration is **unknown** (not documented on this page or the videos.insert reference).

### 1.5 Status query and resume (steps 4.1–4.3)

Check status of an interrupted upload: empty `PUT` to the session URI with `Content-Length: 0` and `Content-Range: bytes */CONTENT_LENGTH`.

> "If the upload already completed, regardless of whether it succeeded or failed, the API will return the same response that it sent when the upload originally completed."

This is the documented recovery for the **ambiguous final response** case (client sent the last chunk, connection dropped before/at the `201`): the status query replays the original final response, so the publisher learns the video ID without re-uploading and without creating a duplicate.

> "However, if the upload was interrupted or is still in progress, the API response will have an HTTP `308` (`Resume Incomplete`) response code. In the response, the `Range` header specifies how many bytes of the file have already been successfully uploaded."

`Range` details: indexed from `0` (`0-999999` = first 1,000,000 bytes received); "If nothing has been uploaded yet, the API response won't include the `Range` header." A `Retry-After` header, if present, says when to resume next.

Resume: `PUT` the session URI with `Content-Range: bytes FIRST_BYTE-LAST_BYTE/TOTAL_CONTENT_LENGTH` and the remaining bytes.

> "You cannot upload a noncontinuous block of the binary file. If you try to upload a noncontinuous block, none of the remaining binary content will be uploaded."

Resume must start at exactly (last byte in `Range`) + 1. Overlapping (lower) or skipping (higher) bytes means nothing is uploaded. The HTTP response code the server returns for an invalid range is not documented (**unknown**; the fake server below makes it configurable).

### 1.6 Chunked uploads

> "This approach is rarely necessary and is actually discouraged because it requires additional requests, which have performance implications. However, it might be useful if you are trying to display a progress indicator on a very unstable network."

Chunk rules: "The chunk size must be a multiple of 256 KB" (last chunk exempt); "The chunk size must be the same for each request in the upload sequence with the exception of the last request." Each non-final chunk request returns `308 Resume Incomplete`; when the entire file has been uploaded the server responds `201 Created` with the requested parts of the video resource. After any interruption or `5xx` during chunking: check status first; "Don't assume that the server received all (or none) of the bytes sent in the previous request."

The client-library guide (https://developers.google.com/youtube/data/guides/uploading_a_video, retrieved 2026-12-16) uploads with `chunksize=-1` (single request, resumable) and retries `RETRIABLE_STATUS_CODES = (500, 502, 503, 504)` plus network exceptions with random exponential backoff, `MAX_RETRIES = 10`. It also notes: "Use a positive multiple of 256 KB (such as 1024 * 1024) on unstable connections to transfer smaller chunks."

## 2. videos.insert

Source: https://developers.google.com/youtube/data/reference/rest/v3/videos/insert (retrieved 2026-12-16).

- Upload URI: `POST https://youtube.googleapis.com/upload/youtube/v3/videos`. Metadata URI: `POST https://youtube.googleapis.com/youtube/v3/videos`.
- "This method requires a media upload using the Upload URI; metadata-only requests fail with `400 badRequest`."
- Constraints: "Maximum file size: `256 GiB`… Accepted media MIME types: `video/*`, `application/octet-stream`".
- Parts/defaults: "Every part included in the `Video` request body must also appear in the `part` query parameter. No request body properties are required: omitted `snippet.title` defaults to the `Slug` HTTP header or `"unknown"`, omitted `snippet.categoryId` uses the default category, and omitted `status.privacyStatus` defaults to `public`."
- Writable parts: `brandPartner`, `localizations`, `paidProductPlacementDetails`, `recordingDetails`, `snippet`, `status`.
- Accepted `part` values for the response: `brandPartner`, `contentDetails`, `id`, `liveStreamingDetails`, `localizations`, `paidProductPlacementDetails`, `player`, `recordingDetails`, `snippet`, `statistics`, `status`. "Passing `fileDetails`, `processingDetails`, `suggestions`, or `topicDetails` returns `400 unexpectedPart`." Read-only parts may be requested for the response only.
- Query params: `notifySubscribers` (default `true`), `part[]` (required), plus CMS-only `onBehalfOfContentOwner`/`onBehalfOfContentOwnerChannel`.
- Authorization scopes: `youtube`, `youtubepartner`, `youtube.force-ssl`, `youtube.upload`.
- Quota: "A call to this method uses the dedicated Video Uploads quota bucket (`1` unit per call, with default limits of `100` uploads per day and `100` per minute per project)."
- Method-specific errors (https://developers.google.com/youtube/data/reference/rest/v3/errors, retrieved 2026-12-16): `badRequest (400) badRequest` ("The request doesn't include valid video media content"), `invalidTitle`, `invalidDescription`, `invalidTags`, `invalidCategoryId`, `invalidPublishAt` ("The request metadata specifies an invalid scheduled publishing time"), `uploadLimitExceeded` ("The channel's daily video upload limit has been reached. This is a YouTube platform restriction and is entirely separate from your Google Cloud project's API quota."), `forbidden (403) forbidden`, `forbiddenPrivacySetting`, `forbiddenLicenseSetting`, `notImplemented (501)` ("Direct media-upload requests without prior upload session data aren't handled."), `requestTooLarge (413) uploadTooLarge`.
- The discovery document (revision `20261216`) confirms the response resource `kind` is the fixed string `"youtube#video"` and list responses use `"youtube#videoListResponse"`.

## 3. videos.update and which fields are lost when a part is omitted

Source: https://developers.google.com/youtube/data/reference/rest/v3/videos/update (retrieved 2026-12-16).

- `PUT https://youtube.googleapis.com/youtube/v3/videos` (no upload URI variant).
- "In the `Video` request body, `id` is required, and every part included in the body must also appear in the `part` query parameter. When `part` includes `snippet` and `snippet` is updated, both `snippet.title` and `snippet.categoryId` are required."
- Replace-semantics quote (the core bulk-edit hazard): "When updating a part, omitted properties such as `snippet.description` and `snippet.tags` are cleared, `snippet.defaultAudioLanguage` resets to `"en-US"`, `status.embeddable` and `status.publicStatsViewable` reset to `false`, `status.license` resets to `youtube`, and including `brandPartner` in `part` with an empty or omitted `brandPartner` object removes an existing brand partner link. Omitting `status.privacyStatus`, `status.selfDeclaredMadeForKids`, `status.containsSyntheticMedia`, `snippet.defaultLanguage`, or `recordingDetails.recordingDate` preserves the existing value, except that updating `status` on forced-private or members-only videos requires sending the current `status.privacyStatus` value to avoid a `403 forbiddenPrivacySetting` error."

Preserved when omitted: `status.privacyStatus`, `status.selfDeclaredMadeForKids`, `status.containsSyntheticMedia`, `snippet.defaultLanguage`, `recordingDetails.recordingDate`. Everything else in an included part is cleared/reset. Practical rule for the publisher (matches publishing.md): re-fetch the video, merge intended diffs into the full part, send the whole part with `part` matching the body; never send a partial `snippet`.

- Writable parts: same list as insert. Scope note: **`youtube.upload` is not accepted for `videos.update`** — only `youtube`, `youtubepartner`, `youtube.force-ssl`.
- Errors of note: `invalidTitle` ("The request metadata omits `snippet.title`…"), `conflict (409) conflict` (concurrent update, retry), `UPDATE_TITLE_NOT_ALLOWED_DURING_TEST_AND_COMPARE` (400), `rateLimitExceeded (403)` ("The channel has exceeded its rate limit for changing video privacy settings"), `forbiddenPrivacySetting` (also when "changing private video visibility is temporarily paused for channel security").
- Quota: 50 units per call (quota table, §9).

## 4. Scheduling: status.publishAt rules

Source: https://developers.google.com/youtube/data/reference/rest/v3/videos (REST Resource: videos, retrieved 2026-12-16).

> "`status.publishAt` | `string` The date and time when the video is scheduled to publish, specified in ISO 8601 format. It can be set only if the video's privacy status is `private` and the video has never been published. When calling `videos.update` to set `status.publishAt`, you must also set `status.privacyStatus` to `private`, even if the video is already private. Scheduling a time in the past publishes the video immediately."

Consequences for the publisher: scheduling = insert/update with `status.privacyStatus: "private"` + `status.publishAt` future timestamp; a past timestamp is not an error but publishes immediately; `invalidPublishAt` (400) is returned for "an invalid scheduled publishing time". Any maximum scheduling window (e.g. how far in the future) is **unknown** — not documented on these pages. `madeForKids` is output-only; `selfDeclaredMadeForKids` is the writable declaration (videos resource + `invalidMadeForKids` error on live methods).

## 5. Private-lock for unaudited/unverified projects: REMOVED (2026-11-02)

- Revision history (https://developers.google.com/youtube/data/revision_history, retrieved 2026-12-16), entry "November 2, 2026": "Videos uploaded through the `videos.insert` method from unverified API projects are no longer restricted to private viewing mode. This change reverses the policy announced on July 28, 2020, which restricted videos uploaded from unverified API projects created after that date to private viewing mode until the project completed an audit. If you don't specify a value for the `status.privacyStatus` property in a `videos.insert` request, the uploaded video's privacy status defaults to `public`. Certain uploads might default to `private` based on creator account settings, as explained in the YouTube Help Center." (The July 28, 2020 entry remains in the history describing the old policy.)
- Quota and Compliance Audits guide (https://developers.google.com/youtube/data/guides/quota_and_compliance_audits, retrieved 2026-12-16): "Videos uploaded with the `videos.insert` method from unverified API projects aren't restricted to private viewing mode, so you don't need an audit to upload `public` or `unlisted` videos within your default quota." Audits are now only needed to raise quota above the default allocation.
- videos resource, `status.privacyStatus`: "In a `videos.insert` request, if you don't specify a value for this property, the uploaded video's privacy status defaults to `public`. Videos uploaded from unverified API projects are not restricted to private viewing mode."
- Caveat: a Google issue-tracker thread from 2026-10-13 ("Clarification needed: unverified YouTube Data API projects, private-only uploads and scheduled publication", https://issuetracker.google.com/issues/572863050) reports conflicting statements in docs published 2026-10-13; a Google team reply there says "the statement on the videos.insert reference page is correct." The current pages above are consistent with no-lock. Treat "no private lock" as current official policy; verify once against the live API during the integration spike (permitted only with owner authorization and a private test channel).
- Publishing implication: the publisher must still default to `private`/`unlisted` for early tests by owner choice (publishing.md), but no API-level forced-private lock should be assumed or coded for; creator account settings can still make uploads default to private.

## 6. Processing status fields

Source: https://developers.google.com/youtube/data/reference/rest/v3/videos (retrieved 2026-12-16). `processingDetails` is owner-only ("This data can only be retrieved by the video owner"; requesting it for a non-owned video returns `forbidden (403)`, per videos.list errors).

- `status.uploadStatus` (output only): `uploaded`, `processed`, `failed`, `rejected`, `deleted`.
- `status.failureReason` (present when upload failed): `conversion`, `invalidFile`, `emptyFile`, `tooSmall`, `codec`, `uploadAborted`.
- `status.rejectionReason` (present when rejected): `copyright`, `inappropriate`, `duplicate`, `termsOfUse`, `uploaderAccountSuspended`, `length`, `claim`, `uploaderAccountClosed`, `trademark`, `legal`.
- `processingDetails.processingStatus`: `processing`, `succeeded`, `failed`, `terminated`.
- `processingDetails.processingProgress`: `partsTotal`, `partsProcessed`, `timeLeftMs` (all stringified integers). "The `processingProgress` object is designed to be polled…"; progress percentage = `100 * partsProcessed / partsTotal`, and "the calculated progress could periodically decrease" because partsTotal can grow.
- `processingDetails.processingFailureReason` (only when failed): `uploadFailed`, `transcodeFailed`, `streamingFailed`, `other`.
- Availability flags: `fileDetailsAvailability`, `processingIssuesAvailability`, `tagSuggestionsAvailability`, `editorSuggestionsAvailability` (`available`/`inProgress`, omitted if `terminated`); `thumbnailsAvailability` (`available`/`inProgress`/`notAvailable`).
- `suggestions.processingErrors` (e.g. `notAVideoFile`, `docFile`, `archiveFile`, `unsupportedSpatialAudioLayout`) indicate the status "will almost certainly become `failed`".
- `fileDetails` (resolution, codecs, `durationMs`, `widthPixels`/`heightPixels` per stream) returns fully only when `processingDetails.fileDetailsAvailability` is `available`.
- The current videos resource lists no `synchronization` part (searched the fetched page and discovery schema; no match). The old `synchronization` guidance is not part of the current docs — treat as gone/unknown rather than implementable.
- Publisher polling plan implied by docs: after `201`, poll `videos.list?part=id,snippet,status,processingDetails` (owner token) until `status.uploadStatus == processed` and/or `processingDetails.processingStatus == succeeded`; treat `failed`/`rejected`/`terminated` as terminal failures with their reason enums. Note the insert response itself only carries the parts requested in `part`.

## 7. captions.insert

Source: https://developers.google.com/youtube/data/reference/rest/v3/captions/insert (retrieved 2026-12-16).

- Upload URI: `POST https://youtube.googleapis.com/upload/youtube/v3/captions`. "This method requires a media upload. Send the request to the upload URI; metadata-only requests to the metadata URI fail with `400 contentRequired`."
- "Uploaded files must include timing information and conform to these constraints: Maximum file size: 20 MiB (files over 20 MiB up to the 100 MiB upload endpoint limit fail with `503 backendError`; files over 100 MiB fail with `413 uploadTooLarge`). Accepted media MIME types: `text/xml`, `application/octet-stream`, `*/*`."
- Metadata: "In the `Caption` request body, specify values for `snippet.videoId`, `snippet.language`, and `snippet.name` (up to 150 UTF-8 bytes). You can optionally set `snippet.isDraft`. Setting any other `snippet` property fails with `400 invalidMetadata`."
- `part[]` must be `snippet` (or `id,snippet`). The `sync` parameter is deprecated: "Auto-syncing through the API is no longer supported; uploaded caption files must include timing information."
- Scopes: `youtubepartner`, `youtube.force-ssl` only (not `youtube`, not `youtube.upload`).
- Quota: 400 units per call (quota table §9).
- Errors: `duplicate`/`conflict (409) captionExists` — "The specified video already has a caption track with the given `snippet.language` and `snippet.name`. A video can have multiple tracks for the same language, but each track must have a different name." Also `videoNotFound (404)`, `nameTooLong (400)`, `contentRequired (400)`, `backendError (503)`, `uploadTooLarge (413)`.
- Verification path for the publisher: `captions.list?videoId=…` (50 units) returns existing tracks; a track must be verified after upload per publishing.md. Draft (`isDraft`) tracks are not servable (captions.download errors note draft tracks need owner read permissions). The exact wire format for combining Caption metadata + media file (multipart vs resumable-with-body) is not spelled out on this page — the client libraries send multipart; treat the multipart shape as an assumption to confirm in the spike (**partly unknown**).

## 8. playlistItems.insert and duplicate behaviour

Source: https://developers.google.com/youtube/data/reference/rest/v3/playlistItems/insert (retrieved 2026-12-16).

- `POST https://youtube.googleapis.com/youtube/v3/playlistItems?part=snippet,…`.
- "In the `PlaylistItem` request body, specify values for `snippet.playlistId` and `snippet.resourceId` (with `kind` set to `youtube#video` and `videoId` set to the video ID). You can optionally set `snippet.position` if the playlist uses manual sorting. All other request body fields (including `contentDetails.note`, `contentDetails.startAt`, and `contentDetails.endAt`) are ignored; call `playlistItems.update` after inserting to set `contentDetails.note`."
- `part` must include `snippet`; any other populated part must be listed too.
- Duplicates are rejected, not silently created: `duplicate (409) videoAlreadyInPlaylist` — "The video that you are trying to add to the playlist is already in the playlist." (errors page, retrieved 2026-12-16). Also `forbidden (403) playlistContainsMaximumNumberOfVideos` and `playlistItemsNotAccessible`.
- Reconciliation implication for publishing.md ("retries that check existing membership; avoid duplicates"): either pre-check with `playlistItems.list?playlistId=…&part=snippet` (1 unit) and treat `409 videoAlreadyInPlaylist` as success-on-retry, or insert and map the 409 to "already a member". A retry after a lost response is safe: the second insert either succeeds (item absent) or returns the deterministic 409.
- Scopes: `youtube`, `youtubepartner`, `youtube.force-ssl`. Quota: 50 units per insert; `playlistItems.list` 1 unit.

## 9. Quota costs and the daily default

Source: https://developers.google.com/youtube/data/determine_quota_cost (retrieved 2026-12-16).

> "All API requests, including invalid requests, incur a quota cost of at least one point. Projects that enable the YouTube Data API have a default quota allocation of 100 `search.list` calls, 100 `videos.insert` calls, and 10,000 units per day combined for all other endpoints… Daily quotas reset at midnight Pacific Time (PT)."

Costs relevant to the publisher (per call): `videos.insert` 1 (own bucket: 100/day default, 100/minute per project per the insert reference), `videos.update` 50, `videos.list` 1, `captions.insert` 400, `captions.list` 50, `captions.delete` 50, `captions.download` 200, `playlistItems.insert` 50, `playlistItems.list` 1, `playlistItems.update` 50, `playlistItems.delete` 50, `playlists.insert` 50, `playlists.list` 1, `thumbnails.set` 50, `search.list` 1 (own bucket 100/day). Budget example: one upload + poll (1) + one bulk metadata update (50) + two caption inserts (800) + three playlist memberships (150) ≈ 1,001 units — fine at default, but caption-heavy backfills (400 each) exhaust 10,000 in ~25 inserts.

- Over quota: `quotaExceeded (403)` — "The requested operation requires more resources than the quota allows." (core errors page). Global-domain variants exist (`dailyLimitExceeded`, `rateLimitExceeded`, HTTP 429 `rateLimitExceeded`).
- Raising quota requires a compliance audit (quota_and_compliance_audits guide): audit form, 12-month validity for extensions, periodic audits, change-of-control form.
- Separate platform limit: the channel daily video upload limit (`uploadLimitExceeded`, support.google.com/youtube/answer/10383400) is independent of API quota.

## 10. OAuth scopes

Source: https://developers.google.com/youtube/data/guides/authentication (retrieved 2026-12-16). "Request the most narrow scope that supports your application's functionality."

| Scope | Documented description |
|---|---|
| `https://www.googleapis.com/auth/youtube` | "Manage your YouTube account." |
| `https://www.googleapis.com/auth/youtube.force-ssl` | "See, edit, and permanently delete your YouTube videos, ratings, comments, and captions." |
| `https://www.googleapis.com/auth/youtube.upload` | "Manage your YouTube videos." |
| `https://www.googleapis.com/auth/youtube.readonly` | "View your YouTube account." |
| `https://www.googleapis.com/auth/youtubepartner` | "View and manage your assets and associated content on YouTube." (CMS partners) |
| `https://www.googleapis.com/auth/youtube.channel-memberships.creator` | Channel members list. |
| `https://www.googleapis.com/auth/youtubepartner-channel-audit` | Audit-process private channel info. |

Per-method acceptance (from the method reference pages): `videos.insert` accepts all four of `youtube`/`youtubepartner`/`youtube.force-ssl`/`youtube.upload`; `videos.update` and `playlistItems.insert` accept `youtube`/`youtubepartner`/`youtube.force-ssl` (no `youtube.upload`); `captions.insert` accepts only `youtubepartner`/`youtube.force-ssl`. **Consequence:** a publisher that uploads, edits metadata, verifies captions and manages playlists needs `youtube` or `youtube.force-ssl`, not just `youtube.upload`; `youtube.upload` alone cannot do updates or captions. Whether `youtube.upload`/`force-ssl` being "sensitive" scopes triggers Google verification/consent-screen limits for unverified apps is a Google Identity policy question not covered on the pages fetched here — **unknown/unverified** in this pass.

Token mechanics (same page): access tokens short-lived; refresh via `POST https://oauth2.googleapis.com/token` with `grant_type=refresh_token`; server-side apps request `access_type=offline` for refresh tokens; refresh-token issuance is rate-limited per client-user; revoke via `POST https://oauth2.googleapis.com/revoke?token=…`; API keys only for public-data reads.

## 11. Shorts eligibility

Source: https://support.google.com/youtube/answer/15424877 (retrieved 2026-12-16).

> "**Videos uploaded after October 15, 2024:** Any videos uploaded on or after this date with a square or vertical aspect ratio up to three minutes in length will be categorized as Shorts on YouTube." (Standard YouTube channels.)

- Official Artist Channels: same rule but "Videos uploaded after December 8, 2025".
- Before those dates → long-form on the Watch Page.
- "Any Short that is over one minute in duration with an active copyright claim of any type… will be blocked globally on YouTube."
- This matches publishing.md ("square or vertical video up to three minutes"; no fixed 60-second limit).
- API surface: the videos resource fetched here exposes no Shorts-classification field (no match for a shorts flag in the resource schema); classification follows from aspect ratio + duration, which the API reports via `fileDetails` video streams (`widthPixels`/`heightPixels`, `aspectRatio`) and `contentDetails.durationMs` (owner-only processing data). The revision history also notes `thumbnails.set` "now supports uploading custom thumbnails for YouTube Shorts after video processing is complete" and a `shortsAspectRatio` property on the `thumbnails` resource (entry dated before 2026-11-02; exact date not captured — treat as recent, verify at implementation). How YouTube's classifier treats edge cases (e.g. exactly 3:00, 4:3 letterboxed vertical) is **unknown**.

## 12. Synthetic content disclosure

Source: https://developers.google.com/youtube/data/reference/rest/v3/videos (retrieved 2026-12-16) and revision history (retrieved 2026-12-16).

> "`status.containsSyntheticMedia` | `boolean` In a `videos.insert` or `videos.update` request, allows the channel owner to disclose that a video contains realistic **Altered or Synthetic** (A/S) content (echoed in write responses, not returned by `videos.list`)."

- Added 2024-10-30 (revision history): "To indicate whether a video contains A/S content, set the `status.containsSyntheticMedia` property. This property can be set when calling the `videos.insert` or `videos.update` methods."
- Examples given: making a real person appear to say/do something they didn't; altering footage of a real event or place; generating a realistic scene that did not occur.
- Publisher notes: write-only field — verification must use the insert/update response, not `videos.list`; `videos.update` preserves it when omitted (§3); the policy definition lives at support.google.com/youtube/answer/14328491 (listed in publishing.md; not re-fetched in this pass). For this studio (self-hosted synthetic renders), the conservative default is `containsSyntheticMedia: true` whenever output is AI-generated/altered, pending owner policy confirmation.

## 13. Unknown / unverified list

1. Exact resumable session expiry duration (only the `404` behaviour is documented).
2. HTTP response for a noncontinuous/overlapping `Content-Range` resume (docs say nothing is uploaded; code unspecified).
3. Maximum scheduling horizon for `status.publishAt`.
4. Whether `youtube.upload`/`youtube.force-ssl` sensitive-scope verification limits apply to our unverified project (Google Identity policy, not fetched).
5. Exact captions.insert multipart wire format (metadata + media) — client-library behaviour, not spelled out on the reference page.
6. YouTube's Shorts classifier edge cases; no API field reports Shorts classification.
7. The `youtube.quota` error `domain` string (core_errors confirms API-specific domains exist, e.g. `youtube.parameter`, but the exact quota domain string was not shown).
8. Everything above is documentation-only; none of it was tested against the live API (task rule). The private-lock reversal (§5) has a known docs-inconsistency complaint in Google's issue tracker from Oct 2026.

## 14. Specification: FAKE YouTube server for tests

Purpose: a deterministic, local HTTP double of exactly the endpoints the publisher uses, with injectable faults, so upload recovery, reconciliation, quota handling and scope errors can be tested without the real API. This is a spec for a future spike (likely `spikes/fake-youtube/`, Python via uv, stdlib `http.server` or pinned starlette/uvicorn, port in 9000–9999); no implementation exists yet and none was built as part of this research task.

### 14.1 Global behaviour

- Paths mirror the real API: `/upload/youtube/v3/videos`, `/youtube/v3/videos`, `/youtube/v3/captions`, `/upload/youtube/v3/captions`, `/youtube/v3/playlistItems`, plus test-only `/__test/*` (below).
- Auth: every API request must carry `Authorization: Bearer <token>`. Tokens are `fake-<channelId>-<scopes-csv>`; the server parses channel and scopes from the token. Missing/empty/unknown-prefix token → `401` with reason `authError`. Valid token lacking a scope the method requires → `403` reason `insufficientPermissions` (both documented on the errors/core_errors pages).
- Error envelope, exactly per the core_errors sample (https://developers.google.com/youtube/data/reference/rest/v3/core_errors, retrieved 2026-12-16):

```json
{
  "error": {
    "errors": [
      { "domain": "<domain>", "reason": "<reason>", "message": "<message>" }
    ],
    "code": 400,
    "message": "<message>"
  }
}
```

  `domain` is `global` for core reasons and `youtube.<area>` for API-specific ones (the page confirms API-specific domains exist, e.g. `youtube.parameter`; the exact quota domain string is an assumption, §13.7).
- All JSON responses: `Content-Type: application/json; charset=UTF-8`.
- Deterministic IDs: videos `fakevid0001`-style 11-char counters, captions `fakecap0001`, playlist items `fakeitem0001`, sessions `fakesess0001`, etags `"fake-etag-<n>"`. IDs are assigned in creation order so tests can assert exact values.
- Injectable clock: time advances only via `POST /__test/clock/advance {"seconds": N}` (or per-request virtual latency), never wall clock, so session expiry and processing timelines are deterministic and tests never sleep.
- Request log: every request is appended to an in-memory log (method, path, query, selected headers, body length, parsed `Content-Range`, response status). Exposed via `GET /__test/requests`. `POST /__test/reset` wipes all state. `GET /__test/state` dumps sessions/videos/captions/playlistItems/quota counters.
- Faults are set via `POST /__test/faults {"set": {"<name>": <params>}, "clear": ["<name>"]}` or per-request via `X-Test-Fault: <name>=<params>` (one-shot). Unknown fault names → 400.

### 14.2 `POST /upload/youtube/v3/videos` — session initiation

Query: `uploadType` (must be `resumable`, else `400 badRequest`), `part[]` (required CSV).
Request headers: `Authorization`, `Content-Type: application/json; charset=UTF-8`, `X-Upload-Content-Length: <total bytes>`, `X-Upload-Content-Type: <mime>` (accept `video/*` or `application/octet-stream`; other → `400`).
Body: `Video` resource JSON (metadata only).

Validation and errors:
- Every part present in the body must appear in `part[]`; else `400 invalidParameter`.
- Only writable parts accepted in the body (`brandPartner`, `localizations`, `paidProductPlacementDetails`, `recordingDetails`, `snippet`, `status`); output-only parts in the body → `400`.
- `part[]` containing `fileDetails`, `processingDetails`, `suggestions` or `topicDetails` → `400 unexpectedPart` (documented).
- `status.privacyStatus` not in `public|unlisted|private` → `403 forbiddenPrivacySetting`.
- `status.publishAt` present: require `privacyStatus == "private"`, else `400 invalidPublishAt` (documented rule; the exact rejection code for the mismatch is an assumption).
- Quota: charge 1 unit of the dedicated upload bucket at initiation (matches "1 unit per call", 100/day, 100/min). If the bucket is exhausted (or a `quota_exceeded` fault is armed) → `403 quotaExceeded` envelope. Optional per-minute counter configurable.

Success response:

```
HTTP/1.1 200 OK
Location: http://127.0.0.1:<port>/upload/youtube/v3/videos?uploadType=resumable&upload_id=fakesess0001&part=snippet,status
Content-Length: 0
```

State created: `{id, totalBytes, receivedBytes: 0, metadata, requestedParts, createdAt, expiresAt: now + ttl}`. Default `ttl` is large (e.g. 24h virtual); the `expired_session` fault shortens or forces it.

### 14.3 `PUT <session URI>` — chunk, status query, completion

Three modes, selected by request shape:

1. **Status query** — `Content-Length: 0` and `Content-Range: bytes */<total>`:
   - Expired session → `404` reason `notFound` (documented).
   - Upload already completed → replay the stored final response byte-for-byte (`201` + video JSON). This is the idempotency anchor for the lost-final-response fault: the same video ID comes back, no new video is created.
   - Otherwise → `308 Resume Incomplete` with `Range: bytes=0-<receivedBytes-1>`; omit `Range` entirely when `receivedBytes == 0` (documented). Include `Retry-After: <seconds>` when the `http_503`/backoff fault is armed.
2. **Chunk PUT** — `Content-Range: bytes <start>-<end>/<total>` with body:
   - `total` must equal the session's `totalBytes`, else `400` (assumption; code configurable).
   - `start` must equal `receivedBytes`; otherwise reject with `400` (assumption; docs only say "none of the remaining binary content will be uploaded") and do not advance state. This lets tests assert the client resumes at exactly `Range`+1.
   - Append bytes, set `receivedBytes = end + 1`.
   - If `receivedBytes < totalBytes` → `308 Resume Incomplete` + `Range: bytes=0-<receivedBytes-1>`.
   - If `receivedBytes == totalBytes` → create the video (assign ID), store the final response, return `201 Created` + video JSON:

```json
{
  "kind": "youtube#video",
  "etag": "\"fake-etag-1\"",
  "id": "fakevid0001",
  "snippet": { "...echo requested parts..." },
  "status": {
    "uploadStatus": "uploaded",
    "privacyStatus": "private",
    "embeddable": true,
    "publicStatsViewable": false,
    "license": "youtube",
    "madeForKids": false,
    "containsSyntheticMedia": true
  }
}
```

   Only the `part[]`-requested parts are echoed, plus `id`/`etag`/`kind`; `containsSyntheticMedia` is echoed here but must NOT appear in `videos.list` responses (§12).
3. **Whole-file PUT without `Content-Range`** (guide step 3): treat body as bytes `0..total-1`; `Content-Length` must equal `totalBytes`, else `400`. Same completion rules.

A direct media PUT without a prior session (e.g. PUT to the bare upload URI) → `501 notImplemented` ("Direct media-upload requests without prior upload session data aren't handled.", documented).

### 14.4 `PUT /youtube/v3/videos` — videos.update (metadata)

Query `part[]` required. Body: `Video` with `id`.

- Missing `id` → `400 required`; unknown `id` → `404 videoNotFound`.
- Body parts must all appear in `part[]`; `part` includes `snippet` → `snippet.title` and `snippet.categoryId` required, else `400 invalidTitle` / `invalidCategoryId`.
- Implement the documented clear/preserve semantics (§3) exactly, so tests prove the publisher's re-fetch-and-merge logic: omitted non-preserved fields in an included part are cleared/reset (`snippet.description`/`snippet.tags` removed; `snippet.defaultAudioLanguage` → `"en-US"`; `status.embeddable`/`status.publicStatsViewable` → `false`; `status.license` → `"youtube"`; empty `brandPartner` object unlinks). Preserved when omitted: `status.privacyStatus`, `status.selfDeclaredMadeForKids`, `status.containsSyntheticMedia`, `snippet.defaultLanguage`, `recordingDetails.recordingDate`.
- Setting `status.publishAt` requires `status.privacyStatus == "private"` in the same request; violation → `400 invalidPublishAt` (assumption on the code; the rule itself is documented).
- Token scopes checked against `youtube|youtubepartner|youtube.force-ssl` (NOT `youtube.upload`).
- Charge 50 units of the shared bucket; exhaustion → `403 quotaExceeded`.
- `conflict_409` fault → `409 conflict` envelope for retry testing.
- Success: `200` + full `Video` resource limited to requested parts + `id`/`etag`/`kind`.

### 14.5 Read endpoints (verification and polling)

- `GET /youtube/v3/videos?part=…&id=…` (videos.list, 1 unit shared bucket). Response envelope: `{"kind": "youtube#videoListResponse", "etag": "...", "pageInfo": {"totalResults": N, "resultsPerPage": N}, "items": [Video, ...]}`. Processing timeline per video, driven by the virtual clock: `status.uploadStatus` stays `uploaded` until `processingDelaySec` (default e.g. 5 virtual seconds) after completion, then `processed`; `processingDetails` (owner token only; non-owner → omit part or `403 forbidden`, per videos.list errors) shows `processingStatus: "processing"` with `processingProgress` ramping (`partsTotal` default 10, `partsProcessed` advances per poll by `processingStep`, `timeLeftMs` decreases), then `succeeded`. Faults can pin `processing`, or force terminal `failed`/`rejected`/`terminated` with the documented reason enums (§6).
- `GET /youtube/v3/captions?videoId=…&part=snippet` (captions.list, 50 units). `{"kind": "youtube#captionListResponse", "etag": "...", "items": [{"kind": "youtube#caption", "id": "...", "etag": "...", "snippet": {"videoId": "...", "language": "...", "name": "...", "isDraft": false}}]}`. Unknown `videoId` → `404 videoNotFound`.
- `GET /youtube/v3/playlistItems?playlistId=…&part=snippet` (playlistItems.list, 1 unit). `{"kind": "youtube#playlistItemListResponse", …}` (list-kind pattern follows the other `*ListResponse` kinds in the discovery doc; the exact playlistItems list-kind string was not re-verified here — minor assumption). Items carry `snippet.{playlistId, resourceId{kind, videoId}, position, title}`.

### 14.6 Remaining write endpoints

- `POST /upload/youtube/v3/captions?part=snippet` (captions.insert, 400 units). Accepts `multipart/related` with one `application/json; charset=UTF-8` part containing the `Caption` metadata resource and one media part (the caption file) — wire format is an assumption (§13.5); also accept a resumable-style variant only if the spike confirms it. Rules: unknown `snippet.videoId` → `404 videoNotFound`; existing track with same `language`+`name` → `409 captionExists`; `name` > 150 UTF-8 bytes → `400 nameTooLong`; any `snippet` field other than `videoId`/`language`/`name`/`isDraft` → `400 invalidMetadata`; file > 20 MiB → `503 backendError`; > 100 MiB → `413 uploadTooLarge`; file without timing cues → `400` (assumption; docs require timing but give no reason code). Requires scopes `youtube.force-ssl` or `youtubepartner`. Success: `200` (assumption on status code) + `Caption` resource `{"kind": "youtube#caption", "id": "fakecap0001", "etag": "...", "snippet": {...}}`.
- `POST /youtube/v3/playlistItems?part=snippet` (playlistItems.insert, 50 units). Body: `snippet.playlistId` + `snippet.resourceId{kind: "youtube#video", videoId}`, optional `snippet.position`; `contentDetails.*` in the body is ignored (documented). Unknown playlist → `404` (reason `playlistNotFound`, assumption); unknown video → `404 videoNotFound`; membership already exists → `409 videoAlreadyInPlaylist` (deterministic, so retry-after-lost-response is safe); playlist full → `403 playlistContainsMaximumNumberOfVideos`. Success: `200` + `PlaylistItem` `{"kind": "youtube#playlistItem", "id": "fakeitem0001", "etag": "...", "snippet": {"playlistId": "...", "resourceId": {"kind": "youtube#video", "videoId": "..."}, "position": "0", "title": "..."}, "contentDetails": {"videoId": "...", "note": "", "startAt": None, "endAt": None}, "status": {"privacyStatus": "private"}}`. Scopes `youtube|youtubepartner|youtube.force-ssl`.

### 14.7 Injectable faults

Set globally via `/__test/faults` (with params: scope `upload|video|caption|playlist|all`, count, delay, etc.) or one-shot via `X-Test-Fault` header.

| Fault | Server behaviour | Expected publisher behaviour |
|---|---|---|
| `drop_mid_chunk` (after byte N of a chunk) | Close the TCP connection mid-body, no response | Client sees a network error; issues status query; resumes from `Range`+1; never overlaps/skips |
| `http_503` / `http_500` / `http_502` / `http_504` (nth call or always, optional `Retry-After`) | Error envelope with documented reason (`backendError`/`internalError`) | Exponential backoff, then status query + resume; no duplicate video |
| `lost_final_response` (session-scoped) | After storing all bytes, close connection before sending `201` | Client status-queries; gets replayed `201` with the original ID; video count stays 1 |
| `expired_session` (after T virtual seconds, or immediately) | Every request to the session URI → `404 notFound` | Client starts a new session; publisher reconciles first (check whether a video already exists) to avoid duplicates |
| `quota_exceeded` (bucket armed or naturally exhausted) | `403 quotaExceeded` on the charged call | Client stops retrying that call, records failed operation; no partial side effects duplicated |
| `slow_processing` / `fail_processing` (reason configurable) | `processingStatus` pinned `processing` or terminal `failed`; `uploadStatus`/reason enums per §6 | Client polls with backoff; classifies terminal failure vs still-processing |
| `scope_denied` / `token_expired` | `403 insufficientPermissions` / `401 authError` | Client surfaces auth error; does not retry indefinitely |
| `conflict_409` (videos.update) | `409 conflict` | Client re-fetches and retries the update |
| `upload_limit` (channel daily cap) | `400 uploadLimitExceeded` | Client distinguishes platform limit from API quota; halts uploads |
| `rate_limit` | `403 rateLimitExceeded` or `429` | Backoff and retry |
| `noncontiguous_range` | Reject out-of-order `Content-Range` with `400` (assumption code) | Client trusts `Range` header exclusively for resume position |
| `duplicate_caption` / `duplicate_playlist_item` | Deterministic `409` on second insert | Client maps 409 to already-exists success after membership check |

### 14.8 Assertion hooks and determinism

- `GET /__test/requests?since=<n>` returns the ordered request log; tests assert e.g. "exactly one `201` per video ID", "a status query was issued after every `drop_mid_chunk`", "no PUT was sent to a URI that returned `404`", "quota charged once per call".
- `GET /__test/state` returns counts and full objects; tests assert no duplicate videos/captions/playlist items after fault recovery.
- `POST /__test/clock/advance` drives session expiry and processing timelines; `POST /__test/reset` restores a clean state. Same fault script ⇒ identical logs (no randomness, no real sleeps).

### 14.9 Out of scope for the fake server

OAuth token endpoint, live streaming, search, comments, thumbnails.set, CMS delegation parameters, captions.download/update/delete, playlist creation: return `401`/`404`/`501 notImplemented` as appropriate. The server must make no outbound network calls and store no real credentials. Generated test media stays in `out/` (gitignored) per project rules.

## 15. Implications for publishing.md (cross-check)

- "distinguish requested/processing/processed/published/scheduled/failed/unknown" maps to: requested = session created; processing = `uploadStatus: uploaded` + `processingDetails.processingStatus: processing`; processed = `uploadStatus: processed` (+ `processingStatus: succeeded`); published = `privacyStatus` public/unlisted past `publishAt`; scheduled = `privacyStatus: private` + future `publishAt`; failed = `uploadStatus: failed/rejected` or `processingStatus: failed/terminated` with reason enums; unknown = ambiguous final response pending status query / expired session without reconciliation.
- "Handle ambiguous completion or session expiry before retrying to prevent duplicate videos" is directly supported by §1.5 (status query replays the final response) and §14.3 (idempotent replay).
- Bulk edits must re-fetch and merge whole parts (§3); captions verification via `captions.list` (§7); playlist membership via `playlistItems.list` + deterministic `409` (§8).
- Default scope choice for the integration: `youtube` (or `youtube.force-ssl`) rather than `youtube.upload`, because update/captions require them (§10).
- No private-lock code should be written (§5), but creator-account default-private behaviour (§5 quote) means "requested private" may silently become the account default — record the API response's actual `privacyStatus`, not the requested one.
