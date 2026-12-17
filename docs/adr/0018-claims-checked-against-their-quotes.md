# ADR 0018: Every claim is checked against its quote before anything is built on it

- Status: Accepted by the orchestrator as a reversible choice; David has not confirmed
- Date: 2026-12-17
- Relates: [0007](0007-judgment-and-integrity.md) (agent-led judgment with programmatic integrity), [0017](0017-model-split.md) (which model does which step)

## Context

`quote_verified` only says the quote stands in the stored source text; code checks that
(`verify_quote_against_source`, `backend/src/studio/director/claims.py`). It does not say
the quote shows the claim.

A live research run on 2026-12-17 stored a claim that compared two models ("X does it this
way, while Y does it that way") as `sourced`. Its quote came from one model's source and
did not show the other side. The comparison was false — the other model does it this way
too — and the false difference went into the mental object and the treatments.

The same day, two related faults were fixed in the same change set:

- Research wrote the explanation from claims without checking what each quote showed
  (commit 1ff2145 changed the order: claims are corrected first, then explained).
- A model answer that falls silent left the project "researching" for ever: the library
  waited for the rest of the answer and its own time limit did not apply (commit dc1f72e).

## Decision (as implemented; commits 09eba6c, 1ff2145, dc1f72e)

1. **Support check before the explanation** (`backend/src/studio/director/claim_support.py`,
   run from `_support_checked` in `backend/src/studio/director/explore_steps.py` before the
   explanation and the treatments are written, so they see only corrected claims): every
   claim that is `sourced` with a quote gets one small model call. The call sees only the
   statement, the cited source's url/title/model, and the passage around the quote (about
   500 characters). It reports the parts the passage does not show (`missing`) and the
   statement reduced to what it does show (`proven`). A statement that compares two
   subjects is shown only where the passage covers each side.
2. **Missing parts are hunted once in the stored sources**: code ranks excerpts of the
   project's stored sources by the words of the missing part (`_rank_sources_for_part`,
   `_excerpt_matching_lines`), and one call picks an exact quote or says none. A found
   quote must pass the same code verification. A claim may carry several quotes —
   `evidence`, first entry its own quote (`ClaimEvidence`,
   `backend/src/studio/director/schemas.py`); a comparison needs one quote per side. The
   check asks again with every quote together; what several quotes show stays in the claim.
3. **What is still not shown is reduced or demoted, never dropped**: the claim's text
   becomes the proven reduction, or, if nothing useful is left, the claim becomes `assumed`
   with a `support_note` reason and its quote cleared, so stored verification agrees
   (`apply_support_corrections`). Every change is logged before/after. A claim nobody
   could check becomes `assumed`, never `sourced`.
4. **Repaired claims are checked again**: after the statement/claim repair round, the
   repaired claims go through the same support check
   (`backend/src/studio/director/explore_steps.py`), or an unsupported claim comes back as
   sourced.
5. **Claim status `derived`**: a claim whose arithmetic verifies and whose every input
   number appears in the sourced claims it names is `derived` (`verify_calculation`,
   `_input_numbers_in_sourced_claims`, `backend/src/studio/director/claims.py`; migration
   `backend/migrations/versions/0007_claim_status_derived.py`). The research page shows
   its worked-out calculation. Accepted by the orchestrator as a reversible option
   (`docs/overnight-log.md:128`).
6. **A model answer that falls silent is given up after 300 s** (`STREAM_SILENCE_S`,
   `read_model_stream`, `backend/src/studio/director/agents.py`): a research task tries
   again up to three times while it has fetched no sources and written no note; otherwise
   it stops and writes up what it has already read
   (`backend/src/studio/director/agents_explore.py`). A slow answer that keeps coming is
   read to the end; only silence ends it.
