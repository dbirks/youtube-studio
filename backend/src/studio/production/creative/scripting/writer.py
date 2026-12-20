"""The script-quality writer (orchestrator method, 07:40; simplified 12:52).

The method, in order: the division's idea, its facts and all other facts as
"also true, only if you need it" -> five free drafts at the same time ->
each draft's own truth check against ALL facts, and ONE rewrite only where
a draft has faults -> one pick among the finished texts -> one replacement
call for the sentences the pick still calls false -> the split, which groups
the finished lines into scenes and attaches claims without changing a word.
Nothing touches the text after the replacement call: every extra round made
a good text worse (orchestrator 12:52). A line without a claim is normal and
is never removed. The only refusals are structural: no usable model answer
at all, or a finished text with no words.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from pydantic_ai import ModelRetry

from studio.director.config import RuntimeModels
from studio.production.creative.claims import (
    _MODEL_INJECT_RE,
    _MODEL_VERSION_RE,
    ledger_prompt,
)
from studio.production.creative.config import script_model_name
from studio.production.creative.prompts import owner_guidance_block
from studio.production.creative.schemas import (
    ScreenScript,
    ScriptCritique,
    ScriptLine,
    ScriptSceneSpec,
    Usage,
)

from .calls import run_struct_agent, run_text_agent
from .pick import PickFailed, pick_finished
from .prompts import (
    CHECK_PROMPT,
    EXAMPLE_AS_CLAIM_INSTRUCTION,
    REPLACEMENT_SYSTEM,
    SPLIT_SYSTEM,
    SYS_PROMPT,
    build_divided_note,
    build_line_fix_prompt,
    build_note,
    build_replacement_prompt,
    build_rewrite_prompt,
    build_split_prompt,
    build_word_remark_prompt,
)
from .rules import (
    content_words,
    cut_to_lines,
    form_error_buckets,
    homophone_pair_faults,
    repeated_clause_faults,
    speakability_faults,
    ungrounded_numbers,
    validate_quality,
)
from .schemas import (
    CheckFault,
    CheckReport,
    DraftRecord,
    FinishedDraft,
    FixedLine,
    QualityReport,
    SceneGroup,
    SentenceReplacements,
    SplitAnswer,
    SplitOutcome,
)


class DraftFailed(RuntimeError):
    """The finished text could not become a recordable script.

    Orchestrator 09:10: raised only for the two structural refusals — no
    usable model answer at all, or no line has any claim behind it. No
    wording, pronunciation, length or style finding may raise it.
    """


_MODEL_SHORT_NAMES = ("DeepSeek", "Qwen", "Gemma", "GPT", "Llama", "Mistral", "Claude")
#: The voice pronounces "injects" ambiguously wherever it stands, not only
#: right after a model name (round 10 left "and injects at two layers" in the
#: text). The rule names the replacement, so code does it.
_INJECT_PRESENT_RE = re.compile(r"\binjects?\b|\binserts?\b", re.I)
_INJECT_PAST_RE = re.compile(r"\binjected\b|\binserted\b", re.I)


def _spoken_verb(match: re.Match[str], past: str) -> str:
    return past.capitalize() if match.group(0)[0].isupper() else past


def _short_model_name(match: re.Match[str]) -> str:
    matched = match.group(0)
    for name in _MODEL_SHORT_NAMES:
        if matched.lower().startswith(name.lower()):
            return name
    return matched


def apply_code_replacements(text: str) -> tuple[str, int]:
    """Replace the words the spoken-form rules already name a fix for."""
    count = 0
    text, n = _MODEL_INJECT_RE.subn(lambda m: f"{m.group(0).split()[0]} places", text)
    count += n
    text, n = _MODEL_VERSION_RE.subn(_short_model_name, text)
    count += n
    text, n = _INJECT_PRESENT_RE.subn(lambda m: _spoken_verb(m, "places"), text)
    count += n
    text, n = _INJECT_PAST_RE.subn(lambda m: _spoken_verb(m, "placed"), text)
    count += n
    return text, count


def _facts_from_ledger(ledger: dict[str, dict]) -> list[tuple[str, str]]:
    return [(claim_id, str(claim.get("text", ""))) for claim_id, claim in ledger.items()]


def _angle(treatment: dict[str, Any]) -> str:
    for key in ("angle", "title", "summary"):
        value = treatment.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


_COMMITMENT_RE = re.compile(r"^After this video\b", re.IGNORECASE)


def split_commitment(text: str) -> tuple[str, str]:
    """Separate a one-idea commitment line from the spoken script.

    A guard for the older prompts that asked the writer to answer first, on
    its own line, "After this video the viewer understands why ..." (the
    current note no longer asks for it). The spoken script is everything
    after that line; when the answer is ONLY that line, the spoken part is
    empty and the caller treats it as a failed answer, never as script.
    """
    lines = text.splitlines()
    first = next((line for line in lines if line.strip()), None)
    if first is not None and _COMMITMENT_RE.match(first.strip()):
        index = lines.index(first)
        rest = "\n".join(lines[index + 1 :]).strip()
        return first.strip(), rest
    return "", text.strip()


def _spoken_answer(text: str) -> str:
    """The spoken part of a model answer, without any commitment line.

    Every model answer that becomes spoken text passes through this, so the
    commitment line can never be spoken (orchestrator 11:52). An answer that
    is only the commitment line raises, and the caller keeps its previous
    text.
    """
    _, spoken = split_commitment(text)
    if not spoken:
        raise RuntimeError("the model answer spoke only the commitment line")
    return spoken


async def _draft_once(
    *,
    label: str,
    note: str,
    models_cfg: RuntimeModels,
    model_name: str,
) -> DraftRecord:
    """One free draft: spoken words only, effort none, temperature 0.9."""
    started = time.monotonic()
    try:
        text, _usage = await run_text_agent(
            system_prompt=SYS_PROMPT,
            user_prompt=note,
            models_cfg=models_cfg,
            model_name=model_name,
            step=f"draft_{label}",
            effort="none",
            temperature=0.9,
        )
    except Exception as exc:  # a failed draft costs only itself
        return DraftRecord(
            label=label, model=model_name, text="", seconds=0.0, failed=str(exc)[:300]
        )
    one_idea, spoken = split_commitment(text)
    if not spoken:  # an answer that is only the commitment line is a failed draft
        return DraftRecord(
            label=label,
            model=model_name,
            text="",
            one_idea=one_idea,
            seconds=round(time.monotonic() - started, 1),
            failed="the draft spoke only the commitment line",
        )
    return DraftRecord(
        label=label,
        model=model_name,
        text=spoken,
        one_idea=one_idea,
        seconds=round(time.monotonic() - started, 1),
    )


def _faults_text(faults: list[CheckFault]) -> str:
    return "\n".join(f'{f.kind}. "{f.quote}" -> {f.correction}' for f in faults)


def _clamp_scene_groups(groups: list[SceneGroup]) -> list[SceneGroup]:
    """ScreenScript allows at most 6 scenes: merge the overflow into scene 6.

    A 250-word draft cuts into more lines than the old method's 8 to 10, and
    the schema limit must never be the reason there is no script (09:10).
    """
    if len(groups) <= 6:
        return groups
    tail_numbers: list[int] = []
    for group in groups[5:]:
        tail_numbers.extend(group.line_numbers)
    return groups[:5] + [groups[5].model_copy(update={"line_numbers": tail_numbers})]


def _closest_claim(line_text: str, ledger: dict[str, dict]) -> str:
    """The claim whose content words overlap this line the most."""
    words = content_words(line_text)
    best_id = next(iter(ledger), "")
    best_overlap = -1
    for claim_id in ledger:
        overlap = len(words & content_words(str(ledger[claim_id].get("text", ""))))
        if overlap > best_overlap:
            best_id, best_overlap = claim_id, overlap
    return best_id


def build_screen(
    *,
    lines: list[str],
    answer: SplitAnswer,
    title: str,
    ledger: dict[str, dict],
    warnings: list[str] | None = None,
) -> ScreenScript:
    """Assemble the ScreenScript from the code-cut lines and the model grouping.

    A line without a claim is normal (a transition, a question, an opening):
    the closest fact is attached so the schema holds, and a line that states
    a fact with no claim behind it is a warning for the owner — never a
    removal (orchestrator 12:52 step 5).
    """
    claims_by_line = {entry.line_number: entry for entry in answer.line_claims}
    scenes: list[ScriptSceneSpec] = []
    placements: list[tuple[str, int]] = []
    for index, group in enumerate(_clamp_scene_groups(answer.scenes), start=1):
        scene_id = f"s{index}"
        scenes.append(
            ScriptSceneSpec(
                id=scene_id,
                title=f"Scene {index}",
                showing=group.shown,
                simplifies=group.simplifies,
            )
        )
        placements.extend((scene_id, number) for number in group.line_numbers)
    script_lines: list[ScriptLine] = []
    for scene_id, number in placements:
        entry = claims_by_line.get(number)
        claim_ids = list(entry.claim_ids) if entry else []
        if not claim_ids:
            claim_ids = [_closest_claim(lines[number - 1], ledger)]
            if entry is not None and entry.states_fact and warnings is not None:
                warnings.append(
                    f"line {number} states a fact but no claim supports it; "
                    f"the closest fact [{claim_ids[0]}] is attached for the owner to check"
                )
        script_lines.append(
            ScriptLine(
                id=f"l{number}",
                scene_id=scene_id,
                text=lines[number - 1],
                claim_ids=claim_ids,
            )
        )
    return ScreenScript(language="en", title=title, scenes=scenes, lines=script_lines)


def fallback_screen(*, lines: list[str], title: str, ledger: dict[str, dict]) -> ScreenScript:
    """If the grouping is invalid twice, code makes groups of 2 to 3 lines.

    The code fallback groups lines but has no per-scene picture facts, so it
    leaves ``showing``/``simplifies`` empty instead of writing the same two
    sentences into every scene: the review panel hides a row with no facts
    rather than show filler that describes no scene (review-truth item 2).
    """
    groups: list[list[int]] = []
    index = 0
    size = 3
    while index < len(lines):
        groups.append(list(range(index + 1, min(index + size, len(lines)) + 1)))
        index += size
        size = 2 if size == 3 else 3
    if len(groups) > 6:
        tail = [number for group in groups[5:] for number in group]
        groups = groups[:5] + [tail]
    claim_keys = list(ledger)

    def best_claim(line_text: str) -> list[str]:
        words = content_words(line_text)
        best_id, best_overlap = claim_keys[0], 0
        for claim_id in claim_keys:
            overlap = len(words & content_words(str(ledger[claim_id].get("text", ""))))
            if overlap > best_overlap:
                best_id, best_overlap = claim_id, overlap
        return [best_id]

    scenes: list[ScriptSceneSpec] = []
    placements: list[tuple[str, int]] = []
    for index, group in enumerate(groups, start=1):
        scene_id = f"s{index}"
        scenes.append(
            ScriptSceneSpec(
                id=scene_id,
                title=f"Scene {index}",
                showing="",
                simplifies="",
            )
        )
        placements.extend((scene_id, number) for number in group)
    script_lines = [
        ScriptLine(
            id=f"l{number}",
            scene_id=scene_id,
            text=lines[number - 1],
            claim_ids=best_claim(lines[number - 1]),
        )
        for scene_id, number in placements
    ]
    return ScreenScript(language="en", title=title, scenes=scenes, lines=script_lines)


async def split_text(
    *,
    lines: list[str],
    title: str,
    ledger: dict[str, dict],
    models_cfg: RuntimeModels,
    model_name: str,
) -> tuple[ScreenScript, SplitOutcome, Usage]:
    """Code cut the text into numbered lines; the model only groups them.

    Words can never change, so there is no word check and no split retry that
    can end the script: if the grouping is invalid twice (or the call fails),
    code makes groups of 2 to 3 lines instead. A line without a claim is
    normal and is never removed (orchestrator 12:52 step 5).
    """
    facts_text = ledger_prompt(ledger)
    outcome = SplitOutcome(lines=len(lines))
    if not lines:
        raise DraftFailed("no line has any claim behind it: the finished text has no words")

    def validate(out: SplitAnswer) -> None:
        seen: list[int] = []
        for scene in out.scenes:
            seen.extend(scene.line_numbers)
        if seen != list(range(1, len(lines) + 1)):
            raise ModelRetry(
                f"Every line number from 1 to {len(lines)} must appear in exactly "
                "one scene, in text order: the scenes list the numbers 1, 2, 3, ... "
                "in the order the text runs, never out of order."
            )
        claimed = {entry.line_number for entry in out.line_claims}
        if claimed != set(range(1, len(lines) + 1)):
            raise ModelRetry(f"line_claims must cover every line number from 1 to {len(lines)}.")
        unknown = [cid for entry in out.line_claims for cid in entry.claim_ids if cid not in ledger]
        if unknown:
            raise ModelRetry("These claim ids are not in the ledger: " + ", ".join(unknown))

    try:
        output, usage = await run_struct_agent(
            system_prompt=SPLIT_SYSTEM,
            user_prompt=build_split_prompt(lines=lines, title=title, facts_text=facts_text),
            schema=SplitAnswer,
            models_cfg=models_cfg,
            model_name=model_name,
            step="split",
            effort="low",
            temperature=0.2,
            validate=validate,
            retries=1,
        )
        answer = SplitAnswer.model_validate(output.model_dump())
        screen = build_screen(
            lines=lines, answer=answer, title=title, ledger=ledger, warnings=outcome.warnings
        )
    except Exception:
        screen = fallback_screen(lines=lines, title=title, ledger=ledger)
        outcome.grouping_fallback = True
        usage = Usage(step="scripting_split", model=model_name, requests=0)
    return screen, outcome, usage


async def run_check(
    *,
    note: str,
    text: str,
    models_cfg: RuntimeModels,
    model_name: str,
    all_facts: list[tuple[str, str]] | None = None,
) -> tuple[CheckReport, Usage]:
    """The one truth-only check (orchestrator 12:52 step 2), against ALL facts.

    The check always sees ALL facts (orchestrator 13:42 point 3), even when
    the writer's note leaves out the facts of another video. When a sentence
    says "both" the facts of both sides are named as well (orchestrator
    11:52): a fact of one model is not given to both.
    """
    fact_block = ""
    if all_facts:
        fact_lines = "\n".join(f"- [{cid}] {t}" for cid, t in all_facts)
        fact_block = f"\n\nChecked facts (all of them):\n{fact_lines}"
        # 14:15 point 1: a hint, never a refusal — the checker decides whether
        # the text counts a number itself (an example of two quoted words may
        # say "two tokens").
        ungrounded = ungrounded_numbers(text, all_facts)
        if ungrounded:
            fact_block += (
                "\n\nThese numbers are in no fact (remove or ground them, unless "
                "the text counts them itself): " + ", ".join(ungrounded) + "."
            )
    if all_facts and "both" in text.lower():
        fact_lines = "\n".join(f"- [{cid}] {t}" for cid, t in all_facts)
        note = (
            f"{note}\n\nThis sentence says 'both', so check it against the "
            f"facts of both sides:\n{fact_lines}"
        )
    user_prompt = (
        f"{note}\n\nThe explanation:\n{text}{fact_block}\n\n"
        f"{CHECK_PROMPT}\n\n{EXAMPLE_AS_CLAIM_INSTRUCTION}"
    )

    def validate(out: CheckReport) -> None:
        for fault in out.faults:
            if len(fault.quote) < 3:
                raise ModelRetry("Each fault needs the exact quoted words.")

    output, usage = await run_struct_agent(
        system_prompt=CHECK_PROMPT,
        user_prompt=user_prompt,
        schema=CheckReport,
        models_cfg=models_cfg,
        model_name=model_name,
        step="check",
        effort="low",
        temperature=0.2,
        validate=validate,
    )
    report = CheckReport.model_validate(output.model_dump())
    return report, usage


async def _check_one_draft(
    *,
    record: DraftRecord,
    note: str,
    all_facts: list[tuple[str, str]],
    models_cfg: RuntimeModels,
    model_name: str,
    usages: list[dict[str, Any]],
    warnings: list[str],
    rewrite_note: str | None = None,
) -> FinishedDraft:
    """One draft on its own (orchestrator 12:52 step 2): one truth check
    against ALL facts; only if there are faults, ONE rewrite with those
    faults and the length 130 to 190. A failed check or rewrite costs only
    this draft: it stays word for word and the failure is a warning.

    The truth check never sees the owner's guidance block (it checks facts
    only); the rewrite does, through ``rewrite_note`` (the draft's note with
    the guidance block on top).
    """
    try:
        check, usage = await run_check(
            note=note,
            text=record.text,
            models_cfg=models_cfg,
            model_name=model_name,
            all_facts=all_facts,
        )
        usages.append(usage.model_dump())
        # The deterministic Engram/n-gram pair rule (2026-12-19) joins the
        # truth faults, so the ONE rewrite repairs it before narration.
        pair_faults = homophone_pair_faults(record.text)
        if pair_faults:
            check = check.model_copy(update={"faults": [*check.faults, *pair_faults]})
        # The repeated-clause rule (2026-12-19) joins them too: a sentence that
        # says the previous sentence's clause word for word is repaired by the
        # SAME one rewrite before narration.
        repeat_faults = repeated_clause_faults(record.text)
        if repeat_faults:
            check = check.model_copy(update={"faults": [*check.faults, *repeat_faults]})
        if not check.faults:
            return FinishedDraft(
                label=record.label,
                model=record.model,
                one_idea=record.one_idea,
                text=record.text,
                finished=record.text,
                seconds=record.seconds,
                faults=[],
            )
        rewritten, usage = await run_text_agent(
            system_prompt=SYS_PROMPT,
            user_prompt=build_rewrite_prompt(
                note=rewrite_note if rewrite_note is not None else note,
                draft=record.text,
                faults=check.as_prompt_text(),
            ),
            models_cfg=models_cfg,
            model_name=model_name,
            step="rewrite",
            effort="none",
            temperature=0.5,
        )
        usages.append(usage.model_dump())
        return FinishedDraft(
            label=record.label,
            model=record.model,
            one_idea=record.one_idea,
            text=record.text,
            finished=_spoken_answer(rewritten),
            seconds=record.seconds,
            faults=check.faults,
        )
    except Exception as exc:
        warnings.append(
            f"the check or rewrite of {record.label} did not complete "
            f"({str(exc)[:160]}); kept the draft word for word"
        )
        return FinishedDraft(
            label=record.label,
            model=record.model,
            one_idea=record.one_idea,
            text=record.text,
            finished=record.text,
            seconds=record.seconds,
            faults=[],
        )


def _apply_replacements(text: str, replacements: SentenceReplacements, warnings: list[str]) -> str:
    """Code replaces exactly the named sentences; every other word stays.

    A replacement that is only the commitment line never enters the text
    (orchestrator 11:52); an empty new sentence removes whole sentences (a
    remark that asks to leave something out).
    """
    for rep in replacements.replacements:
        old = rep.old_sentence.strip()
        raw_new = rep.new_sentence.strip()
        _, new = split_commitment(raw_new)
        new = new.strip()
        if not old:
            continue
        if raw_new and not new:
            warnings.append("a replacement spoke only the commitment line; kept the sentence")
            continue
        if not new:
            text = text.replace(old, "", 1)
            continue
        if old in text:
            text = text.replace(old, new, 1)
        else:
            warnings.append(
                f'the replacement for "{old[:50]}" found no exact match; kept the sentence'
            )
    return re.sub(r"  +", " ", text).strip()


async def _replace_false_sentences(
    *,
    note: str,
    text: str,
    sentences: list[str],
    models_cfg: RuntimeModels,
    model_name: str,
    usages: list[dict[str, Any]],
    warnings: list[str],
) -> str:
    """Step 4 (orchestrator 12:52): one call returns replacements for exactly
    the sentences the pick named false; code replaces them and everything
    else stays word for word. No other call touches the text after this."""
    try:
        output, usage = await run_struct_agent(
            system_prompt=REPLACEMENT_SYSTEM,
            user_prompt=build_replacement_prompt(note=note, draft=text, sentences=sentences),
            schema=SentenceReplacements,
            models_cfg=models_cfg,
            model_name=model_name,
            step="replace_false",
            effort="none",
            temperature=0.3,
        )
        usages.append(usage.model_dump())
    except Exception as exc:
        warnings.append(f"the replacement call did not complete ({str(exc)[:160]}); kept the text")
        return text
    return _apply_replacements(
        text, SentenceReplacements.model_validate(output.model_dump()), warnings
    )


async def write_script(
    *,
    title: str,
    goal: str,
    mental_object: dict[str, Any],
    treatment: dict[str, Any],
    ledger: dict[str, dict],
    models_cfg: RuntimeModels,
    owner_words: str | None = None,
    sibling_videos: list[str] | None = None,
    idea: str | None = None,
    fact_ids: list[str] | None = None,
    other_ideas: list[str] | None = None,
    other_fact_ids: list[str] | None = None,
    comparison: bool = False,
    drafts: int = 5,
    model_name: str | None = None,
    guidance: str = "",
) -> dict[str, Any]:
    """The script-quality entry point (orchestrator 12:52).

    Same keyword inputs as the produce workflow's script step (``title``,
    ``goal``, ``mental_object``, ``treatment``, ``ledger``, ``models_cfg``)
    and the same payload keys (``screen`` / ``critique`` / ``usages``). The
    owner's own words ride in ``owner_words``; when absent, ``goal`` stands
    in. When ``idea`` is given (the project was divided first), the writer
    gets that idea, its ``fact_ids``, and the other facts as "also true,
    only if you need it" — minus the facts that belong to another video of
    the division (``other_fact_ids``; the check and the pick still see ALL
    facts) — with the other videos' ``other_ideas`` as "told elsewhere";
    otherwise it writes from the angle and the full fact list.
    ``mental_object`` is accepted for workflow compatibility and not used.
    ``guidance`` is the owner's accepted teaching text for every video: it
    goes on top of the draft and the rewrite notes only, never into the
    truth check or the pick, and never overrides the facts.
    """
    started = time.monotonic()
    name = model_name or script_model_name(models_cfg)
    usages: list[dict[str, Any]] = []
    warnings: list[str] = []
    all_facts = _facts_from_ledger(ledger)
    if idea is not None:
        allowed = set(fact_ids) if fact_ids else None
        own_facts = [fact for fact in all_facts if allowed is None or fact[0] in allowed]
        own_ids = {claim_id for claim_id, _ in own_facts}
        # 13:42 point 3: the "also true" block leaves out the facts that
        # belong to another video of the division; the check and the pick
        # still see all facts.
        other_ids = set(other_fact_ids or [])
        note = build_divided_note(
            owner_words=owner_words or goal,
            idea=idea,
            facts=own_facts,
            other_facts=[
                fact for fact in all_facts if fact[0] not in own_ids and fact[0] not in other_ids
            ],
            other_ideas=other_ideas or [],
            comparison=comparison,
        )
    else:
        note = build_note(
            owner_words=owner_words or goal,
            facts=all_facts,
            angle=_angle(treatment),
            sibling_videos=sibling_videos,
        )
    # The owner's accepted teaching text sits on top of the draft note (and
    # therefore of the rewrite); the truth check and the pick keep the plain
    # note so guidance never reaches the fact check or overrides facts.
    _block = owner_guidance_block(guidance)
    draft_note = f"{_block}\n\n{note}" if _block else note

    # 1. Five free drafts at the same time (2 to 6 seconds each, so cheap);
    # a failed draft costs only itself.
    results = await asyncio.gather(
        *(
            _draft_once(
                label=f"draft-{index}",
                note=draft_note,
                models_cfg=models_cfg,
                model_name=name,
            )
            for index in range(1, drafts + 1)
        ),
        return_exceptions=True,
    )
    records = [
        result for result in results if isinstance(result, DraftRecord) and not result.failed
    ]
    failures = [
        f"draft-{index}: {result}"
        for index, result in enumerate(results, start=1)
        if not (isinstance(result, DraftRecord) and not result.failed)
    ]
    if not records:
        raise next(
            (result for result in results if isinstance(result, BaseException)),
            DraftFailed("no draft produced any spoken words"),
        )

    # 2. Each draft on its own, at the same time: one truth check against ALL
    # facts; only if there are faults, ONE rewrite with those faults. No
    # faults: the draft stays word for word.
    finished: list[FinishedDraft] = list(
        await asyncio.gather(
            *(
                _check_one_draft(
                    record=record,
                    note=note,
                    all_facts=all_facts,
                    models_cfg=models_cfg,
                    model_name=name,
                    usages=usages,
                    warnings=warnings,
                    rewrite_note=draft_note,
                )
                for record in records
            )
        )
    )

    # 3. One pick among the finished texts, numbered in random order; the
    # choosing call sees the owner's words, the idea and all facts. Without
    # the judge, keep the first finished text.
    try:
        index, still_false, reason, pick_usage = await pick_finished(
            drafts=[(draft.label, draft.finished) for draft in finished],
            owner_words=owner_words or goal,
            idea=idea or "",
            all_facts=all_facts,
            models_cfg=models_cfg,
            model_name=name,
        )
    except PickFailed as exc:
        index = 0
        still_false = []
        reason = f"pick failed ({exc}); kept the first finished draft"
        pick_usage = Usage(step="scripting_pick", model=name, requests=0)
    usages.append(pick_usage.model_dump())
    chosen = finished[index]
    text = chosen.finished
    one_idea = idea or chosen.one_idea

    # 4. Only if the pick named false sentences: one call returns
    # replacements for exactly those sentences; code replaces them and
    # everything else stays word for word. No other call touches the text
    # after this; the code replacement for pronunciation stays.
    if still_false:
        text = await _replace_false_sentences(
            note=note,
            text=text,
            sentences=still_false,
            models_cfg=models_cfg,
            model_name=name,
            usages=usages,
            warnings=warnings,
        )
    text, _ = apply_code_replacements(text)
    # Post-pick sound warnings (2026-12-19): the near-homophone pair rule
    # names a colliding sentence (the deterministic repair happened earlier,
    # in the truth check); every other speakability fault is one "may
    # mishear" warning. Both are stored warnings - the words stay (09:10).
    seen_quotes: set[str] = set()
    for fault in homophone_pair_faults(text):
        quote = fault.quote.strip()
        if quote not in seen_quotes:
            seen_quotes.add(quote)
            warnings.append(f"the near-homophone pair collides: {quote[:60]}")
    for fault in speakability_faults(text):
        quote = fault.quote.strip()
        if quote not in seen_quotes:
            seen_quotes.add(quote)
            warnings.append(f"the voice may mishear: {quote[:60]}")

    # 5. Split attaches claims to lines; a line without a claim is normal
    # and is never removed or rewritten (orchestrator 12:52 step 5).
    lines = cut_to_lines(text)
    screen, split, usage = await split_text(
        lines=lines, title=title, ledger=ledger, models_cfg=models_cfg, model_name=name
    )
    usages.append(usage.model_dump())
    if not screen.lines:
        raise DraftFailed("no line has any claim behind it")
    _deleted, screen_warnings = form_error_buckets(validate_quality(screen, ledger))

    all_warnings = [*split.warnings, *warnings, *screen_warnings]
    quality = QualityReport(
        form_passed=True,
        warnings=all_warnings,
        drafts=len(records),
        draft_failures=failures,
        pick=chosen.label,
        seconds=round(time.monotonic() - started, 1),
    )
    critique = ScriptCritique(
        can_predict=(
            idea or _angle(treatment) or "the video's one idea is stored with the division"
        ),
        unclear=(
            "; ".join(warning for warning in warnings if "mishear" in warning) or "none reported"
        ),
        sounds_generic=(
            "; ".join(f'"{fault.quote.strip()[:60]}"' for fault in chosen.faults[:3])
            if chosen.faults
            else "the checker found no faults in this draft"
        ),
    )
    return {
        "screen": screen.model_dump(mode="json"),
        "one_idea": one_idea,
        "critique": critique.model_dump(),
        "usages": usages,
        "note": note,
        "drafts": [
            {
                "label": draft.label,
                "seconds": draft.seconds,
                "text": draft.text,
                "finished": draft.finished,
            }
            for draft in finished
        ],
        "draft_failures": failures,
        "pick": {"label": chosen.label, "reason": reason, "still_false": still_false},
        "checks": {
            draft.label: {"faults": [fault.model_dump() for fault in draft.faults]}
            for draft in finished
        },
        "split": split.model_dump(),
        "quality": quality.model_dump(),
    }


async def revise_script_words(
    *,
    screen: ScreenScript,
    requests: list[dict[str, Any]],
    ledger: dict[str, dict],
    models_cfg: RuntimeModels,
    model_name: str | None = None,
    title: str | None = None,
    guidance: str = "",
) -> dict[str, Any]:
    """Revise a finished script from remarks about the words (orchestrator
    09:35/12:52): each remark goes through the same replacement mechanism as
    step 4 — one call returns replacements for exactly the sentences that
    need to change, code replaces them, and every other word stays word for
    word; then the text is cut and grouped again. A remark about memory
    leaves every other word untouched. ``guidance`` is the owner's accepted
    teaching text: it goes on top of every remark's prompt, and never
    overrides the facts.
    """
    started = time.monotonic()
    name = model_name or script_model_name(models_cfg)
    usages: list[dict[str, Any]] = []
    warnings: list[str] = []
    text = " ".join(line.text.strip() for line in screen.lines)
    for request in requests:
        remark = str(request.get("quote") or request.get("short") or "").strip()
        if not remark:
            continue
        try:
            output, usage = await run_struct_agent(
                system_prompt=REPLACEMENT_SYSTEM,
                user_prompt=build_word_remark_prompt(draft=text, remark=remark, guidance=guidance),
                schema=SentenceReplacements,
                models_cfg=models_cfg,
                model_name=name,
                step="revise_words",
                effort="none",
                temperature=0.3,
            )
            usages.append(usage.model_dump())
            text = _apply_replacements(
                text, SentenceReplacements.model_validate(output.model_dump()), warnings
            )
        except Exception as exc:
            warnings.append(
                f'the repair for the remark "{remark[:60]}" did not complete '
                f"({str(exc)[:160]}); kept the previous text"
            )
    lines = cut_to_lines(text)
    if not lines:
        raise DraftFailed("the revised script has no spoken words left")
    new_screen, split, usage = await split_text(
        lines=lines,
        title=title or screen.title,
        ledger=ledger,
        models_cfg=models_cfg,
        model_name=name,
    )
    usages.append(usage.model_dump())
    if not new_screen.lines:
        raise DraftFailed("no line has any claim behind it")
    _deleted, screen_warnings = form_error_buckets(validate_quality(new_screen, ledger))
    quality = QualityReport(
        form_passed=True,
        warnings=[*split.warnings, *warnings, *screen_warnings],
        drafts=0,
        draft_failures=[],
        pick="revise",
        seconds=round(time.monotonic() - started, 1),
    )
    return {
        "screen": new_screen.model_dump(mode="json"),
        "usages": usages,
        "text": text,
        "split": split.model_dump(),
        "quality": quality.model_dump(),
    }


async def fix_heard_line(
    *,
    line_text: str,
    scene_id: str,
    misheard_words: list[str],
    ledger: dict[str, dict],
    models_cfg: RuntimeModels,
    model_name: str | None = None,
) -> str:
    """Rewrite one recorded line once, with the misheard words in the prompt.

    A second take of a line that failed the word check with the same words
    does not help; this rewrites the line, then it is recorded again.
    """
    name = model_name or script_model_name(models_cfg)

    def validate(out: FixedLine) -> None:
        if len(out.text.split()) > 20:
            raise ModelRetry("The line is at most 20 words.")

    output, _usage = await run_struct_agent(
        system_prompt=(
            "You rewrite one narration line so the recogniser cannot mishear it. "
            "Keep the same facts. One sentence, at most 20 words. Return FixedLine."
        ),
        user_prompt=build_line_fix_prompt(
            line_text=line_text,
            scene_id=scene_id,
            misheard_words=misheard_words,
            facts_text=ledger_prompt(ledger),
        ),
        schema=FixedLine,
        models_cfg=models_cfg,
        model_name=name,
        step="line_fix",
        effort="low",
        validate=validate,
    )
    fixed = FixedLine.model_validate(output.model_dump()).text.strip()
    sentences = len([part for part in fixed.split(".") if part.strip()])
    if sentences != 1 or len(fixed.split()) > 20:
        return line_text
    return fixed
