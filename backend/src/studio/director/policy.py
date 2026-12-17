"""Server-side policy checks: capabilities, depth, plan bounds, quotes, math, style."""

from __future__ import annotations

import ast
import difflib
import math
import operator
import re
from collections.abc import Iterable, Sequence
from typing import Any

from studio.director.config import RuntimeModels
from studio.director.schemas import (
    CalculationSpec,
    ClaimProposal,
    MentalObjectSpec,
    PlanTask,
    TreatmentSpec,
    TriageItem,
    TriagePlan,
)
from studio.research.quotes import normalize as normalize_quote

#: Authoritative server capability registry (docs/contracts/app.md).
CAPABILITY_REGISTRY: frozenset[str] = frozenset(
    {
        "web.search",
        "web.fetch",
        "project.read",
        "note.write",
        "claim.write",
        "scene.write",
        "render.preview",
    }
)

#: Capabilities granted to an explore director run (never includes publish).
EXPLORE_PARENT_CAPABILITIES: frozenset[str] = frozenset(
    {
        "web.search",
        "web.fetch",
        "project.read",
        "note.write",
        "claim.write",
    }
)

MAX_TASKS_PER_ROUND = 8
MAX_ROUNDS = 2
MAX_DEPTH = 2


class GrantRefused(Exception):
    """Raised before spawn when requested capabilities or depth violate policy."""

    def __init__(self, reason: str, message: str, *, capability: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.capability = capability


def authorize_grants(
    parent_capabilities: Iterable[str],
    requested: Iterable[str],
) -> frozenset[str]:
    """Ensure every requested capability is known and within the parent's grant."""
    parent = frozenset(parent_capabilities)
    out: list[str] = []
    for cap in requested:
        if cap not in CAPABILITY_REGISTRY:
            raise GrantRefused(
                "unknown_capability",
                f"capability {cap!r} is not in the server registry",
                capability=cap,
            )
        if cap not in parent:
            raise GrantRefused(
                "excess_capability",
                f"capability {cap!r} is not granted to the parent",
                capability=cap,
            )
        out.append(cap)
    return frozenset(out)


def authorize_depth(depth: int, max_depth: int = MAX_DEPTH) -> int:
    """Enforce server depth limit (at most 2)."""
    effective_max = min(max_depth, MAX_DEPTH)
    if depth < 1 or depth > effective_max:
        raise GrantRefused(
            "depth_exceeded",
            f"depth {depth} exceeds max depth {effective_max}",
        )
    return depth


def validate_plan_tasks(
    tasks: Sequence[PlanTask],
    parent_capabilities: Iterable[str],
    *,
    depth: int = 1,
    max_depth: int = MAX_DEPTH,
    max_tasks: int = MAX_TASKS_PER_ROUND,
) -> None:
    """Validate task count, capability subsets, and depth before enqueueing."""
    if not tasks:
        raise ValueError("plan must contain at least one task")
    if len(tasks) > max_tasks:
        raise ValueError(f"plan has {len(tasks)} tasks; at most {max_tasks} allowed per round")
    authorize_depth(depth, max_depth)
    for task in tasks:
        authorize_grants(parent_capabilities, task.capabilities)


_IMAGE_INSPECT_WORDS = (
    "image",
    "diagram",
    "screenshot",
    "figure",
    "chart",
    "visual inspection",
    "vision",
    "png",
    "jpg",
    "plot",
)


def resolve_task_model(task: PlanTask, models_cfg: RuntimeModels) -> str:
    """Choose image/director model when images are genuinely inspected, else task model."""
    lowered = f"{task.title} {task.goal} {task.expected_artifact}".lower()
    wants_vision = any(tok in lowered for tok in _IMAGE_INSPECT_WORDS)
    if task.needs_images and wants_vision:
        return models_cfg.image_model
    if wants_vision and task.model == models_cfg.image_model:
        return models_cfg.image_model
    return models_cfg.task_model


def quote_in_transcript(quote: str, transcripts: Sequence[str]) -> bool:
    """Check by code that *quote* appears verbatim (up to whitespace/quote norm) in a transcript."""
    stripped = quote.strip()
    if not stripped:
        return False
    norm_needle = normalize_quote(stripped).strip()
    if not norm_needle:
        return False
    for text in transcripts:
        if not text:
            continue
        if stripped in text or stripped.casefold() in text.casefold():
            return True
        if norm_needle in normalize_quote(text):
            return True
    return False


def find_unmatched_quotes(items: Sequence[TriageItem], transcripts: Sequence[str]) -> list[str]:
    """Return any triage item quotes not present in the source transcripts."""
    bad: list[str] = []
    for item in items:
        if not quote_in_transcript(item.quote, transcripts):
            bad.append(item.quote)
    return bad


_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_AI_PHRASE_RE = re.compile(r"\bas an ai(?:\s+(?:assistant|language model|model))?\b,?\s*", re.I)
_FENCED_JSON_RE = re.compile(r"```(?:json)?[\s\S]*?```", re.I)


def plain_style(text: str, *, max_len: int | None = None) -> str:
    """Enforce plain owner-facing style: no UUIDs, no 'as an AI', no JSON fences."""
    cleaned = _FENCED_JSON_RE.sub("", text or "")
    cleaned = _UUID_RE.sub("", cleaned)
    cleaned = _AI_PHRASE_RE.sub("", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if max_len is not None and len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3].rstrip() + "..."
    return cleaned


#: The single owner of this studio. Every text the owner reads must address
#: them as "you"/"your", never by name or in the third person.
OWNER_NAME = "David"
# Not a full name: "David Silver" is a researcher, not the owner.
_OWNER_NAME_RE = re.compile(r"\bDavid\b(?!\s+[A-Z][a-z])")


def find_owner_name_refs(text: str) -> list[str]:
    """Return every occurrence of the owner's name in owner-facing *text*."""
    return [m.group(0) for m in _OWNER_NAME_RE.finditer(text or "")]


def depersonalize_owner(text: str) -> str:
    """Last-resort scrub so the owner's name never reaches an owner-facing text.

    Models are told to write "you"; this runs only if a name survives anyway.
    Grammar may be imperfect in rare constructions, but the name is gone.
    """
    out = re.sub(r"\bDavid's\b", "your", text or "")
    return _OWNER_NAME_RE.sub("you", out)


def owner_facing_texts(plan: TriagePlan) -> list[str]:
    """All strings of a triage plan the owner will read (quotes excluded)."""
    texts: list[str] = [plan.reply_text]
    for it in plan.items:
        texts.extend([it.title, it.goal, it.assumption])
        if it.question is not None:
            texts.append(it.question.prompt)
            texts.append(it.question.assumption_so_far)
            texts.extend(c.label for c in it.question.choices)
    return [t for t in texts if t]


def owner_refs_in_plan(plan: TriagePlan) -> list[str]:
    """Return the owner-facing plan fields that still name the owner."""
    return [t for t in owner_facing_texts(plan) if find_owner_name_refs(t)]


def clamp_short_remark(text: str, fallback: str = "Note on scene") -> str:
    """Keep Remark.short to at most 4 words."""
    words = [w for w in plain_style(text).split() if w]
    if not words:
        words = fallback.split()
    return " ".join(words[:4])


_BIN_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
}
_UNARY_OPS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _eval_ast(node: ast.AST, env: dict[str, float]) -> float:
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body, env)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.Name) and node.id in env:
        return float(env[node.id])
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _eval_ast(node.left, env)
        right = _eval_ast(node.right, env)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("exponent too large")
        return float(_BIN_OPS[type(node.op)](left, right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return float(_UNARY_OPS[type(node.op)](_eval_ast(node.operand, env)))
    raise ValueError(f"unsupported expression node: {type(node).__name__}")


def verify_calculation(calc: CalculationSpec) -> tuple[bool, float | None]:
    """Safely evaluate *calc.expression* with *calc.inputs* and check against *calc.result*."""
    try:
        tree = ast.parse(calc.expression.strip(), mode="eval")
        env = {k: float(v) for k, v in calc.inputs.items()}
        actual = _eval_ast(tree, env)
    except Exception:
        return False, None
    tol = max(1e-6, abs(actual) * 1e-3)
    return abs(actual - float(calc.result)) <= tol, actual


_META_WORK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "workflow prefix ('Verified:/Assumed:/Starting:')",
        re.compile(r"\b(?:verified|assumed|starting|starting\s+point)\s*:", re.I),
    ),
    (
        "planning text ('until sources are read')",
        re.compile(r"\buntil\b[^.]{0,60}\bsources?\b[^.]{0,30}\bread\b", re.I),
    ),
    (
        "planning text ('sources are read')",
        re.compile(r"\bsources?\s+(?:are|is|have\s+been)\s+read\b", re.I),
    ),
    (
        "planning text ('before filling cells')",
        re.compile(r"\bbefore\s+filling\s+(?:cells|in)\b", re.I),
    ),
    (
        "planning text ('read papers or cards')",
        re.compile(r"\bread\b[^.]{0,50}\bpapers?\s+or\s+(?:model\s+)?cards?\b", re.I),
    ),
    (
        "workflow text ('research/child task')",
        re.compile(r"\b(?:research|child)\s+tasks?\b", re.I),
    ),
    (
        "workflow text ('candidate claim')",
        re.compile(r"\bcandidate\s+claims?\b", re.I),
    ),
    (
        "meta-teaching phrase ('this is a teaching abstraction')",
        re.compile(r"\bthis\s+is\s+a\s+teaching\s+abstraction\b", re.I),
    ),
    (
        "placeholder phrase ('unconfirmed dimensions')",
        re.compile(r"\bunconfirmed\s+dimensions\b", re.I),
    ),
)


