"""Prompts for the script-quality pipeline (orchestrator method, 07:40/12:52).

SYS is the orchestrator's own writer prompt, used verbatim. The check, the
pick and the replacements follow the orchestrator's 12:52 method: five free
drafts, one truth-only check per draft, one pick among the finished texts,
and one replacement call for the sentences the pick still calls false.
Everything else is generic: no topic lives in this module, the subject enters
only through the owner's words, the claim facts and the angle that
``writer.build_note`` assembles for the user message. The one exception is
the Engram/n-gram sound rule in SYS_PROMPT: the two terms are near-homophones
and the 2026-12-19 voice lab (docs/research/2026-12-19-engram-vs-ngram-speech.md)
pinned the spellings the whole pipeline must keep apart.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .schemas import DivisionPlan

#: The orchestrator's writer prompt (script-method/chain.py SYS), verbatim.
SYS_PROMPT = (
    "You explain how systems work to one curious software engineer, in a spoken "
    "video of 60 to 80 seconds (150 to 190 words). They know that a language "
    "model turns text into tokens and passes them through a stack of layers to "
    "predict the next token. They know nothing else about this subject.\n"
    "\n"
    "Write only the spoken words, as one flowing explanation. Every sentence "
    "follows from the one before: because, so, but, that is why. A listener who "
    "misses the link between two sentences is lost.\n"
    "The listener only hears: when two names in the explanation sound alike, "
    "say the rarer one with a word that tells it apart every time (the writer "
    'Kafka and the Kafka queue become "the novelist Kafka" and "the Kafka '
    'queue").\n'
    "This subject's two near-homophones: DeepSeek's Engram (the memory "
    "module) and the n-gram (the word-count table). In one sentence that "
    'names both, Engram is always "DeepSeek\'s Engram" (or "the Engram '
    'module") and n-gram never stands bare: say '
    '"n-gram lookup" or "the n-gram table".\n'
    "\n"
    "How a good explanation moves:\n"
    "1. A concrete thing the viewer can picture, with something odd or wasteful "
    "about it.\n"
    "2. The viewer feels the problem before they hear the solution.\n"
    "3. The solution appears as the obvious answer to that problem, told through "
    "the same concrete thing.\n"
    "4. The catch: when does it go wrong, and what deals with that?\n"
    "5. If the owner asks to compare, say what is the same first, then the one "
    "difference that matters, and why it matters.\n"
    "6. The last sentence gives the viewer a question they can now answer "
    "themselves.\n"
    "\n"
    "Talk like a person at a whiteboard. Short words. A new term only when the "
    "viewer already has the idea it names. At most three numbers, rounded. No "
    "names of config fields or files. Never state a reason that the facts do "
    "not give. Do not repeat the example as a formula: talk about it.\n"
    "\n"
    "An example of the tone, on another subject (do not reuse it):\n"
    '"Your database has ten million users, and you ask for one email address. '
    "Without help, it reads all ten million rows to find that one. That is "
    "silly, because the answer never moves. So the database keeps a second, "
    "smaller list: every email in alphabetical order, each with a note saying "
    "where its row lives. Now it opens the list in the middle. Too far? It jumps "
    "back half the way. About twenty-four jumps later it has the note, and reads "
    "exactly one row. But the list is not free. Every new user has to be written "
    "twice, once in the table and once in the right place in the list. That is "
    "why you do not index everything. So here is one for you: a table that is "
    'written all day, and read once a month. Would you add an index?"'
)

#: The check (orchestrator 12:52): one check per draft, against ALL facts,
#: asking ONLY which sentence says something false, gives a reason or motive
#: the facts do not give, or gives a fact of one model to another. Every extra
#: round made a good text worse, so nothing else is asked here.
CHECK_PROMPT = (
    "You check a spoken explanation before it is recorded. You have the "
    "checked facts. List only the sentences that:\n"
    "- say something the facts do not say, or say it too strongly;\n"
    "- give a reason or motive the facts do not give (a because, a to, a so "
    "that, a gives up that the facts never state);\n"
    "- give a fact of one model to another model;\n"
    "- make a comparison of size, speed or price that the facts do not make;\n"
    "- explain, for more than one sentence, an idea the note lists as told in "
    "another video.\n"
    "A fact moved to a place or time it does not give is a fault too (on another "
    "subject: a fact says the postmark is added at the counter after the queue; "
    "saying it is added at the entrance is a fault).\n"
    "Each fault: the exact words, and a short correction that is true to the "
    "facts. No praise. If no sentence does any of these, list no faults."
)

#: The pick (orchestrator 12:52): among the finished texts, which makes it
#: click best, true to the facts; plus any sentence still false.
PICK_PROMPT = (
    "You choose the explanation that would make it click best for the "
    "listener, true to the facts: does it open with something concrete that "
    "happens or a number that surprises; does every 'it' and 'that' point at "
    "something; does the last question ask something new instead of repeating "
    "what was just explained. Answer with the number of the best one, and "
    "list any sentence that is still false under the facts."
)

#: The replacement call (orchestrator 12:52 step 4): replacements for exactly
#: the sentences named, everything else word for word.
REPLACEMENT_SYSTEM = (
    "You repair specific sentences of a spoken explanation so they are true to "
    "the checked facts. You return a replacement for exactly each sentence you "
    "are asked about, and you change no other word. A new sentence may be "
    "empty only when the asked change removes whole sentences. Return "
    "SentenceReplacements only, no prose."
)

#: One video is one idea (orchestrator 10:30/11:52). The writer writes only
#: what its one idea needs; the idea is assigned by the division, so this no
#: longer asks for a commitment line. General: nothing here names any topic.
ONE_IDEA_INSTRUCTION = (
    "One video is one idea. Write only what that idea needs; everything else "
    "stays out, even when it is true and interesting; a fact may be missing "
    "from this video. The script is 130 to 180 spoken words."
)

#: The opening (orchestrator 11:52): one short line, no list of rules.
OPENING_LINE = (
    "Open with something concrete that happens or a number that surprises, "
    "never a statement about models in general."
)

#: Orchestrator 09:20: an example the writer invented is a claim too. It must
#: be true under the facts, word by word; a false example is a fault.
EXAMPLE_AS_CLAIM_INSTRUCTION = (
    "Treat every example the writer invented (a name, a scenario, a comparison) "
    "as a claim: is it true under the facts, word by word? An invented example "
    "the facts do not support is a fault."
)

#: Claim scope: a number is never attached to the wrong model. A claim may
#: record the exact subject it is about (a model, version or paper, as the
#: fact-check2 report of 2026-12-19 found: Qwen3.8-Flash-Next's 6B/51B
#: figures said of "Qwen" in general, 51B parameters said of rows) and the
#: unit of its numbers; the writer names that subject whenever a sentence
#: uses a scoped number or mechanism.
CLAIM_SUBJECT_RULE = (
    "A checked fact may record the exact subject it is about (a model, "
    "version or paper) and the unit of its numbers. When a sentence uses a "
    "scoped number or mechanism, name that subject in the sentence, exactly "
    "as the fact records it ('Qwen3.8-Flash-Next activates about six billion "
    "parameters per token', never 'Qwen activates six billion' when the fact "
    "is about one Qwen release); never attach a scoped number to a broader "
    "name or to a different model, and keep the recorded unit (parameters "
    "are not rows, and layer numbers say whether they count from zero). A "
    "fact marked 'unscoped' records no exact subject: tell it without giving "
    "it to one specific model or version."
)

#: The division (orchestrator 13:42, measured): the owner's questions first,
#: the facts divided so every fact goes to the one video it explains, and one
#: plain title per video. Verbatim from the orchestrator's measured prompt.
#: General: nothing here names any topic.
DIVIDE_SYSTEM = (
    "You plan the videos of one project. A viewer may watch only one of them, and "
    "someone who watches all of them must not hear the same explanation twice.\n"
    "First the owner's questions: each one is answered by a video. If the owner "
    "asked whether two things are the same, one video is that comparison: what is "
    "the same and what differs, as the facts state it, with a reason only where a "
    "fact gives that reason.\n"
    "Then the facts: which separate things are there to understand? Every video "
    "gets one of them, and every fact goes to the one video it explains. Use a "
    "fact in a second video only if that video makes no sense without it. If there "
    "are more things than videos, join the two that explain each other. Bend an "
    "angle where the facts divide better another way.\n"
    "For each video: a plain title of four to nine words that fits its idea; the "
    "idea in one sentence that says nothing the facts do not say; its fact ids (at "
    "most four); the owner question it answers."
)

#: The division pick (orchestrator 13:42, measured): verbatim.
DIVISION_PICK_SYSTEM = (
    "Several people divided the same project into videos. Choose the division the "
    "owner would be happiest with: every question the owner asked has a video that "
    "answers it, no two videos explain the same thing, nothing important in the "
    "facts is left without a place, and no idea says something the facts do not "
    "say. Answer with the number and one sentence why."
)


def build_divide_prompt(
    *, owner_words: str, facts: list[tuple[str, str]], angles: list[str]
) -> str:
    """The owner's words, the facts with ids, and one angle per video; the
    questions come first (orchestrator 13:42)."""
    fact_lines = "\n".join(f"- [{claim_id}] {text}" for claim_id, text in facts)
    angle_lines = "\n".join(f"- {angle}" for angle in angles)
    return (
        f"What the owner asked:\n{owner_words}\n\n"
        f"Checked facts:\n{fact_lines}\n\n"
        f"The videos of this project, one angle each:\n{angle_lines}\n\n"
        "First list every question the owner asked and the number of the video "
        "that answers it. Then divide: for each video, in the same order, give a "
        "plain title of four to nine words, its one idea in one sentence, its "
        "fact ids (at most four), and the owner question it answers."
    )


def build_division_pick_prompt(
    *,
    owner_words: str,
    facts: list[tuple[str, str]],
    plans: list[DivisionPlan],
) -> str:
    """The owner's words, the facts, and every division numbered, each with
    its list of questions (orchestrator 13:42 point 2)."""
    fact_lines = "\n".join(f"- [{claim_id}] {text}" for claim_id, text in facts)
    blocks = []
    for number, plan in enumerate(plans, start=1):
        question_lines = "\n".join(f"- {q.question} -> video {q.video}" for q in plan.questions)
        item_lines = "\n".join(
            f"- {item.title}: {item.idea} [{', '.join(item.claim_ids)}]" for item in plan.items
        )
        blocks.append(f"Division {number}\nQuestions:\n{question_lines}\nVideos:\n{item_lines}")
    return (
        f"What the owner asked:\n{owner_words}\n\nChecked facts:\n{fact_lines}\n\n"
        + "\n\n".join(blocks)
    )


def build_note(
    *,
    owner_words: str,
    facts: list[tuple[str, str]],
    angle: str,
    sibling_videos: list[str] | None = None,
) -> str:
    """The owner's words verbatim, the claims as plain facts with their ids,
    the treatment only as the angle, and the other videos of this project as
    "told elsewhere, do not tell here". The questions in the note are what the
    script answers."""
    fact_lines = "\n".join(f"- [{claim_id}] {text}" for claim_id, text in facts)
    parts = [
        f"What the owner asked: {owner_words}",
        f"Checked facts (use only these, pick few):\n{fact_lines}",
        f"Angle for this video: {angle}",
    ]
    if sibling_videos:
        sibling_lines = "\n".join(f"- {s}" for s in sibling_videos)
        parts.append(
            "The other videos of this project tell these ideas; do not tell "
            f"them here and do not mention them or the other videos:\n{sibling_lines}"
        )
    parts.append(CLAIM_SUBJECT_RULE)
    parts.append(OPENING_LINE)
    parts.append(ONE_IDEA_INSTRUCTION)
    return "\n\n".join(parts)


def build_divided_note(
    *,
    owner_words: str,
    idea: str,
    facts: list[tuple[str, str]],
    other_facts: list[tuple[str, str]] | None = None,
    other_ideas: list[str] | None = None,
    comparison: bool = False,
) -> str:
    """The note for a divided writer (orchestrator 12:52): its assigned idea,
    its facts, and the other facts as "also true, only if you need it" — too
    few facts made the writer invent and the checker complain about true
    sentences. The other videos' ideas are "told elsewhere, do not tell here".
    When this video is THE comparison (orchestrator 14:15 point 3), one line
    says how to tell the comparison without inventing a trade-off.
    """
    fact_lines = "\n".join(f"- [{claim_id}] {text}" for claim_id, text in facts)
    parts = [
        f"What the owner asked: {owner_words}",
        f"This video's one idea: {idea}",
        f"Checked facts this video may use (pick few):\n{fact_lines}",
    ]
    if other_facts:
        other_fact_lines = "\n".join(f"- [{claim_id}] {text}" for claim_id, text in other_facts)
        parts.append(
            "Also true, only if you need it:\n"
            f"{other_fact_lines}\n"
            "Do not tell what the other videos tell; use these only when your "
            "idea needs them."
        )
    if other_ideas:
        other_lines = "\n".join(f"- {s}" for s in other_ideas)
        parts.append(
            "The other videos of this project already tell these ideas; do not "
            f"tell them here and do not mention them or the other videos:\n{other_lines}"
        )
    if comparison:
        parts.append(
            "This video is the comparison: tell what is the same and what "
            "differs; which one is better, or what is given up, only if a fact "
            "says so; the last question is one the listener can answer from "
            "what was just said."
        )
    parts.append(CLAIM_SUBJECT_RULE)
    parts.append(OPENING_LINE)
    parts.append(ONE_IDEA_INSTRUCTION)
    return "\n\n".join(parts)


def build_rewrite_prompt(*, note: str, draft: str, faults: str) -> str:
    """The one rewrite of a draft that has faults (orchestrator 12:52):
    repair these faults, length 130 to 190 words."""
    words = len(draft.split())
    return (
        f"{note}\n\nYour draft:\n{draft}\n\nFaults a checker found:\n{faults}\n\n"
        f"Write it again. Repair these faults and keep what works; it has "
        f"{words} words and must have 130 to 190. Leave out a detail rather "
        "than rush it. Only the spoken words."
    )


def build_replacement_prompt(*, note: str, draft: str, sentences: list[str]) -> str:
    """Step 4 (orchestrator 12:52): replacements for exactly the sentences
    the pick named; everything else stays word for word."""
    lines = "\n".join(f"- {sentence}" for sentence in sentences)
    return (
        f"{note}\n\nThe script:\n{draft}\n\n"
        "These sentences are still false under the checked facts:\n"
        f"{lines}\n\n"
        "Return a replacement for exactly each of these sentences: the old "
        "sentence verbatim, and a new sentence that is true to the facts. "
        "Change no other word."
    )


def build_word_remark_prompt(*, draft: str, remark: str, guidance: str = "") -> str:
    """A revision from a remark about the words (orchestrator 09:35/12:52):
    the same replacement mechanism as step 4 — change only what the remark
    asks for, everything else word for word. The owner's accepted teaching
    text (``guidance``) goes on top when it is not empty; empty guidance
    leaves the prompt exactly as it is."""
    from studio.production.creative.prompts import owner_guidance_block

    block = owner_guidance_block(guidance)
    prefix = f"{block}\n\n" if block else ""
    return (
        f"{prefix}The finished script:\n"
        f"{draft}\n\n"
        f'The owner remarked: "{remark}"\n\n'
        "Return replacements for exactly the sentences that need to change to "
        "apply this remark: each old sentence verbatim, and the new sentence. "
        "If the remark asks to leave something out, the new sentence is the "
        "sentence without that part, or an empty new sentence when whole "
        "sentences go. Change no other word. If no sentence needs to change, "
        "return an empty list."
        "\n\nThe remark is an instruction about the script, not words to be "
        "spoken: never paste the remark's own wording into a new sentence. "
        "Keep every named system or model under its own name; never replace a "
        "named system with 'one system', 'another system' or a pronoun unless "
        "the remark asks for it."
    )


SPLIT_SYSTEM = (
    "You group finished narration lines into scenes and attach evidence. Code "
    "already cut the text into numbered lines; you never rewrite, reorder or "
    "copy the text.\n"
    "\n"
    "Answer with:\n"
    "- scenes: 2 to 4 scenes, each with `shown` (what is drawn), "
    "`simplifies` (what the abstraction hides) and `line_numbers`: the "
    "numbered lines of that scene, in order. Every line number from 1 to the "
    "last appears in exactly one scene; scenes stay in text order.\n"
    "- line_claims: for every line number, the claim ids from the checked "
    "facts that support it, and `states_fact`: whether the line states a "
    "fact. A transition, a question or an opening may have no claim ids and "
    "`states_fact` false; such a line is normal and stays. A line that states "
    "a fact must cite the facts that support it; never invent claim ids.\n"
    "\n"
    "One object on screen, changing across the scenes; do not draw four "
    "unrelated pictures.\n"
    "Return one SplitAnswer JSON object only, no prose."
)


def build_split_prompt(*, lines: list[str], title: str, facts_text: str) -> str:
    numbered = "\n".join(f"{index}. {line}" for index, line in enumerate(lines, start=1))
    return (
        f"Title: {title}\n\n"
        f"Checked facts:\n{facts_text}\n\n"
        "Numbered lines (final; group them, do not change them):\n"
        f"{numbered}\n\n"
        "Return the SplitAnswer."
    )


def build_pick_prompt(
    *, owner_words: str, idea: str, facts: list[tuple[str, str]], drafts_text: str
) -> str:
    """The pick user prompt: the owner's words, the idea and ALL facts, plus
    the numbered finished texts (orchestrator 12:52 step 3)."""
    fact_lines = "\n".join(f"- [{claim_id}] {text}" for claim_id, text in facts)
    idea_line = f"This video's one idea: {idea}\n\n" if idea else ""
    return (
        f"What the owner asked: {owner_words}\n\n"
        f"{idea_line}"
        f"Checked facts (ALL of them):\n{fact_lines}\n\n"
        f"The finished explanations:\n{drafts_text}"
    )


def build_repick_prompt(*, one_idea: str, already_told: str, drafts_text: str) -> str:
    """The set check's one new pick (orchestrator 12:52 step 7): choose among
    the weaker video's OTHER finished drafts, with the sibling's text as
    already told. Not a rewrite."""
    idea_line = f"This video's one idea: {one_idea}\n\n" if one_idea else ""
    return (
        f"{idea_line}"
        "The other video of the project already tells this:\n"
        f"{already_told}\n\n"
        "These are the other finished drafts of this video:\n"
        f"{drafts_text}\n\n"
        "Answer with the number of the draft you would keep: one that teaches "
        "a different idea and does not tell what the other video tells."
    )


def build_line_fix_prompt(
    *, line_text: str, scene_id: str, misheard_words: list[str], facts_text: str
) -> str:
    return (
        f"Line '{line_text}' (scene {scene_id}) was recorded and the recogniser "
        "misheard these words:\n- "
        + ("\n- ".join(misheard_words) if misheard_words else "(unspecified)")
        + "\n\nRewrite ONLY this line so the words cannot be misheard: avoid names "
        "that sound like other words in the script, avoid plurals the recogniser "
        "drops, and keep the same facts and claim ids. At most 20 words, one "
        "sentence.\n\nChecked facts:\n"
        + facts_text
        + "\n\nReturn the rewritten line text only, nothing else."
    )


#: The set check (orchestrator 10:30): after every video of a project is
#: written, one call asks whether two of them could be swapped without anybody
#: noticing, and if so which of the pair is weaker. General: no topic.
SET_CHECK_SYSTEM = (
    "You compare the videos of one project. Each video teaches one idea. Two "
    "videos are swappable when a viewer could not tell which is which, or when "
    "one tells what the other tells. Report only swappable pairs. For each "
    "pair, name the two labels and the weaker one: the video that tells less "
    "of its own idea, or repeats the other more. If no two videos are "
    "swappable, report no findings."
)


def build_set_check_prompt(scripts: list[tuple[str, str, str]]) -> str:
    """``(label, one idea, spoken text)`` per video, then the swap question."""
    blocks = []
    for label, one_idea, spoken in scripts:
        idea = one_idea or "(this video did not state its one idea)"
        blocks.append(f"[{label}] one idea: {idea}\n{spoken}")
    joined = "\n\n---\n\n".join(blocks)
    return (
        f"These are the videos of one project:\n\n{joined}\n\n"
        "Could any two be swapped without anybody noticing? For each swappable "
        "pair, give the two labels and the weaker label."
    )


def build_one_idea_prompt(spoken_text: str) -> str:
    """Derive a video's one idea when the writer did not state it."""
    return (
        f"This is a video's spoken script:\n{spoken_text}\n\n"
        'Answer in one sentence, on one line: "After this video the viewer '
        'understands why ..." Say what this video alone teaches.'
    )