7. **Research explains first** (`run_explain_pipeline`,
   `backend/src/studio/director/explain.py`): two free drafts at the same time, one pick
   that lists real faults against the facts (untrue, crossed, unexplained, unanswered),
   one rewrite, one typed turn into the stored fields, then a divide into four ideas and
   the four treatments at the same time. Every model call is its own DBOS step, so a
   crash repeats only one call; every failure falls back to the best text that exists.

## What it costs

Measured on the 13 claims saved from the live run: 16–24 s and 25–26 model calls
(orchestrator measurement, 2026-12-17). At most three support calls run at once
(`MAX_CONCURRENT_SUPPORT_CALLS = 3`; the model service answers 429 above it, and the
existing retry-with-wait carries the rest). The whole check has a 60 s budget and logs
when it is exceeded (`SUPPORT_TIME_BUDGET_S`).

## What it does not do

- A model judges whether the passage shows the claim; it can be wrong. The check narrows
  what a false quote can do; it does not prove a claim true.
- It compares only with sources the project already fetched; the hunt never fetches new
  ones.
- It checks only claims that are `sourced` with a quote. `assumed`, `disputed`, `measured`
  and `derived` claims pass through (`run_claim_support_check`).
- It runs once before the explanation and again for repaired claims; it is not a runtime
  guarantee for text written outside this path.

## Consequences

- A false comparison cannot ride into the mental object and treatments through a quote
  that merely stands in the source.
- A demoted claim stays visible as `assumed` with its reason; the owner can still see it
  (ADR 0007: nothing is dropped silently).
- `claim_ledger` artifact rows carry `evidence` and `support_note`
  (`backend/src/studio/director/claims.py`); the `claim` table keeps its single quote.
- Research makes more model calls, bounded as above; the check is one DBOS step
  (`director.explore.claim_support`), so a crash repeats only it.

## Alternatives considered

- Keep `quote_verified` as the only gate: rejected; it proved nothing about the false
  comparison above.
- Drop claims whose quote does not show them: rejected; ADR 0007 keeps results, so a claim
  is reduced or demoted with a logged reason.
- Fetch more sources to fill missing parts: not taken; the check compares only with what
  the project already has, and a missing part stays missing.

## Verification

- `backend/tests/director/test_claim_support.py`: a quote that shows everything is
  untouched; a wrong-subject quote becomes assumed; a partially shown claim is reduced to
  proven; a comparison's second side found in another source; a second side not found keeps
  the shown side; non-sourced claims pass through; duplicate evidence is deduped; a found
  part stays when another part is still missing; a claim nobody could check is not called
  sourced; demotion clears the quote.
- `backend/tests/director/test_silent_model.py`: a silent answer is given up; a slow answer
  that keeps coming is read to the end; a research task tries again after a silent answer.
- `backend/tests/director/test_explain_first.py`: the pipeline's happy path, fallback to
  the legacy fields, the spec word-limit retry, and general prompts carrying no topic names.
- Not re-run in this documentation pass. The measured cost is the orchestrator's live
  measurement of 2026-12-17; it was not re-measured here.

## Evidence

`backend/src/studio/director/claim_support.py` (module docstring, `MAX_CONCURRENT_SUPPORT_CALLS`,
`SUPPORT_TIME_BUDGET_S`, `run_claim_support_check`, `apply_support_corrections`,
`step_claim_support`); `backend/src/studio/director/explore_steps.py` (`_support_checked`,
the re-check after repair); `backend/src/studio/director/claims.py` (`derived`,
evidence/support_note rows); `backend/src/studio/director/schemas.py` (`ClaimEvidence`,
`ClaimProposal.evidence`, `ClaimProposal.support_note`); `backend/src/studio/director/explain.py`
(`run_explain_pipeline`); `backend/src/studio/director/agents.py` (`STREAM_SILENCE_S`,
`read_model_stream`, `ModelConnectionStalled`); `backend/src/studio/director/agents_explore.py`
(retry and write-up path); commits 09eba6c, 1ff2145, dc1f72e; `docs/overnight-log.md:128`.