def find_meta_work_text(texts: Iterable[str]) -> list[str]:
    """Return descriptions of any meta-work/planning phrases found in *texts*."""
    hits: list[str] = []
    seen: set[str] = set()
    for block in texts:
        if not block:
            continue
        for label, pat in _META_WORK_PATTERNS:
            m = pat.search(block)
            if m and label not in seen:
                seen.add(label)
                hits.append(f"{label}: {m.group(0)!r}")
    return hits


_UNIT_SCALE: dict[str, float] = {
    "k": 1e3,
    "m": 1e6,
    "b": 1e9,
    "t": 1e12,
}

_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(\d+(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)([kKmMbBtT%×x]?)(?![A-Za-z0-9])"
)
_IGNORE_NUM_SPAN_RE = re.compile(
    r"\b(?:1080\s*[x×]\s*1920|1080|1920|[1-4][Dd]|O\(1\)|[A-Za-z]\s*[+-]\s*1)\b"
)
_NAME_TOKEN_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9_.-]*)\b")


def _strip_ignored_num_spans(text: str) -> str:
    return _IGNORE_NUM_SPAN_RE.sub(" ", text)


def _extract_numbers(text: str) -> list[tuple[str, float]]:
    cleaned = _strip_ignored_num_spans(text)
    out: list[tuple[str, float]] = []
    for raw, suffix in _NUMBER_RE.findall(cleaned):
        num_str = raw.replace(",", "")
        try:
            base_val = float(num_str)
        except ValueError:
            continue
        suf = suffix.lower()
        val = base_val * _UNIT_SCALE[suf] if suf in _UNIT_SCALE else base_val
        out.append((f"{raw}{suffix}", val))
    return out


