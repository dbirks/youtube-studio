# YouTube publishing and organization

Starts with one channel; connection model may support more later, no multi-tenant product. Projects/topics stay independent from playlist memberships. Allow import/list existing channel videos and playlists, suggest one or more playlist memberships, let owner manage/create and reconcile them. Publishing is not required for a learning project and future subject domains can be different playlists. No automatic publication by proactive agents.

## Approval and lifecycle

Record selected immutable revision and render checksum, metadata/title/description/tags/category/language/captions/target channel/visibility/schedule/playlist choices as an explicit owner-approved intent. Show preview and intended changes. Only separate publisher has OAuth credential access and checks approval against exact intent; changed video or materially changed intent invalidates approval. Allow export/manual upload fallback. Use authorized user OAuth; secret storage and scopes chosen during integration spike, not in client. Keep server-side encrypted/secret storage for refresh tokens. Revoke/reconnect and ensure channel explicitly verified.

Upload resumably with persisted session/reconciliation, distinguish requested/processing/processed/published/scheduled/failed/unknown status from YouTube's actual state. Handle ambiguous completion or session expiry before retrying to prevent duplicate videos. Poll and record returned video ID and links; do not declare visible before verifying. Upload timed caption file and verify track; link playlist items by remote item/video/playlist IDs with retries that check existing membership; avoid duplicates. Handle partial success and log corrections. Explicit owner chooses scheduling/visibility, default draft/private for early tests. Current Shorts classification and API policy may change; verify current docs and actual test behavior before implementation. For standard channels YouTube currently documents square or vertical video up to three minutes as Shorts; don't require a fixed 60-second limit.

## Bulk operations

Filter channel videos by status/topic/playlist/tags/date, select explicitly. Append/prepend/replace text (e.g. common description footer), metadata changes with preview/diff per selected video, preserve unrelated fields. Agent may propose semantic changes but owner approves actual diffs. Re-fetch current metadata before update and avoid wiping fields if the snippet part is replaced; retain mandatory fields title/category and other desired snippet properties. Reconcile post-write, report partial failures and retry selected failures only. Store publish-operation audit with sanitized logs, no credential leak. Respect API quotas, platform policies and rights; no scraped third-party media without relevant authorization/rights assessment. Source links/quotes in descriptions and license attributions preserved. Synthetic content disclosure assessed for actual output according to YouTube rules.

## Official references (checked 2026-12-16, verify again at implementation)

- [videos.insert](https://developers.google.com/youtube/data/reference/rest/v3/videos/insert) / [resumable uploads](https://developers.google.com/youtube/data/guides/using_resumable_upload_protocol)
- [videos.update](https://developers.google.com/youtube/data/reference/rest/v3/videos/update)
- [captions.insert](https://developers.google.com/youtube/data/reference/rest/v3/captions/insert), [caption implementation](https://developers.google.com/youtube/data/guides/implementation/captions)
- [Playlists](https://developers.google.com/youtube/data/guides/implementation/playlists), [playlistItems.insert](https://developers.google.com/youtube/data/reference/rest/v3/playlistItems/insert)
- [Shorts rules](https://support.google.com/youtube/answer/15424877), [quota/audit](https://developers.google.com/youtube/data/guides/quota_and_compliance_audits), [altered/synthetic content](https://support.google.com/youtube/answer/14328491)
- [Originality/monetization guidance](https://support.google.com/youtube/answer/1311392), [Audio Library](https://support.google.com/youtube/answer/3376882)
No OAuth credentials, channel access or live YouTube upload tested. Test against owner's explicitly authorized channel in private/unlisted mode.
