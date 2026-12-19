# qwen4-35b-a3b token budgets: reasoning counts against the completion limit

Date: 2026-12-19. Model: `qwen4-35b-a3b` on the project's OpenAI-compatible endpoint
(**tested against a live provider**; one realistic call per call site, 18 calls total, at most
one in flight at a time; neutral sample content, no project data). Method: each call went through
the real code path (`run_screen_words_check`, `run_question_check`, `run_struct_agent`,
`claim_support._hunt_missing_part/_ask_support`, `explain._run_text/_run_struct`,
`vision_agents.run_pick_first`) with the site's current `effort` and `max_tokens`; server-side
usage (`completion_tokens_details.reasoning_tokens`, `finish_reason`) was recorded from the
response.

## Why this note exists

Since ADR 0021 every step runs on `qwen4-35b-a3b`, which reasons before answering. Seen live in
the Docker app: `[screen words] check failed for scene_screen_words_line4_try1: Model token limit
(1500) exceeded before any response was generated.` pydantic-ai raises
`OutputTokenLimitExceeded` when a response ends with `finish_reason='length'` and no usable output
was written — reasoning alone can exhaust the budget.

## What the request and the endpoint actually do

- pydantic-ai sends the budget as **`max_completion_tokens`** and the effort as
  **`reasoning_effort`** (verified by inspecting one request body; the endpoint is OpenAI-compatible).
- `reasoning_effort="none"` **does** turn reasoning off on this endpoint: 0 reasoning tokens in
  every measured `none` call (below). `reasoning_effort="low"` leaves reasoning on.
- The production failure above happened on an `effort="none"` call, so reasoning leaked past
  `"none"` at least once on the deployed app (the Docker endpoint or server state may differ from
  the dev fallback URL; not reproducible here — 6 of 6 later `none` calls reasoned 0). The fix
  therefore keeps `none` budgets but retries a reasoning-starved answer once with double the
  budget instead of ending the step.
- A deliberately tiny budget (200 tokens, `effort="low"`, proof-writing prompt) reproduced the
  production error exactly: `finish_reason="length"`, 200/200 tokens reasoning, no content →
  `OutputTokenLimitExceeded: Model token limit (200) exceeded before any response was generated.`

## Measurements (one live call per site)

`output` is the total completion (pydantic-ai includes reasoning in `output_tokens`);
`reasoning` is `completion_tokens_details.reasoning_tokens`.

| Call site (file:line) | effort | old budget | input | output | reasoning | new budget |
| --- | --- | --- | --- | --- | --- | --- |
| screen_words (`screen_words.py:214`) | none | 1500 | 544 | 81, 78 (2 calls) | 0, 0 | 1500, retried once at 3000 |
| screen_language (`screen_words.py:172`) | none | 800 | 298 | 6 | 0 | 800, retried once at 1600 |
| question_check (`agents.py:399`) | low | 2048 | 560 | 209 | 146 | 4096 (floor) |
| card_answer (`agents.py:545`) | low | 2048 | 515 | 927 | 528 | 4096 (floor) |
| pick_first (`vision_agents.py:229`) | low | 2048 | 385 | 179 | 126 | 4096 (floor) |
| claim_evidence (`claim_support.py:188`) | none | 1500 | 603 | 55 | 0 | 1500 (unchanged) |
| claim_support (`claim_support.py:241`) | none | 3000 | 630 | 142 | 0 | 3000 (unchanged) |
| explain_draft (`explain.py:587`) | none | 4096 | 566 | 264 | 0 | 4096 (unchanged) |
| explain_rewrite (`explain.py:625`) | none | 4096 | 373 | 388 | 0 | 4096 (unchanged) |
| explain_divide (`explain.py:686`) | low | 2048 | 507 | 1345 | 1096 | 4096 |
| explain_treatment (`explain.py:716`) | none | 2048 | 507 | 400 | 0 | 2048 (unchanged) |
| probe: trivial question | none | 2048 | 39 | 3 | 0 | — |
| probe: trivial question | low | 2048 | 38 | 24 | 21 | — |
| probe: tiny budget, proof prompt | low | 200 | 41 | 200 | 200 | reproduced the production error |

Measured reasoning at `effort="low"`: 21 (trivial), 126 (pick_first), 146 (question_check),
528 (card_answer), 1096 (explain_divide). One sample each, so the worst observed value (1096) is
the only estimate of a p100; `explain_divide` at 2048 was already within ~700 tokens of starving.

## Rule chosen (one rule, not per-site magic numbers)

`build_model_settings` (`backend/src/studio/director/config.py`):

- While reasoning is on (`effort != "none"`), the completion budget is lifted to
  `REASONING_TOKEN_FLOOR = 4096` — measured reasoning (1096) plus two typical answers, rounded to
  the next size the codebase already uses. Budgets above the floor are kept. The timeout already
  covers the effective budget.
- `effort="none"` keeps its budget: the endpoint verified reasoning off in every measured call,
  and simple check/extraction steps should not pay for thinking. The residual leak risk (seen once
  in production) is covered by `run_with_doubled_budget`: a reasoning-starved answer
  (`OutputTokenLimitExceeded`, or the endpoint's wording as a plain error) is retried once with
  double the budget; a second starvation ends the step so a runaway model cannot keep doubling.

Sites that build their own settings do not get the floor automatically:

- `screen_words.py` (this worker): both checks now wrap their call in `run_with_doubled_budget`
  (1500→3000, 800→1600).
- `explain.py:686` `explain_divide` (`effort="low"`, own `_settings`): budget raised 2048→4096,
  the same floor value.
- `claim_support.py`, `explain._run_text/_run_struct`, `scripting/calls.run_struct_agent`,
  `agents.run_agent_timed` call sites: adoption of `run_with_doubled_budget` is listed in the
  worker NOTES for the orchestrator; their files are outside this worker's edit scope.

## Limitations

- One call per site: "p100 reasoning" is one sample. A reasoning-heavy prompt on the same site
  could exceed 1096; the floor (4096) and the doubled-budget retry are the defence, not a
  measured guarantee.
- The production `none`-effort failure was not reproducible here (0 reasoning in 6 of 6 `none`
  calls); the deployed Docker endpoint may differ from the dev fallback URL.
- Usage fields assumed `completion_tokens_details` present; the endpoint reported it in every
  call above.

## Verification

- `backend/tests/director/test_model_timeouts.py`: floor applies with reasoning on, `none` keeps
  its budget, larger budgets kept, timeout covers the floor; `run_with_doubled_budget` retries
  once, then raises; other errors not retried.
- `backend/tests/production_creative/test_screen_words.py`: a starved 1500-token answer is
  retried at 3000 (mocked endpoint, budget-keyed responses); the 800-token language check retries
  at 1600.
- Live behaviour above: tested against the live provider on 2026-12-19.