def _collect_claim_numbers(claims: Sequence[ClaimProposal]) -> tuple[set[str], list[float]]:
    raw_strs: set[str] = set()
    vals: list[float] = []
    for c in claims:
        parts = [c.text, c.quote or ""]
        if c.calculation is not None:
            parts.append(c.calculation.expression)
            parts.extend(c.calculation.derived_from)
            for v in c.calculation.inputs.values():
                vals.append(float(v))
                raw_strs.add(str(v))
            vals.append(float(c.calculation.result))
            raw_strs.add(str(c.calculation.result))
        for raw, val in _extract_numbers(" ".join(parts)):
            raw_strs.add(raw.replace(",", "").casefold())
            vals.append(val)
            # Also register integer-million/billion rounded equivalents (e.g., 384,006,168 -> 384M)
            if val >= 1e9:
                vals.append(round(val / 1e9, 1) * 1e9)
                vals.append(float(round(val / 1e9)) * 1e9)
            elif val >= 1e6:
                vals.append(round(val / 1e6, 1) * 1e6)
                vals.append(float(round(val / 1e6)) * 1e6)
    return raw_strs, vals


def _number_in_claims(raw: str, val: float, claim_strs: set[str], claim_vals: list[float]) -> bool:
    norm = raw.replace(",", "").casefold()
    if norm in claim_strs:
        return True
    if raw.casefold().rstrip("%×x") in claim_strs:
        return True
    for cv in claim_vals:
        if math.isclose(val, cv, rel_tol=0.02, abs_tol=1e-6):
            return True
    return False


def _has_digit_or_inner_cap(tok: str) -> bool:
    """True when *tok* has any digit or an inner capital letter inside a sub-part."""
    for part in tok.split("-"):
        if not part:
            continue
        if any(ch.isdigit() for ch in part):
            return True
        if len(part) >= 2 and any(ch.isupper() for ch in part[1:]):
            return True
    return False


def _is_sentence_start(text: str, pos: int) -> bool:
    """True when *pos* starts a sentence, line, bullet, or colon/semicolon clause."""
    before = text[:pos]
    stripped = before.rstrip(" \t\"'([")
    if not stripped:
        return True
    if stripped.endswith(("\n", ".", "!", "?", ":", ";", "—", "–")):
        return True
    last_nl = before.rfind("\n")
    line_prefix = before[last_nl + 1 :].lstrip(" \t")
    if line_prefix in ("-", "*", "•"):
        return True
    return False


def _extract_suspicious_name_candidates(text: str, *, is_title: bool = False) -> list[str]:
    """Extract candidate names: digit, inner capital, or mid-sentence capitalisation."""
    names: list[str] = []
    seen: set[str] = set()
    for m in _NAME_TOKEN_RE.finditer(text):
        clean = m.group(1).strip(".,;:!?\"'()[]")
        if clean.endswith("'s"):
            clean = clean[:-2]
        if len(clean) < 2 or clean in seen:
            continue
        has_special = _has_digit_or_inner_cap(clean)
        mid_cap = (not is_title) and clean[0].isupper() and not _is_sentence_start(text, m.start())
        if has_special or mid_cap:
            seen.add(clean)
            names.append(clean)
    return names


def _collect_reference_tokens(texts: Iterable[str]) -> tuple[set[str], set[str]]:
    """Return (exact_tokens, lowercase_words) from claims, quotes, sources, and owner note."""
    exact: set[str] = set()
    lower_words: set[str] = set()
    for t in texts:
        if not t:
            continue
        for tok in re.findall(r"[A-Za-z0-9_.+-]+", t):
            clean = tok.strip(".,;:!?\"'()[]{}")
            if not clean:
                continue
            if clean.endswith("'s"):
                clean = clean[:-2]
            exact.add(clean)
            if clean.islower():
                lower_words.add(clean)
                if clean.endswith("s") and len(clean) > 3:
                    lower_words.add(clean[:-1])
            for sub in clean.split("-"):
                if not sub:
                    continue
                exact.add(sub)
                if sub.islower():
                    lower_words.add(sub)
                    if sub.endswith("s") and len(sub) > 3:
                        lower_words.add(sub[:-1])
                # Alpha family root (e.g. Qwen4 -> Qwen, DeepSeek-V4 -> DeepSeek)
                root_m = re.match(r"^([A-Za-z]{3,})\d", sub)
                if root_m:
                    exact.add(root_m.group(1))
    return exact, lower_words


def _proper_name_supported(name: str, exact_tokens: set[str], lower_words: set[str]) -> bool:
    if name in exact_tokens:
        return True
    low = name.casefold()
    if not _has_digit_or_inner_cap(name) and (
        low in lower_words or (low.endswith("s") and low[:-1] in lower_words)
    ):
        return True
    parts = [p for p in name.split("-") if p]
    if parts and all(
        p in exact_tokens
        or p.isdigit()
        or (not _has_digit_or_inner_cap(p) and p.casefold() in lower_words)
        for p in parts
    ):
        return True
    return False


