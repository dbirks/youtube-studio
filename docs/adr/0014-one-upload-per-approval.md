# ADR 0014: One upload per approval, claimed on the database clock

- Status: Built and tested offline; acceptance proposed — accepted by implementation, David has not confirmed
- Date: 2026-12-17
- Refines: [0009](0009-publishing-boundaries.md)

## Context

ADR 0009 requires that explicit approval publishes exactly once and that interrupted uploads
reconcile without duplicate videos. Adversarial review of the publisher found concrete ways the
first implementation could upload twice: two runners claiming the same operation, two processes
racing, and application clock jumps moving lease expiry. Evidence: `docs/overnight-log.md:100`
("Publisher: 24 of 24 proven bugs fixed ... Never contacted Google").

## Alternatives

- Rely on in-process locks or the app clock for leases: rejected; processes on different hosts
  share no in-process state, and the app clock can jump (`backend/src/studio/publish/pg_store.py:27`).
- Hand over a claim as soon as a lease expires: rejected; an expired lease proves nothing about
  whether bytes were already sent.
- Let a retry re-upload when uncertain: rejected by ADR 0009; a duplicate video is worse than a
  stalled one.

## Decision

One upload per approval, enforced by database claims and leases on the database clock:

1. Every approval creates claims in a `publish_claim` table: one keyed by the approval intent
   digest, one keyed by `(channel_id, render_sha256)`, both with partial unique indexes
   (`backend/migrations/versions/0004_publish_claim.py`).
2. Leases are held by `publish_operation.lease_holder` / `lease_expires_at`, compared and written
   using `extract(epoch from clock_timestamp())` so the database clock, not the app clock,
   decides expiry (`backend/src/studio/publish/pg_store.py:452-491`). Saves are
   compare-and-swap on `(lease_holder, version)`.
3. A claim held by a different operation is handed over only when the old operation's persisted
   state proves nothing was sent: state is final-failed, no `video_id`, no upload-session URI,
   `all_bytes_sent` false and `received_bytes == 0`
   (`state_proves_untouched_failure`, `backend/src/studio/publish/operation.py:93-110`;
   `_handover_or_refuse`, `backend/src/studio/publish/pg_store.py:354-383`). Otherwise the
   operation refuses and keeps the claim.
4. An approval that no longer matches the current intent raises `ApprovalStale` rather than
   publishing (`backend/src/studio/publish/operation.py:782`); the intent digest covers every
   publishable field (`backend/src/studio/publish/intent.py:112`).

## Consequences

- Conservative handover can strand a claim when proof is incomplete; that needs owner
  reconciliation instead of risking a duplicate upload.
- Migration 0004 documents that legacy `(channel, render)` pairs pre-dating the claims table are
  unrecoverable and must be reconciled manually.
- Two concurrent processes and two titles for the same file each produce exactly one upload.

## Verification

- `backend/tests/publish/test_adversarial.py:118` — two concurrent processes on one operation
  upload once; `:369`, `:730`, `:781` — same render approved with two titles uploads once,
  changed-intent approval raises stale.
- `backend/tests/publish/test_crash_recovery.py` — interruption and reconciliation paths.
- All against a fake YouTube server (`backend/tests/publish/fake_youtube.py`); the real Google
  API has never been called (`docs/overnight-log.md:100`).

## Evidence

Claims table and lease columns: `backend/migrations/versions/0004_publish_claim.py`. Database
clock: `backend/src/studio/publish/pg_store.py:27,452-491`. Handover proof:
`backend/src/studio/publish/operation.py:93-110,782`.
