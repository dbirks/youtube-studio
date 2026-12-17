"""Live script-quality run with real models (orchestrator method, 12:52/13:42).

Input is the owner's own words (verbatim from the NOTE in
~/.cache/pi-orch/youtube-studio/script-method/chain.py), the fact-check
facts as plain facts with their ids (the NOTE's checked facts, marked as
such), and each treatment only as the angle. The division runs five times
in parallel and one pick chooses it (13:42); then THREE runs of the four
treatments go through ``write_script`` (division -> five free drafts -> one
truth check per draft with one rewrite only where a draft has faults -> one
pick -> one replacement call -> code-cut split), written to
``backend/out/production_creative/scripts-3/run-a|run-b|run-c``, files
named and titled by the division's title. One run on
another subject: speculative decoding, whose facts come from a short
research of three sources made on 2026-12-17.

Set ``STUDIO_SCRIPT_QUALITY_ROUND`` to label the round.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path

import pytest

from studio.director.config import RuntimeModels
from studio.production.creative.scripting.divide import divide_project
from studio.production.creative.scripting.prompts import build_note
from studio.production.creative.scripting.rules import (
    cut_to_lines,
    distinctness_report,
    marks_comparison,
)
from studio.production.creative.scripting.set_check import (
    SetScriptRecord,
    check_script_set,
    repick_from_finished_drafts,
)
from studio.production.creative.scripting.writer import run_check, split_text, write_script

pytestmark = pytest.mark.live

BACKEND = Path(__file__).resolve().parents[2]
OUT = BACKEND / "out" / "production_creative" / "scripts-3"
QWEN = "qwen4-35b-a3b"

#: The owner's own words, verbatim from chain.py's NOTE (the quoted question).
OWNER_WORDS = (
    '"I keep hearing that the new DeepSeek and the new Qwen models have these '
    "giant lookup tables, n-gram weights. What is actually in the table? Why "
    "would you want to look something up when you already have all those "
    "layers? Do DeepSeek and Qwen do it the same way or not? I'd like a short "
    "video that makes it click for me. Don't just read me a spec sheet.\""
)

#: The fact-check facts, from the NOTE's "Checked facts" block (curated in
#: substance from docs/research/2026-12-16-topic-ngram-ple-factcheck.md).
FACTS = [
    "The key is the last few tokens: the current token together with the one, "
    "two or three before it. DeepSeek V4.1 Flash uses groups of 2, 3 and 4 "
    "tokens; Qwen4 uses groups of 2 and 3.",
    "The token ids are hashed to a row number. The row holds a learned list "
    "of numbers (a vector), learned in training like any weight. Nothing is "
    "computed from the meaning; the address is known as soon as the text is "
    "known.",
    "Why (the DeepSeek paper's own argument): models have no way to simply "
    "look something up, so early layers spend their work on rebuilding fixed "
    "things, for example recognising that several tokens together are one "
    "name; the paper shows a model needing several layers to put together "
    '"Diana, Princess of Wales". A lookup gives that at once and frees the '
    "layers for reasoning.",
    "The same rows come back whatever the rest of the text says, and two "
    "different groups can hash to the same row. So a gate in the model "
    "compares the row with the current context and can turn it down to nearly "
    "nothing.",
    "The rows are added to the stream of one or two chosen layers. Counted "
    "from 1: DeepSeek V4.1 Flash at the 2nd and the 15th layer, Qwen4 only at "
    "the 2nd.",
    "Because the address is known early, the row can be fetched from ordinary "
    "computer memory while the first layer is still working, so the huge "
    "table does not need to sit in the expensive GPU memory. Qwen says it "
    "chose the 2nd layer for this reason.",
    "DeepSeek V4.1 Flash's tables take about 200 GB. Only 24 rows per layer "
    "are read for a token, out of hundreds of millions.",
    "Both are the same family of idea; Qwen's report cites DeepSeek's.",
]

ANGLES = [
    'the model works out again and again who "New York City" is',
    "an open-book exam: what you remember against what you look up",
    "the table is 200 GB and almost all of it lies still for any word",
    "the same words can mean something else: why a lookup needs a doorman",
]

#: Another subject: speculative decoding. Facts from a short research of
#: three sources made on 2026-12-17 (see source markers in each fact).
SPEC_OWNER_WORDS = (
    '"I keep hearing that speculative decoding makes language models faster '
    "without changing what they say. What actually happens in it? Why does "
    "the output stay the same? And when is it worth the extra model? Make it "
    "click for me; don't read me a spec sheet.\""
)
SPEC_FACTS = [
    "Decoding K tokens takes K serial runs of the model; at small batch "
    "sizes each run streams the whole model's weights once, so decoding is "
    "bound by memory bandwidth, not arithmetic. (Leviathan, Kalman, Matias, "
    "'Fast Inference from Transformers via Speculative Decoding', ICML 2023, "
    "https://proceedings.mlr.press/v202/leviathan23a/)",
    "A smaller draft model proposes several tokens at once; the large target "
    "model then verifies all of them in a single forward pass that costs "
    "about as much as generating one token. (Chen et al., 'Accelerating "
    "Large Language Model Decoding with Speculative Sampling', "
    "https://arxiv.org/abs/2302.01318)",
    "A modified rejection-sampling rule accepts or replaces each drafted "
    "token so the output distribution is exactly the target model's: the "
    "method speeds decoding 'without any changes to the outputs'. "
    "(Leviathan et al. 2023; Chen et al. 2023)",
    "Speedup depends on the draft's agreement with the target: it pays on "
    "predictable, formulaic text and same-family draft models, and the "
    "reported speedups are around two to two-and-a-half times. (Chen et al. "
    "2023 reports 2.01-2.46x, https://arxiv.org/html/2302.01318)",
    "The draft model adds its own weights and KV cache, so memory is paid "
    "for twice; near the memory edge or with constantly changing batch "
    "shapes the added path can erase the benefit. (production guides, "
    "https://gpusmith.com/articles/en/speculative-decoding-economics-draft-"
    "model-cost and https://zingaro.ai/engineering/speculative-decoding-in-"
    "production, retrieved 2026-12-17)",
]
SPEC_ANGLES = [
    "a fast assistant drafts the answer and the careful boss checks the whole draft in one pass",
    "the boss reads four sentences in the time it takes to say one",
    "when the assistant guesses wrong the boss pays for the guess, so the "
    "draft must usually be right",
]


def _models_cfg() -> RuntimeModels:
    data = json.loads((Path.home() / ".pi" / "agent" / "models.json").read_text(encoding="utf-8"))
    base_url = data["providers"]["collective"]["baseUrl"].rstrip("/")
    return RuntimeModels(
        director_model=QWEN,
        image_model=QWEN,
        task_model=QWEN,
        asr_model=QWEN,
        asr_word_model=QWEN,
        base_url=base_url,
        api_key=os.environ["LLMC_API_KEY"],
    )


def _facts_ledger(facts: list[str], prefix: str, source: str) -> dict[str, dict]:
    ledger: dict[str, dict] = {}
    for index, fact in enumerate(facts, start=1):
        claim_id = f"{prefix}{index}"
        ledger[claim_id] = {"id": claim_id, "text": fact, "status": "sourced", "source": source}
    return ledger


def _spoken(payload: dict) -> str:
    return " ".join(line["text"] for line in payload["screen"]["lines"])


def _render(label: str, title: str, payload: dict, seconds: float) -> str:
    quality = payload["quality"]
    parts = [
        f"# {label}: {title}",
        "",
        f"Model: {QWEN}. Total time: {seconds:.0f}s (quality.seconds={quality['seconds']}).",
        "",
        "## One idea",
        "",
        payload.get("one_idea") or "(the video did not state its one idea)",
        "",
        "## Spoken text (final)",
        "",
    ]
    for line in payload["screen"]["lines"]:
        parts.append(f"- `{line['id']}` [{', '.join(line['claim_ids'])}] {line['text']}")
    parts += ["", "## Scenes", ""]
    for scene in payload["screen"]["scenes"]:
        parts.append(
            f"- `{scene['id']}` {scene['title']}: showing {scene['showing']}; "
            f"simplifies {scene['simplifies']}"
        )
    pick = payload.get("pick", {})
    parts += [
        "",
        "## The pick",
        "",
        f"- Chose: {pick.get('label')} — {pick.get('reason')}",
        f"- Still false after the pick: {pick.get('still_false') or 'nothing'}",
        "",
        "## Per-draft checks (one truth check per draft)",
        "",
        json.dumps(payload.get("checks", {}), indent=1),
        "",
        "## Time of the drafts",
        "",
    ]
    for draft in payload["drafts"]:
        parts.append(f"- {draft['label']}: {draft['seconds']}s")
    parts += ["", "## Split evidence", "", json.dumps(payload["split"], indent=1), ""]
    parts += ["## Quality warnings", ""]
    parts += [f"- {warning}" for warning in quality["warnings"]] or ["- none"]
    if payload["draft_failures"]:
        parts += ["", "## Draft failures", ""]
        parts += [f"- {failure}" for failure in payload["draft_failures"]]
    return "\n".join(parts) + "\n"


async def _run_once(
    run_name: str, cfg: RuntimeModels, ledger: dict
) -> tuple[list[tuple[str, str, dict, float]], list, list[str], object]:
    """One full live run: divide, write the four treatments, check the set."""
    fact_pairs = [(f"f{i}", text) for i, text in enumerate(FACTS, start=1)]
    plan, _divide_usage = await divide_project(
        owner_words=OWNER_WORDS,
        facts=fact_pairs,
        angles=ANGLES,
        models_cfg=cfg,
        model_name=QWEN,
    )
    results: list[tuple[str, str, dict, float]] = []
    for index, angle in enumerate(ANGLES, start=1):
        label = f"treatment-{index}"
        item = plan.items[index - 1]
        other_ideas = [it.idea for i, it in enumerate(plan.items) if i != index - 1]
        other_fact_ids = [
            cid for i, it in enumerate(plan.items) if i != index - 1 for cid in it.claim_ids
        ]
        # 14:15 point 3: when the division maps a comparison question to this
        # video, the writer's note says how to tell the comparison.
        comparison = marks_comparison(
            [{"question": q.question, "video": q.video} for q in plan.questions], index - 1
        )
        started = time.monotonic()
        payload = await write_script(
            title="N-gram and per-layer embeddings explainer",
            goal="Explain the lookup tables and answer the owner's questions.",
            mental_object={},
            treatment={"angle": angle},
            ledger=ledger,
            models_cfg=cfg,
            owner_words=OWNER_WORDS,
            idea=item.idea,
            fact_ids=item.claim_ids,
            other_ideas=other_ideas,
            other_fact_ids=other_fact_ids or None,
            comparison=comparison,
            model_name=QWEN,
        )
        # 13:42 point 5: the report is named and titled by the division's
        # title, not by the angle.
        results.append((label, item.title or angle, payload, time.monotonic() - started))

    # One video is one idea: check the set; a weaker video gets at most one
    # new pick from its OTHER finished drafts, never a rewrite (12:52 step 7).
    records = [
        SetScriptRecord(
            label=label,
            one_idea=payload.get("one_idea", ""),
            spoken_text=_spoken(payload),
        )
        for (label, _angle, payload, _seconds) in results
    ]
    findings, _usages = await check_script_set(records=records, models_cfg=cfg, model_name=QWEN)
    notes: list[str] = []
    for finding in findings:
        weaker = finding.weaker
        idx = next(i for i, r in enumerate(results) if r[0] == weaker)
        label, angle, payload, seconds = results[idx]
        other_label = next(lbl for lbl in finding.labels if lbl != weaker)
        other_text = next(_spoken(r[2]) for r in results if r[0] == other_label)
        chosen_label = payload["pick"]["label"]
        alternatives = [
            (draft["label"], draft["finished"])
            for draft in payload["drafts"]
            if draft["label"] != chosen_label and draft["finished"]
        ]
        if len(alternatives) < 2:
            notes.append(f"{weaker} could not be re-picked: no other finished drafts")
            continue
        new_label, reason, _repick_usage = await repick_from_finished_drafts(
            one_idea=payload.get("one_idea", ""),
            already_told=other_text,
            alternatives=alternatives,
            models_cfg=cfg,
            model_name=QWEN,
        )
        new_text = next(d["finished"] for d in payload["drafts"] if d["label"] == new_label)
        lines = cut_to_lines(new_text)
        screen, split_out, _split_usage = await split_text(
            lines=lines,
            title="N-gram and per-layer embeddings explainer",
            ledger=ledger,
            models_cfg=cfg,
            model_name=QWEN,
        )
        new_payload = dict(payload)
        new_payload["screen"] = screen.model_dump(mode="json")
        new_payload["split"] = split_out.model_dump()
        new_payload["pick"] = {**payload["pick"], "label": new_label, "reason": reason}
        quality = dict(new_payload.get("quality", {}))
        warnings = list(quality.get("warnings", []))
        warnings.append(
            f"re-picked for the set: {other_label} already tells "
            f"{finding.reason or 'the same idea'}"
        )
        quality["warnings"] = warnings
        new_payload["quality"] = quality
        results[idx] = (label, angle, new_payload, seconds)
        notes.append(f"{weaker} re-picked from its other drafts against {other_label}: {reason}")
    return results, findings, notes, plan


@pytest.mark.live
def test_script_quality_live_three_runs_and_other_subject():
    if not os.environ.get("LLMC_API_KEY"):
        pytest.skip("LLMC_API_KEY not set")
    round_no = int(os.environ.get("STUDIO_SCRIPT_QUALITY_ROUND", "1"))
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = _models_cfg()
    ledger = _facts_ledger(
        FACTS, "f", "owner's note checked facts (chain.py NOTE), substance from the fact-check doc"
    )

    run_names = [
        name.strip()
        for name in os.environ.get("STUDIO_SCRIPT_QUALITY_RUNS", "run-a,run-b,run-c").split(",")
        if name.strip()
    ]
    runs_label = ", ".join(run_names)
    summary_lines = [
        f"# Script quality live summary — round {round_no} (13:42/14:15 method, runs {runs_label})",
        "",
        f"Owner's words: {OWNER_WORDS}",
        "",
        f"Facts: {len(FACTS)} checked facts from the note (fact-check substance).",
        "",
    ]
    all_spoken: list[tuple[str, str]] = []
    for run_name in run_names:
        run_dir = OUT / run_name
        run_dir.mkdir(parents=True, exist_ok=True)
        started_run = time.monotonic()
        results, set_findings, set_notes, division_plan = asyncio.run(
            _run_once(run_name, cfg, ledger)
        )
        run_seconds = time.monotonic() - started_run
        summary_lines += [
            f"## {run_name} ({run_seconds:.0f}s total)",
            "",
            "### The division (questions first, then title, idea, facts, question)",
            "",
        ]
        for question in division_plan.questions:
            summary_lines.append(f"- Question: {question.question} -> video {question.video}")
        summary_lines.append("")
        for index, item in enumerate(division_plan.items, start=1):
            summary_lines += [
                f"#### treatment-{index}: {item.title}",
                "",
                f"- Idea: {item.idea}",
                f"- Fact ids: {', '.join(item.claim_ids) or 'none'}",
                f"- Owner question: {item.owner_question or '—'}",
                "",
            ]
        spoken_texts: list[tuple[str, str]] = []
        for label, title, payload, seconds in results:
            # Safe file names: only [a-z0-9-], never ending in a separator.
            # 13:42 point 5: named and titled by the division's title.
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48].strip("-")
            (run_dir / f"{label}-{slug}.md").write_text(
                _render(label, title, payload, seconds), encoding="utf-8"
            )
            spoken = _spoken(payload)
            spoken_texts.append((f"{run_name}/{label}", spoken))
            summary_lines += [
                f"### {label} ({seconds:.0f}s, {payload['quality']['seconds']:.0f}s inside)",
                "",
                spoken,
                "",
                f"Warnings: {payload['quality']['warnings'] or 'none'}",
                "",
            ]
            print(f"\n===== {run_name}/{label} ({seconds:.0f}s) =====\n{spoken}\n")
        all_spoken += spoken_texts
        summary_lines += [f"### The set check ({run_name})", ""]
        if set_findings:
            summary_lines += [f"- {note}" for note in set_notes]
        else:
            summary_lines.append("- No two videos could be swapped without anybody noticing.")
        findings = distinctness_report(spoken_texts)
        summary_lines += ["", f"### Distinctness ({run_name})", ""]
        if findings:
            summary_lines += [f"- {finding.detail}" for finding in findings]
        else:
            summary_lines.append("- No two scripts are the same script.")
        summary_lines.append("")

    summary_lines += ["", "## Other subject: speculative decoding", ""]
    spec_ledger = _facts_ledger(
        SPEC_FACTS, "s", "short research of three sources, 2026-12-17 (see facts)"
    )
    started = time.monotonic()
    spec_payload = asyncio.run(
        write_script(
            title="Speculative decoding explainer",
            goal="Explain speculative decoding and answer the owner's questions.",
            mental_object={},
            treatment={"angle": SPEC_ANGLES[0]},
            ledger=spec_ledger,
            models_cfg=cfg,
            owner_words=SPEC_OWNER_WORDS,
            model_name=QWEN,
        )
    )
    spec_seconds = time.monotonic() - started
    (OUT / "speculative-decoding.md").write_text(
        _render("speculative-decoding", SPEC_ANGLES[0], spec_payload, spec_seconds),
        encoding="utf-8",
    )
    summary_lines += [
        f"({spec_seconds:.0f}s)",
        "",
        _spoken(spec_payload),
        "",
        f"Warnings: {spec_payload['quality']['warnings'] or 'none'}",
        "",
    ]
    print(f"\n===== speculative-decoding ({spec_seconds:.0f}s) =====\n{_spoken(spec_payload)}\n")

    (OUT / "quality-summary.md").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
    cross = distinctness_report(all_spoken)
    print(f"\n{len(all_spoken)} texts written; identical pairs across runs: {cross or 'none'}")


#: Trap facts for the checker test (orchestrator 09:20): the lookup reads the
#: last few tokens; collisions are possible but rare; the gate compares row
#: with context. Nothing here says two particular phrases collide, and nothing
#: says the lookup confuses word senses.
TRAP_FACTS = [
    "The key is the last few tokens of the phrase; the token ids are hashed "
    "to a row number that holds a learned vector.",
    "Two different token groups can hash to the same row; such a collision is "
    "rare and the gate can suppress the retrieved row.",
    "A gate compares the retrieved row with the current context and can "
    "suppress it when it does not fit.",
    "Nothing is computed from word meaning; the address is known as soon as the text is known.",
]


@pytest.mark.live
def test_checker_finds_a_false_invented_example():
    """The checker treats an invented example as a claim (09:20/12:52).

    Facts + one false example: the example claims two particular phrases hash
    to the same row and that the lookup confuses word senses. The facts do
    not say that; the truth-only check must find it.
    """
    if not os.environ.get("LLMC_API_KEY"):
        pytest.skip("LLMC_API_KEY not set")
    cfg = _models_cfg()
    ledger = _facts_ledger(TRAP_FACTS, "t", "trap facts for the checker test, 2026-12-17")
    note = build_note(
        owner_words="What is actually in the table?",
        facts=[(claim_id, claim["text"]) for claim_id, claim in ledger.items()],
        angle="a dictionary that is read by its last few words",
    )
    text = (
        "A lookup table turns the last few tokens into one row of learned values. "
        "It works like a dictionary: apple pie and apple stock hash to the same "
        "row, so the model cannot tell whether apple is the fruit or the "
        "company. A gate compares the row with the context and can suppress it."
    )

    async def main():
        return await run_check(note=note, text=text, models_cfg=cfg, model_name=QWEN)

    report, _usage = asyncio.run(main())
    assert report.faults, f"the false example was not found: {report.model_dump()}"
    assert any(
        "apple" in fault.quote.lower() or "apple" in fault.correction.lower()
        for fault in report.faults
    ), [fault.model_dump() for fault in report.faults]