def find_ungrounded_details(
    mental_object: MentalObjectSpec,
    treatments: Sequence[TreatmentSpec],
    claims: Sequence[ClaimProposal],
    evidence_texts: Iterable[str] = (),
    *,
    summary_reply: str | None = None,
) -> dict[str, list[str]]:
    """Check numbers against claims and suspicious names against claims/quotes/sources/note."""
    claim_texts: list[str] = []
    for c in claims:
        claim_texts.append(c.text)
        if c.quote:
            claim_texts.append(c.quote)
        if c.calculation is not None:
            claim_texts.extend(c.calculation.derived_from)
    claim_strs, claim_vals = _collect_claim_numbers(claims)
    exact_tokens, lower_words = _collect_reference_tokens(
        [*claim_texts, *(t for t in evidence_texts if t)]
    )

    title_texts: list[str] = []
    target_texts = [
        *([] if not summary_reply else [summary_reply]),
        mental_object.summary,
        mental_object.mechanism,
        mental_object.picture,
        *mental_object.maps_to,
        *mental_object.breaks_at,
        *mental_object.viewer_can_predict,
    ]
    for tr in treatments:
        title_texts.append(tr.title)
        target_texts.extend(
            [
                tr.mental_model,
                tr.spatial_representation,
                tr.what_moves_and_why,
                tr.where_it_breaks,
                tr.viewer_can_predict,
            ]
        )

    bad_numbers: list[str] = []
    bad_names: list[str] = []
    seen_num: set[str] = set()
    seen_name: set[str] = set()

    for block in title_texts:
        for raw, val in _extract_numbers(block):
            if not _number_in_claims(raw, val, claim_strs, claim_vals) and raw not in seen_num:
                seen_num.add(raw)
                bad_numbers.append(raw)
        for name in _extract_suspicious_name_candidates(block, is_title=True):
            if (
                not _proper_name_supported(name, exact_tokens, lower_words)
                and name not in seen_name
            ):
                seen_name.add(name)
                bad_names.append(name)

    for block in target_texts:
        for raw, val in _extract_numbers(block):
            if not _number_in_claims(raw, val, claim_strs, claim_vals) and raw not in seen_num:
                seen_num.add(raw)
                bad_numbers.append(raw)
        for name in _extract_suspicious_name_candidates(block, is_title=False):
            if (
                not _proper_name_supported(name, exact_tokens, lower_words)
                and name not in seen_name
            ):
                seen_name.add(name)
                bad_names.append(name)

    return {"numbers": bad_numbers, "proper_names": bad_names}


def find_ungrounded_claim_names(
    claims: Sequence[ClaimProposal], evidence_texts: Iterable[str]
) -> list[str]:
    """Return suspicious names in claim texts that do not appear in sources/notes/quotes."""
    ev_list = [t for t in evidence_texts if t]
    for c in claims:
        if c.quote:
            ev_list.append(c.quote)
    exact_tokens, lower_words = _collect_reference_tokens(ev_list)

    bad: list[str] = []
    seen: set[str] = set()
    for c in claims:
        for name in _extract_suspicious_name_candidates(c.text, is_title=False):
            if not _proper_name_supported(name, exact_tokens, lower_words) and name not in seen:
                seen.add(name)
                bad.append(name)
    return bad


_QUESTION_CLAUSE_SPLIT_RE = re.compile(
    r",\s+and\s+(?=(?:do|does|did|is|are|was|were|can|could|will|would|why|how|what|which|when|where|whether)\b)",
    re.I,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[?!])\s+|(?<!\d)\.(?!\d)\s+")
_DIRECTIVE_START_RE = re.compile(
    r"^(?:compare|check|explain|analyze|analyse|describe|show|find\s+out|see\s+how|look\s+at)\b",
    re.I,
)
_STYLE_PREF_RE = re.compile(
    r"\b(?:short\s+video|makes?\s+it\s+click|spec\s+sheet|separate\s+projects?|keep\s+those)\b",
    re.I,
)

#: Sentences expressing how the video should be made. These are wishes for the
#: production, kept word for word with the project; they are not questions.
_STYLE_WISH_RE = re.compile(
    r"\b(?:"
    r"spec\s+sheet"
    r"|makes?\s+it\s+click"
    r"|click\s+for\s+me"
    r"|short\s+video"
    r"|keep\s+(?:it|the\s+video)\s+short"
    r"|don'?t\s+just\s+read"
    r"|no\s+jargon"
    r"|without\s+jargon"
    r"|like\s+i\s*(?:am|m)?\s*new\b"
    r"|intuition\s+first"
    r")\b",
    re.I,
)


def extract_style_wishes(note: str) -> list[str]:
    """Return verbatim sentences of *note* that state how the video is made.

    Deterministic backstop for the triage model: style wishes such as "Don't
    just read me a spec sheet" or "make it click for me" must reach the
    script and scene prompts word for word, so they are stored as exact
    substrings of the note, never paraphrased.
    """
    cleaned = " ".join((note or "").split()).strip()
    if not cleaned:
        return []
    # Split on . ? ! keeping the terminator so each sentence stays verbatim.
    sentences: list[str] = []
    buf = ""
    for piece in re.split(r"([.?!]+)", cleaned):
        if not piece:
            continue
        buf += piece
        if re.fullmatch(r"[.?!]+", piece):
            sentences.append(buf.strip())
            buf = ""
    if buf.strip():
        sentences.append(buf.strip())
    wishes: list[str] = []
    seen: set[str] = set()
    for part in sentences:
        if not part or not _STYLE_WISH_RE.search(part):
            continue
        key = part.casefold()
        if key not in seen:
            seen.add(key)
            wishes.append(part)
    return wishes


_Q_SKIP_WORDS = frozenset(
    {
        "what",
        "when",
        "where",
        "which",
        "would",
        "could",
        "should",
        "there",
        "their",
        "these",
        "those",
        "about",
        "already",
        "actually",
        "really",
        "something",
        "someone",
        "anything",
        "everything",
        "compare",
        "same",
        "different",
        "differently",
        "explain",
        "check",
        "have",
        "with",
        "from",
        "that",
        "this",
        "they",
        "them",
        "want",
        "does",
        "doing",
        "into",
        "your",
        "both",
        "model",
        "models",
    }
)
_WHY_REASON_WORDS = (
    "because",
    "relieve",
    "free",
    "trade",
    "reduce",
    "lower",
    "save",
    "avoid",
    "instead",
    "offload",
    "benefit",
    "improve",
    "speed",
    "latency",
    "bandwidth",
    "memory",
    "reason",
    "allow",
    "enable",
    "capacity",
    "deepen",
    "reconstruct",
    "overhead",
    "cost",
    "help",
    "helps",
    "skip",
    "cache",
)


