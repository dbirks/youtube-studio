# Engram vs n-gram: spoken forms a listener can tell apart

Status: executed live on 2026-12-19 against the self-hosted inference
endpoint; the chosen spellings are in the default glossary (version 3), the
script rule is in the writer prompt, and the deterministic check is
`homophone_pair_faults` (scripting rules). Offline tests pin all three.
Naturalness was still not judged by anyone — the measurements are ASR
legibility, not listening.

## The problem (seen live)

Round-2 video "Why a Lookup Beats a Calculation" narrated both terms in the
same sentences. The word check (qwen3-asr) heard "En-gram" as "n-gram"
twice: the two terms are near-homophones, and "n-gram" is a different term —
a listener (or the cleanup) cannot tell which one was said. The glossary had
"Engram" -> "En-gram" (chosen 2026-12-16, docs/research/2026-12-16-spike-d-
voice.md) and "n-gram" -> "n gram"; the 2026-12-16 lab never tested the two
terms against each other in the same audio.

## Setup

- Endpoint: `providers.collective.baseUrl` from `~/.pi/agent/models.json`
  (not committed); API key from `LLMC_API_KEY`. Models observed via
  `GET /models`: TTS `kokoro-82m`; ASR `qwen3-asr-1-7b`,
  `nemotron-3-5-asr-0-6b` (the pipeline's word-check and word-time models).
- Lab: `backend/tests/voice/engram_ngram_lab.py` (manual, live). Voice
  `af_heart` only (the narration voice). Each candidate: four fresh
  single-term sentences, each synthesized once and transcribed by BOTH
  recognisers — 8 runs per candidate, at most one call in flight, no cached
  audio. Audio: `backend/out/voice/engram-lab/` (gitignored); results:
  `backend/out/voice/engram-ngram-lab.json`.
- A run is "ok" when the candidate's canonical tokens
  (`studio.voice.textnorm.normalize`) all appear in the heard transcript —
  the 2026-12-16 lab's criterion. "Cross-confused" counts runs where the
  OTHER term's canonical token appears instead.
- Sentences (Engram): "The {t} stores patterns at every layer." / "The {t}
  recalls what the model has already read." / "We compared the {t} with a
  plain lookup." / "The {t} keeps its keys close to the tokens." (n-gram):
  "The {t} counts recent words." / "The {t} table maps phrases to rows." /
  "We measured the {t} against a lookup." / "A {t} model is small and fast."

## Results (8 runs per candidate; qwen = qwen3-asr-1-7b, nemo = nemotron-3-5-asr-0-6b)

| Term  | Spoken form   | ok /8 | cross-confused | What the recognisers wrote |
|-------|---------------|-------|----------------|----------------------------|
| Engram| `Engram`      | 4/8   | 0              | qwen "engram" 4/4; nemo "Ingram" 4/4 |
| Engram| `En-gram`     | 6/8   | 0              | qwen "engram" 4/4; nemo "Engram" 2/4, "Angram" 2/4 |
| Engram| `EN gram`     | **8/8** | **0**        | qwen "EN gram" 3/4, "E N gram" 1/4; nemo "En Gram" 4/4 — all keep en/gram apart, never "n gram" |
| Engram| `Enn-gram`    | 0/8   | 0              | qwen heard "engram" 4/4 (the audio was fine; the written candidate normalises to "enngram", so ok fails); nemo "Ingram" 4/4 |
| Engram| `engram memory` | 3/8 | 0            | qwen "engram memory" 3/4, "in-gram memory" 1/4; nemo "Ingram memory" 4/4 |
| n-gram| `n gram`      | **8/8** | **0**        | qwen "n-gram" 4/4; nemo "Ngram"/"N gram" 4/4 — all normalise to "ngram", never "engram" |
| n-gram| `N-gram`      | 4/8   | **3**          | qwen wrote "engram" 2/4 (the spoken form sounds like Engram); nemo "Angram" 1/4, "engram" 1/4 |
| n-gram| `en-gram`     | 3/8   | 0*             | *the ok criterion is ill-defined here: the candidate normalises to "engram" (the Engram canonical), while qwen heard "n-gram" 4/4 — the form is a homophone of Engram by construction and is rejected on that ground |

Phoneme probe: the Kokoro/misaki inline syntax `[Engram](/ˈɛnɡɹæm/)` is NOT
supported on this endpoint — both ASRs transcribed the literal reading
("In Graham slash stress open ... letter 261 turned R A E M slash ..."), so
it was dropped before the full runs.

## Decision

- Engram -> `EN gram`: the only form both recognisers hear in every run with
  zero n-gram confusions; the ASR never collapses it to "engram" or "n gram",
  which is exactly the separation the word check needs (expected canonical
  tokens ["en", "gram"]). "E N gram" (1/4 qwen runs) is a reviewed `heard_as`.
- n-gram -> `n gram` (kept): 8/8, zero engram confusions; every heard form
  normalises to "ngram". `N-gram` is rejected: 3/8 runs heard as Engram.
  `en-gram` is rejected: it IS Engram phonetically (same canonical token).
- The pair is the most distinct measured: "EN gram" vs "n gram" differ in
  the first sound the recognisers latch onto (en- vs n-), and neither form
  was ever heard as the other term in 8 runs.

## What changed

- `src/studio/voice/default_glossary.json` (version 3): Engram spoken
  "EN gram" with heard_as `["n-gram", "Ingram", "in graham", "n graham",
  "engram", "E N gram"]`; n-gram keeps "n gram" and gains heard_as
  `["engram"]` (the reverse confusion is a warning, never a silent pass).
- `scripting/prompts.py` SYS_PROMPT rules section: in a sentence that names
  both terms, Engram is always "DeepSeek's Engram" (or "the Engram module")
  and n-gram never stands bare ("n-gram lookup", "the n-gram table").
- `scripting/rules.py` `homophone_pair_faults()`: the deterministic check —
  it flags sentences naming both terms with a bare Engram or a bare n-gram
  (qualified n-gram: followed by lookup/table/model/baseline/approach/
  scheme/window/count/counting). It joins the truth check's faults in
  `writer._check_one_draft`, so the one rewrite repairs violations BEFORE
  narration, and the post-pick warning names the colliding sentence.
  Sentences naming only one term are left to the glossary.

## Verification

- Offline: `tests/voice/test_glossary.py` (glossary loads; Engram "EN gram"
  + reviewed heard_as; n-gram "n gram" + heard_as "engram"; inflected forms),
  `tests/production_creative/test_script_quality.py` (the check flags "Both
  Engram and n-gram ...", passes "DeepSeek's Engram uses an n-gram table"
  and the other qualified forms; the pair fault joins a clean check and the
  rewrite prompt carries the rule). `uv run ruff check`, `ruff format
  --check`, `pyright` clean on the touched files.
- Live (this note): the table above, fresh synthesis, both recognisers.
- NOT verified: other Kokoro voices (only af_heart, the narration voice);
  the full production render with the new glossary (the round-2 video would
  need a re-narration to confirm end to end).

## Open concerns

- RESOLVED the same day (follow-up; decision, reversible: the measured rule
  wins): the blanket bans are gone. `sound_rule_errors` and
  `_sound_fault_sentences` are retired (the refusal gate is form and claims
  only; `as_heard` keeps only the reviewed "ids" -> "id" confusion),
  `speakability_faults` no longer bans n-gram, and the claims module's
  narration n-gram ban is removed. `homophone_pair_faults` is the surviving
  rule for the two terms: a sentence naming both must say "DeepSeek's
  Engram" (or "the Engram module") and never a bare n-gram; a bare pair is
  repaired by the one rewrite or, if it survives, stored as a warning (never
  a refusal). Offline tests pin the new behaviour ("DeepSeek's Engram reads
  an n-gram table" passes; "Both Engram and n-gram" is flagged and repaired).
- "EN gram" was measured on af_heart only; a second voice could shift the
  ranking (the 2026-12-16 lab found voice-dependent differences).
- The word check uses qwen3-asr; qwen wrote "E N gram" once in 4 — reviewed
  in heard_as, so it warns instead of failing.
