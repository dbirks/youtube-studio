# ADR 0009: Single channel, playlists, explicit publishing approval

- Status: Accepted
- Date: 2026-12-16

## Context
Studio is for private creative work with a single initial YouTube channel and room for future playlists and topics.

## Decision
Model channel and playlist identifiers; no multitenancy UI initially. Owner approves an immutable candidate plus intended visibility, channel and metadata before upload/publish. Keep YouTube IDs and operation states; bulk metadata edits are previewable, confirmed and reconciled. Director cannot publish or silently alter a live video.

## Alternatives and consequences
Automatic publishing is convenient but undermines editorial control. A fully multi-channel product expands scope; preserving a channel ID is cheap.

## Validation
Approve a candidate, change it, and confirm old approval cannot publish new bytes. Reconcile upload interruption without duplicate video; preview and confirm a bulk description change.

Refined by: [0014](0014-one-upload-per-approval.md) records the built mechanism (claims table, database-clock leases, handover only on proof nothing was sent).

See [architecture](../architecture.md), [product requirements](../product-spec.md), and [research ledger](../research/README.md) for related contracts and experiments.