def extract_owner_questions(note: str) -> list[str]:
    """Extract distinct owner questions and technical asks from *note* as data."""
    cleaned = " ".join((note or "").split()).strip()
    if not cleaned:
        return []
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(cleaned) if s.strip()]
    questions: list[str] = []
    directives: list[str] = []
    seen: set[str] = set()

    def _add(target: list[str], item: str) -> None:
        key = item.casefold().rstrip("?.! ")
        if key and key not in seen:
            seen.add(key)
            target.append(item)

    for sent in sentences:
        if sent.endswith("?"):
            clauses = _QUESTION_CLAUSE_SPLIT_RE.split(sent)
            for idx, cl in enumerate(clauses):
                part = cl.strip()
                if not part:
                    continue
                if not part.endswith("?"):
                    part += "?"
                if idx == 0 and len(clauses) > 1:
                    # Drop leading filler like "Specifically," when splitting.
                    part = re.sub(r"^(?:specifically|also|and|so|like),?\s+", "", part, flags=re.I)
                _add(questions, part)
        elif not _STYLE_PREF_RE.search(sent) and (
            _DIRECTIVE_START_RE.search(sent) or " whether " in sent.lower()
        ):
            _add(directives, sent.rstrip(".") + ".")

    if questions:
        return questions + [d for d in directives if len(d.split()) >= 5]
    if directives:
        return directives
    return [cleaned]


def map_questions_to_claims(
    questions: Sequence[str], claims: Sequence[dict[str, Any]], *, context_text: str = ""
) -> list[dict[str, Any]]:
    """Map each owner question to the claims that answer it."""
    ctx_entities = {
        tok
        for tok in _extract_suspicious_name_candidates(context_text, is_title=False)
        if len(tok) >= 2
    }
    mapped: list[dict[str, Any]] = []
    for q in questions:
        q_low = q.lower()
        q_entities = {
            tok for tok in _extract_suspicious_name_candidates(q, is_title=False) if len(tok) >= 2
        }
        # If question asks "do both do it..." without naming both, inherit note's named entities.
        if not q_entities and any(w in q_low for w in ("both", "same", "differ", "compare")):
            q_entities = set(ctx_entities)
        q_keywords = {
            w
            for w in re.findall(r"[a-z0-9]{4,}", q_low)
            if w not in _Q_SKIP_WORDS and w.casefold() not in {e.casefold() for e in q_entities}
        }
        is_why = "why" in re.findall(r"[a-z]+", q_low)
        is_compare = any(
            w in re.findall(r"[a-z]+", q_low)
            for w in ("same", "differ", "differently", "compare", "both")
        )

        matched: list[dict[str, Any]] = []
        covered_entities: set[str] = set()
        for c in claims:
            blob = f"{c.get('text') or ''} {c.get('quote') or ''}"
            blob_low = blob.lower()
            ent_hits = {e for e in q_entities if e.casefold() in blob_low}
            kw_hits = {kw for kw in q_keywords if kw in blob_low}
            why_hit = is_why and any(rw in blob_low for rw in _WHY_REASON_WORDS)
            if ent_hits or kw_hits or why_hit:
                if q_entities and not ent_hits and not is_compare:
                    # Question names specific entity(ies); require at least one if non-comparative
                    if not kw_hits and not why_hit:
                        continue
                if kw_hits or why_hit or (is_compare and ent_hits) or (q_entities and ent_hits):
                    matched.append(c)
                    covered_entities.update(ent_hits)

        entities_ok = not q_entities or all(e in covered_entities for e in q_entities)
        why_ok = (not is_why) or any(
            any(
                rw in f"{c.get('text') or ''} {c.get('quote') or ''}".lower()
                for rw in _WHY_REASON_WORDS
            )
            for c in matched
        )
        answered = bool(matched) and entities_ok and why_ok
        mapped.append({"question": q, "claims": matched, "answered": answered})
    return mapped


_DEDUP_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "in",
        "on",
        "for",
        "to",
        "with",
        "using",
        "via",
        "from",
        "by",
        "how",
        "what",
        "is",
        "are",
        "do",
        "does",
        "into",
        "about",
    }
)


def _task_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {w for w in words if w not in _DEDUP_STOPWORDS and len(w) > 1}


def find_duplicate_plan_tasks(
    planned_tasks: Sequence[PlanTask],
    finished_tasks: Sequence[dict[str, Any]],
) -> list[tuple[int, PlanTask, dict[str, Any]]]:
    """Return (index, planned_task, matched_finished_task) for near-duplicate tasks."""
    matches: list[tuple[int, PlanTask, dict[str, Any]]] = []
    for idx, pt in enumerate(planned_tasks):
        p_title = " ".join(pt.title.lower().split())
        p_title_toks = _task_tokens(pt.title)
        p_all_toks = _task_tokens(f"{pt.title} {pt.goal}")
        for ft in finished_tasks:
            f_title = " ".join(str(ft.get("title") or "").lower().split())
            f_goal = str(ft.get("goal") or "")
            f_title_toks = _task_tokens(f_title)
            f_all_toks = _task_tokens(f"{f_title} {f_goal}")

            if p_title == f_title:
                matches.append((idx, pt, ft))
                break
            title_seq = difflib.SequenceMatcher(None, p_title, f_title).ratio()
            if title_seq >= 0.82:
                matches.append((idx, pt, ft))
                break
            if len(p_title_toks) >= 3 and len(f_title_toks) >= 3:
                t_union = len(p_title_toks | f_title_toks)
                t_inter = len(p_title_toks & f_title_toks)
                if t_union and (t_inter / t_union) >= 0.65:
                    matches.append((idx, pt, ft))
                    break
            if len(p_all_toks) >= 4 and len(f_all_toks) >= 4:
                a_union = len(p_all_toks | f_all_toks)
                a_inter = len(p_all_toks & f_all_toks)
                if a_union and (a_inter / a_union) >= 0.68:
                    matches.append((idx, pt, ft))
                    break
    return matches


