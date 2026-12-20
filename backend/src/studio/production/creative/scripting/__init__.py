"""Script quality pipeline (orchestrator method, 2026-12-17 07:40/12:52/13:42).

The owner's own words + the claims as plain facts + the treatment only as
angle go in. The division (five divisions in parallel, one pick, the owner's
questions first) assigns each video its title, idea and facts; then five
free drafts, one truth-only check per draft with one rewrite only where a
draft has faults, one pick, one replacement call for the sentences the pick
still calls false, and a word-preserving split come out. ``write_script`` is
the entry point with the same inputs and payload keys as the produce
workflow's script step.
"""

from studio.production.creative.scripting.calls import run_struct_agent, run_text_agent
from studio.production.creative.scripting.divide import divide_project
from studio.production.creative.scripting.owner import (
    apply_candidate_titles,
    load_candidate_index,
    load_division,
    load_guidance,
    load_owner_words,
    load_project_angles,
    load_sibling_videos,
    save_division,
)
from studio.production.creative.scripting.pick import PickFailed, pick_finished
from studio.production.creative.scripting.prompts import (
    CHECK_PROMPT,
    DIVIDE_SYSTEM,
    DIVISION_PICK_SYSTEM,
    SYS_PROMPT,
    build_divide_prompt,
    build_division_pick_prompt,
    build_note,
)
from studio.production.creative.scripting.retry import retry_call
from studio.production.creative.scripting.rules import (
    as_heard,
    classify_form_error,
    cut_to_lines,
    distinctness_report,
    form_error_buckets,
    homophone_pair_faults,
    marks_comparison,
    repair_repeated_clauses,
    repeated_clause_faults,
    split_sentences,
    spoken_numbers,
    ungrounded_numbers,
    validate_quality,
    words_preserved,
)
from studio.production.creative.scripting.schemas import (
    CheckFault,
    CheckReport,
    DivisionItem,
    DivisionPickChoice,
    DivisionPlan,
    DivisionQuestion,
    DraftRecord,
    FinishedDraft,
    FixedLine,
    PickChoice,
    QualityReport,
    SentenceReplacement,
    SentenceReplacements,
    SplitOutcome,
)
from studio.production.creative.scripting.set_check import (
    SetCheckAnswer,
    SetScriptRecord,
    SwapFinding,
    check_script_set,
    derive_one_idea,
    repick_from_finished_drafts,
)
from studio.production.creative.scripting.writer import (
    DraftFailed,
    apply_code_replacements,
    fix_heard_line,
    revise_script_words,
    split_commitment,
    write_script,
)

__all__ = [
    "CHECK_PROMPT",
    "DIVISION_PICK_SYSTEM",
    "DIVIDE_SYSTEM",
    "SYS_PROMPT",
    "CheckFault",
    "CheckReport",
    "DivisionItem",
    "DivisionPickChoice",
    "DivisionPlan",
    "DivisionQuestion",
    "DraftFailed",
    "DraftRecord",
    "FinishedDraft",
    "FixedLine",
    "PickChoice",
    "PickFailed",
    "QualityReport",
    "SentenceReplacement",
    "SentenceReplacements",
    "SetCheckAnswer",
    "SetScriptRecord",
    "SplitOutcome",
    "SwapFinding",
    "apply_candidate_titles",
    "apply_code_replacements",
    "as_heard",
    "build_divide_prompt",
    "build_division_pick_prompt",
    "build_note",
    "check_script_set",
    "classify_form_error",
    "cut_to_lines",
    "derive_one_idea",
    "divide_project",
    "distinctness_report",
    "fix_heard_line",
    "form_error_buckets",
    "homophone_pair_faults",
    "load_candidate_index",
    "load_division",
    "load_guidance",
    "load_owner_words",
    "load_project_angles",
    "load_sibling_videos",
    "marks_comparison",
    "pick_finished",
    "repeated_clause_faults",
    "repair_repeated_clauses",
    "repick_from_finished_drafts",
    "retry_call",
    "revise_script_words",
    "run_struct_agent",
    "run_text_agent",
    "save_division",
    "split_commitment",
    "split_sentences",
    "spoken_numbers",
    "ungrounded_numbers",
    "validate_quality",
    "words_preserved",
    "write_script",
]
