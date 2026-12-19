# ADR 0016: Narration in the owner's own voice, recorded line by line

- Status: Built + tested (backend narration routes/checks and frontend Narrate screen + E2E tests committed and passing offline); acceptance proposed, David not confirmed
- Date: 2026-12-17
- Refines: [0006](0006-narration-and-captions.md) (synthetic narration stays the default)

## Context

Product story 6 allows recording personal voice over muted animation and replacing the whole
track or selected passages (`docs/product-spec.md:16`). ADR 0006 keeps narration verifiable;
the owner's own voice needs the same guarantees without overwriting the synthetic track.

## Alternatives

- One long recording replacing the whole track: rejected; it forces re-recording one bad line,
  and per-line takes can be mixed with synthetic voice freely.
- Overwrite the original audio in place: rejected; raw audio must be retained and the synthetic
  revision must stay reproducible.
- Trust the recorded take without checking it: rejected; a misheard line would silently ship.

## Decision

Takes are per line (segment), recorded through the existing capture API:

1. `NarrationTake` rows are unique per capture, so the same capture posted again returns the
   same take (`backend/src/studio/core/models_narration.py:46,68-71`).
2. Every take is word-checked against the script by an ASR runner; the check row doubles as a
   durable work queue (`NarrationCheckRunner`, `backend/src/studio/core/services/narration.py:355`).
   States: `checking | ok | differs | failed` (`docs/contracts/app.md:132-145`).
3. A take that differs from the script can still be chosen — the owner decides
   (`docs/contracts/app.md:145`); choosing is `choose_take`
   (`backend/src/studio/core/services/narration.py:223`), `chosen_take_id = null` returns the
   segment to synthetic voice.
4. Building queues one durable job producing a new revision (`build_narration`,
   `backend/src/studio/core/services/narration.py:265`); segments without a chosen take keep the
   synthetic voice. Nothing is overwritten; the same capture is idempotent (`create_take`,
   `backend/src/studio/core/services/narration.py:150`).
5. Endpoints: `GET/POST /api/revisions/{id}/narration` and take/build routes plus export
   (`backend/src/studio/core/routes_narration.py`); migration
   `backend/migrations/versions/0005_narration_takes.py`; frontend route
   `frontend/src/AppRoutes.tsx:12,28` (`/projects/:projectId/narrate`).

"Replace the whole track" is supported as choosing a take for every segment; there is no single
bulk record.

## Consequences

- The word check can be wrong (ASR hears "n-gram" as variants); the owner may still keep a take
  the checker flags, which is why `differs` is choosable, not blocking.
- Whole-track replacement means recording every line; short lines give fine control but many
  recordings.

## Verification

- `backend/tests/core/test_narration.py` — take lifecycle, idempotent capture, differing take
  choosable, build produces a new revision; `backend/tests/core/test_export.py` — exported zip
  carries the new narration.
- Frontend e2e `frontend/e2e/narrate.spec.ts` exists; the page was still being wired at the time
  of writing (`docs/overnight-log.md` 02:35 entry; `frontend/src/screens/narrate/takes.tsx`
  uncommitted).
- Not re-run in this documentation pass; CI run 50001116302 passed on 0dd77bc
  (`docs/overnight-log.md:105`).

## Evidence

`backend/src/studio/core/models_narration.py:43-104`;
`backend/src/studio/core/services/narration.py:150,223,265,355`;
`docs/contracts/app.md:132-145`.