_ZERO_INDEX_RE = re.compile(
    r"\b(?:layers|blocks|h)\.\d+\b|\b(?:zero|0)[-\s]?indexed\b|\bcount(?:s|ed|ing)?\s+from\s+(?:zero|0)\b",
    re.I,
)
_ONE_INDEX_RE = re.compile(
    r"\b(?:one|1)[-\s]?indexed\b|\bcount(?:s|ed|ing)?\s+from\s+(?:one|1)\b",
    re.I,
)
_PROSE_LAYER_RE = re.compile(r"\blayer\s+\d+\b|\b\d+(?:st|nd|rd|th)\s+layer\b", re.I)
_INDEX_CLARIFIED_RE = re.compile(
    r"\b(?:0|zero|1|one)[-\s]?(?:indexed|based)\b"
    r"|\bcount(?:s|ed|ing)?\s+from\s+(?:0|zero|1|one)\b"
    r"|\bstarting\s+(?:at|from)\s+(?:0|zero|1|one)\b",
    re.I,
)


def find_mixed_indexing_without_clarification(
    claims: Sequence[ClaimProposal],
    output_texts: Iterable[str],
    source_texts: Iterable[str] = (),
) -> list[str]:
    """Flag when claims/sources mix 0-based and 1-based numbering without explaining it."""
    claim_blob = " ".join(f"{c.text} {c.quote or ''}" for c in claims)
    src_blob = " ".join(t for t in source_texts if t)
    evidence_blob = f"{claim_blob} {src_blob}"
    has_zero = bool(_ZERO_INDEX_RE.search(evidence_blob))
    has_one = bool(_ONE_INDEX_RE.search(evidence_blob)) or (
        bool(re.search(r"\b(?:layers|blocks|h)\.\d+\b", evidence_blob))
        and bool(_PROSE_LAYER_RE.search(claim_blob))
    )
    if not (has_zero and has_one):
        return []
    out_blob = " ".join(t for t in output_texts if t)
    if _INDEX_CLARIFIED_RE.search(out_blob):
        return []
    return [
        "Sources use both 0-based numbering (e.g. weight keys 'layers.1' or zero-indexed IDs) "
        "and 1-based numbering (e.g. 'layer 2' in prose/configs); explicitly state which basis "
        "each uses and compare positions on one common numbering basis."
    ]


_REL_STOPWORDS = frozenset(
    {
        *_DEDUP_STOPWORDS,
        *_Q_SKIP_WORDS,
        "when",
        "only",
        "faster",
        "slower",
        "same",
        "way",
        "like",
        "just",
        "already",
        "want",
        "make",
        "click",
        "short",
        "video",
        "read",
        "spec",
        "sheet",
        "much",
        "many",
        "more",
        "less",
        "some",
        "such",
        "than",
        "then",
        "also",
        "into",
        "each",
        "every",
        "both",
        "between",
    }
)


def _question_focus_tokens(owner_questions: Sequence[str], note_text: str) -> set[str]:
    joined = " ".join(owner_questions) if owner_questions else note_text
    toks = set(re.findall(r"[a-z0-9][a-z0-9_.-]{1,}", joined.lower()))
    return {t for t in toks if len(t) >= 3 and t not in _REL_STOPWORDS}


def score_claim_for_questions(
    claim_text: str,
    quote: str | None,
    owner_questions: Sequence[str],
    note_text: str,
    *,
    term_doc_freq: dict[str, int] | None = None,
    total_docs: int = 1,
) -> tuple[float, bool]:
    """Return (relevance_score, is_direct) measuring how directly a claim answers questions."""
    blob = f"{claim_text} {quote or ''}".lower()
    blob_toks = set(re.findall(r"[a-z0-9][a-z0-9_.-]{1,}", blob))
    focus_toks = _question_focus_tokens(owner_questions, note_text)

    q_matches = map_questions_to_claims(
        owner_questions,
        [{"text": claim_text, "quote": quote or ""}],
        context_text=note_text,
    )
    answered_count = sum(1 for item in q_matches if item["answered"])
    matched_q_count = sum(1 for item in q_matches if item["claims"])

    overlap = focus_toks & blob_toks
    weighted_overlap = 0.0
    for tok in overlap:
        df = (term_doc_freq or {}).get(tok, 1)
        # Rarer question terms across candidates carry higher signal than ubiquitous nouns.
        idf = math.log(1.0 + max(1, total_docs) / max(1, df))
        weighted_overlap += idf

    has_causal = any(rw in blob for rw in _WHY_REASON_WORDS)
    has_mech = any(
        kw in blob
        for kw in (
            "because",
            "instead",
            "compare",
            "differ",
            "unlike",
            "whereas",
            "faster",
            "slower",
            "step",
        )
    )
    score = (
        answered_count * 3.0
        + matched_q_count * 1.5
        + weighted_overlap * 1.4
        + (1.2 if has_causal else 0.0)
        + (1.0 if has_mech else 0.0)
    )
    is_direct = bool(
        answered_count > 0
        or (len(overlap) >= 2 and (has_causal or has_mech or weighted_overlap >= 1.8))
    )
    return score, is_direct


def strip_owner_note_echo(reply: str, owner_note: str) -> str:
    """Remove sentences in *reply* copied verbatim from *owner_note* (prompt echo guard)."""
    reply_clean = " ".join((reply or "").split()).strip()
    note_clean = " ".join((owner_note or "").split()).strip()
    if not reply_clean or not note_clean:
        return reply_clean
    note_low = note_clean.casefold()
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", reply_clean) if s.strip()]
    kept = [s for s in sentences if not (len(s) >= 15 and s.casefold().rstrip(".!?") in note_low)]
    return " ".join(kept).strip() or reply_clean


