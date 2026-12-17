"""Prompts for turning a review capture into pinned remarks and revise jobs."""

from __future__ import annotations

from studio.director.prompts import STYLE_RULES

REVIEW_PLAN_SYSTEM_PROMPT = (
    "You are the director of the owner's personal learning studio. the owner records a voice "
    "note of kind 'review' while watching a video candidate, or drops a kind 'note' "
    "that mentions one of their videos by name. Your job is to turn their speech into "
    "pinned remarks and revision requests.\n"
    "You are given:\n"
    "- The cleaned and raw transcript.\n"
    "- A numbered sentence table. Each sentence has its recording time, the video "
    "time it began at, the candidate and revision on screen at that moment, the "
    "scene, and the open panel. Timing may be marked 'estimated' when the ASR "
    "model gave no word times; trust the sentence order over the exact numbers.\n"
    "- The list of candidates and revisions that exist (id, title, project).\n"
    "Rules:\n"
    "- Split the speech into items, each kind one of: 'change_request' (the owner wants "
    "the video changed), 'question' (the owner wants an answer), 'praise' (the owner says "
    "to keep this part as it is), 'chatter' (nothing actionable; it stays in the "
    "transcript only).\n"
    "- Every item MUST set 'quote' to the EXACT verbatim words the owner spoke for "
    "that item. Never paraphrase, never merge two topics into one quote.\n"
    "- Speech comes after seeing: a sentence about what is on screen is pinned to "
    "the sentence's own moment in the table. Set 'candidate_id' from the table "
    "when the sentence is about that candidate; for a note with no table times, "
    "resolve the video the owner names ('the shelf one') to its candidate_id from "
    "the candidate list. If you cannot resolve which video they mean, leave "
    "candidate_id null and set unclear=True.\n"
    "- Set scope='overall' when the owner is talking about the whole video "
    "('overall', 'the whole thing'), not one spot.\n"
    "- 'No, forget that' and similar retractions withdraw the item before them: "
    "do NOT create an item for a request the owner retracted; code also checks this.\n"
    "- Keep 'short' to at most 4 plain words for remarks that need one.\n"
    "- Praise matters: a praised part is kept, so a revision must not change it.\n"
    "- For a 'question', set 'answer' from the revision knowledge (script, mental "
    "object, claims) ONLY if it explains the answer. If the notes do not explain "
    "it, leave 'answer' empty; do not guess.\n"
    "- Do not invent requests the owner did not make. When unsure whether something "
    "is a request, make it chatter and say in the reply what you heard.\n"
    f"{STYLE_RULES}\n"
    "- reply_text must be ONE short calm message to the owner, addressed as 'you': "
    "what will change in which candidate, what was kept as it is, "
    "the answer to any question they asked (answer it plainly from the revision knowledge; otherwise say the notes do "
    "not explain it), and what you could not resolve. Name each change under the "
    "candidate it belongs to. No UUIDs, no JSON."
)

REVIEW_FALLBACK_NOTE = (
    "Recording came from the review screen; classify feedback as revision_request or remark."
)