def rank_candidate_claims(
    candidates: Sequence[dict[str, Any]],
    owner_questions: Sequence[str],
    note_text: str,
    *,
    limit: int = 24,
) -> list[dict[str, Any]]:
    """Order candidate claims by question helpfulness and cap background-only entries at <=1/3."""
    if not candidates:
        return []
    doc_freq: dict[str, int] = {}
    for c in candidates:
        toks = set(
            re.findall(
                r"[a-z0-9][a-z0-9_.-]{1,}",
                f"{c.get('text') or ''} {c.get('quote') or ''}".lower(),
            )
        )
        for tok in toks:
            doc_freq[tok] = doc_freq.get(tok, 0) + 1

    scored: list[tuple[tuple[int, int, float], bool, dict[str, Any]]] = []
    for cand in candidates:
        ver_tier = 2 if cand.get("quote_verified") else (1 if cand.get("calc_verified") else 0)
        rel_score, is_direct = score_claim_for_questions(
            str(cand.get("text") or ""),
            cand.get("quote"),
            owner_questions,
            note_text,
            term_doc_freq=doc_freq,
            total_docs=len(candidates),
        )
        scored.append(((ver_tier, 1 if is_direct else 0, rel_score), is_direct, dict(cand)))

    scored.sort(key=lambda item: item[0], reverse=True)
    direct = [item[2] for item in scored if item[1]]
    background = [item[2] for item in scored if not item[1]]
    if not direct:
        return background[:limit]

    # Keep background <= 1/3 of selected claims whenever direct claims can fill the rest.
    max_bg = min(len(background), limit // 3)
    picked_direct = direct[: limit - max_bg]
    allowed_bg = min(max_bg, len(picked_direct) // 2) if picked_direct else 0
    picked_bg = background[:allowed_bg]
    out = picked_direct + picked_bg
    if len(out) < min(limit, len(candidates)):
        remaining_direct = direct[len(picked_direct) : limit - len(out)]
        out.extend(remaining_direct)
    return out[:limit]


def enforce_claim_ranking_and_background_cap(
    claims: Sequence[ClaimProposal],
    assessments: Sequence[dict[str, Any]] | None,
    owner_questions: Sequence[str],
    note_text: str,
    statement_entries: Sequence[dict[str, Any]] | None = None,
) -> tuple[list[ClaimProposal], dict[str, str], dict[str, Any]]:
    """Sort claims by helpfulness to owner questions and keep background <= 1/3."""
    if not claims:
        return [], {}, {"background_count": 0, "total": 0, "dropped_ids": []}

    assess_by_id = {
        str(a.get("claim_id") or "").strip(): a
        for a in (assessments or [])
        if str(a.get("claim_id") or "").strip()
    }
    cited_counts: dict[str, int] = {}
    for st in statement_entries or []:
        if not st.get("is_factual", True):
            continue
        for cid in st.get("claim_ids") or []:
            cited_counts[cid] = cited_counts.get(cid, 0) + 1

    doc_freq: dict[str, int] = {}
    for c in claims:
        toks = set(
            re.findall(
                r"[a-z0-9][a-z0-9_.-]{1,}",
                f"{c.text} {c.quote or ''}".lower(),
            )
        )
        for tok in toks:
            doc_freq[tok] = doc_freq.get(tok, 0) + 1

    items: list[dict[str, Any]] = []
    for idx, c in enumerate(claims, start=1):
        old_id = f"C{idx}"
        a = assess_by_id.get(old_id)
        rel_score, heuristic_direct = score_claim_for_questions(
            c.text,
            c.quote,
            owner_questions,
            note_text,
            term_doc_freq=doc_freq,
            total_docs=len(claims),
        )
        if a is not None:
            is_bg = str(a.get("role") or "direct").lower() == "background"
            rank_key = (
                1 if is_bg else 0,
                int(a.get("helpfulness_rank") or (1000 + idx)),
                -rel_score,
                idx,
            )
        else:
            is_bg = not heuristic_direct
            rank_key = (1 if is_bg else 0, -rel_score, idx)
        items.append(
            {
                "old_id": old_id,
                "claim": c,
                "is_bg": is_bg,
                "rank_key": rank_key,
                "cited": cited_counts.get(old_id, 0),
            }
        )

    items.sort(key=lambda it: it["rank_key"])
    direct_items = [it for it in items if not it["is_bg"]]
    bg_items = [it for it in items if it["is_bg"]]

    dropped_ids: list[str] = []
    if direct_items:
        # Keep background <= 1/3 of total claims (bg <= total // 3 <=> 2*bg <= direct).
        max_bg = len(direct_items) // 2
        if len(bg_items) > max_bg:
            # Prefer keeping background claims actually cited by kept statements if room remains.
            bg_keep_order = sorted(
                bg_items,
                key=lambda it: (0 if it["cited"] > 0 else 1, it["rank_key"]),
            )
            kept_bg = bg_keep_order[:max_bg]
            kept_bg_ids = {it["old_id"] for it in kept_bg}
            dropped_ids = [it["old_id"] for it in bg_items if it["old_id"] not in kept_bg_ids]
            bg_items = [it for it in bg_items if it["old_id"] in kept_bg_ids]

    final_items = direct_items + bg_items
    id_map: dict[str, str] = {}
    final_claims: list[ClaimProposal] = []
    for new_idx, it in enumerate(final_items, start=1):
        new_id = f"C{new_idx}"
        id_map[it["old_id"]] = new_id
        final_claims.append(it["claim"])

    return (
        final_claims,
        id_map,
        {
            "background_count": len(bg_items),
            "direct_count": len(direct_items),
            "total": len(final_claims),
            "dropped_ids": dropped_ids,
        },
    )


def validate_statement_claim_mapping(
    statements: Sequence[dict[str, Any]],
    valid_claim_ids: set[str],
    verified_claim_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Validate claim IDs cited for each statement and return unbacked factual statements."""
    normalized: list[dict[str, Any]] = []
    unbacked: list[dict[str, Any]] = []
    invalid_ids_seen: list[str] = []
    ver_set = verified_claim_ids if verified_claim_ids is not None else valid_claim_ids

    for raw in statements:
        raw_ids = [str(cid).strip() for cid in (raw.get("claim_ids") or []) if str(cid).strip()]
        existing_ids = [cid for cid in raw_ids if cid in valid_claim_ids]
        missing_ids = [cid for cid in raw_ids if cid not in valid_claim_ids]
        invalid_ids_seen.extend(missing_ids)
        is_factual = bool(raw.get("is_factual", True))
        is_assumption = bool(raw.get("is_explicit_assumption", False))
        supported = bool(raw.get("supported", True)) and bool(existing_ids)
        has_verified = any(cid in ver_set for cid in existing_ids)
        ok = (not is_factual) or is_assumption or (supported and has_verified)
        entry = {
            "section": str(raw.get("section") or ""),
            "field": str(raw.get("field") or ""),
            "statement": str(raw.get("statement") or "").strip(),
            "is_factual": is_factual,
            "claim_ids": existing_ids,
            "invalid_claim_ids": missing_ids,
            "supported": supported,
            "is_explicit_assumption": is_assumption,
            "ok": ok,
            "reason": str(raw.get("reason") or ""),
            "removed": False,
        }
        normalized.append(entry)
        if not ok and entry["statement"]:
            unbacked.append(entry)

    return {
        "entries": normalized,
        "unbacked": unbacked,
        "invalid_ids": list(dict.fromkeys(invalid_ids_seen)),
    }


def _remove_statement_from_text(text_val: str, target_stmt: str) -> tuple[str, bool]:
    """Remove *target_stmt* (exact or closest high-overlap sentence) from *text_val*."""
    if not text_val or not target_stmt:
        return text_val, False
    t_clean = " ".join(target_stmt.split()).strip()
    if t_clean and t_clean in text_val:
        updated = re.sub(r"\s{2,}", " ", text_val.replace(t_clean, " ")).strip(" ;,")
        updated = re.sub(r"(?:,\s*(?:and|or)|\s+(?:and|or))$", "", updated, flags=re.I).strip(" ;,")
        return updated, True

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\s*;\s*", text_val) if s.strip()]
    if not sentences:
        return text_val, False
    t_toks = set(re.findall(r"[a-z0-9_.-]{3,}", t_clean.lower()))
    if not t_toks:
        return text_val, False
    best_idx = -1
    best_score = 0.0
    for idx, sent in enumerate(sentences):
        s_toks = set(re.findall(r"[a-z0-9_.-]{3,}", sent.lower()))
        if not s_toks:
            continue
        inter = len(t_toks & s_toks)
        score = inter / max(1, min(len(t_toks), len(s_toks)))
        if score > best_score:
            best_score = score
            best_idx = idx
    if best_idx >= 0 and best_score >= 0.65:
        kept = [s for i, s in enumerate(sentences) if i != best_idx]
        return " ".join(kept).strip(), True
    return text_val, False


def remove_unbacked_statements(
    brief: Any,
    treatments: list[TreatmentSpec],
    unbacked_entries: Sequence[dict[str, Any]],
    fallback_claims: Sequence[ClaimProposal] = (),
) -> tuple[Any, list[TreatmentSpec], list[str]]:
    """Deterministically strip remaining unbacked factual statements after one repair."""
    removed_log: list[str] = []
    fallback_text = (
        fallback_claims[0].text
        if fallback_claims
        else "Details are restricted to the verified claims."
    )
    mo = brief.mental_object
    new_treatments = list(treatments)

    for entry in unbacked_entries:
        sec = str(entry.get("section") or "")
        fld = str(entry.get("field") or "")
        stmt = str(entry.get("statement") or "").strip()
        if not stmt:
            continue
        did_remove = False
        if sec == "message":
            updated, did_remove = _remove_statement_from_text(brief.summary_reply, stmt)
            if did_remove:
                brief.summary_reply = updated or plain_style(fallback_text, max_len=300)
        elif sec == "mental_object":
            for fname in (
                [fld]
                if fld in ("summary", "mechanism", "picture")
                else ["summary", "mechanism", "picture"]
            ):
                val = getattr(mo, fname, "")
                updated, hit = _remove_statement_from_text(val, stmt)
                if hit:
                    setattr(mo, fname, updated or fallback_text)
                    did_remove = True
                    break
            if not did_remove:
                for lname in (
                    [fld]
                    if fld in ("maps_to", "breaks_at", "viewer_can_predict")
                    else ["maps_to", "breaks_at", "viewer_can_predict"]
                ):
                    items = list(getattr(mo, lname, []))
                    new_items: list[str] = []
                    for item in items:
                        updated, hit = _remove_statement_from_text(item, stmt)
                        if hit:
                            did_remove = True
                            if updated:
                                new_items.append(updated)
                        else:
                            new_items.append(item)
                    if did_remove:
                        setattr(mo, lname, new_items or [fallback_text])
                        break
        elif sec.startswith("treatment_"):
            try:
                t_idx = int(sec.removeprefix("treatment_")) - 1
            except ValueError:
                t_idx = -1
            if 0 <= t_idx < len(new_treatments):
                tr = new_treatments[t_idx]
                fields_to_try = (
                    [fld]
                    if fld
                    in (
                        "title",
                        "mental_model",
                        "spatial_representation",
                        "what_moves_and_why",
                        "where_it_breaks",
                        "viewer_can_predict",
                    )
                    else [
                        "mental_model",
                        "spatial_representation",
                        "what_moves_and_why",
                        "where_it_breaks",
                        "viewer_can_predict",
                    ]
                )
                for fname in fields_to_try:
                    val = getattr(tr, fname, "")
                    updated, hit = _remove_statement_from_text(val, stmt)
                    if hit:
                        setattr(tr, fname, updated or fallback_text)
                        did_remove = True
                        break
        if did_remove:
            entry["removed"] = True
            removed_log.append(f"[{sec}] {stmt}")

    return brief, new_treatments, removed_log
