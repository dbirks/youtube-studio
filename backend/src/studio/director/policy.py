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


def resolve_task_model(task: PlanTask, models_cfg: RuntimeModels) -> str:
    """Choose image/director model when images are needed, otherwise task model."""
    if task.needs_images:
        return models_cfg.image_model
    lowered = f"{task.title} {task.goal} {task.expected_artifact}".lower()
    if any(
        tok in lowered for tok in ("image", "diagram screenshot", "visual inspection", "vision")
    ):
        if task.model == models_cfg.image_model:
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


_GENERIC_ACRONYMS: frozenset[str] = frozenset(
    {
        "CPU",
        "GPU",
        "RAM",
        "VRAM",
        "HBM",
        "SSD",
        "DRAM",
        "SRAM",
        "PCIE",
        "NVLINK",
        "RDMA",
        "UVA",
        "LLM",
        "LLMS",
        "MOE",
        "FFN",
        "MLP",
        "KV",
        "FLOP",
        "FLOPS",
        "ITL",
        "TTFT",
        "TPP",
        "IO",
        "OS",
        "API",
        "URL",
        "JSON",
        "HTML",
        "PDF",
        "BF16",
        "FP16",
        "FP8",
        "FP4",
        "INT8",
        "INT4",
        "UINT4",
        "W8A8",
        "E4M3",
        "E8M0",
        "ID",
        "IDS",
        "RMSNORM",
        "LAYERNORM",
        "SILU",
        "GELU",
        "NFKC",
        "ROPE",
        "MLA",
        "GQA",
        "MHA",
        "MTP",
        "SXM",
        "TP",
        "DP",
        "PP",
        "OOM",
        "O",
        "1D",
        "2D",
        "3D",
        "4D",
        "VS",
    }
)

_COMMON_CAPITALIZED_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "this",
        "that",
        "these",
        "those",
        "each",
        "every",
        "both",
        "all",
        "some",
        "many",
        "most",
        "no",
        "one",
        "two",
        "three",
        "four",
        "five",
        "first",
        "second",
        "third",
        "when",
        "which",
        "who",
        "whom",
        "whose",
        "how",
        "what",
        "where",
        "while",
        "if",
        "as",
        "in",
        "on",
        "at",
        "by",
        "for",
        "from",
        "with",
        "without",
        "during",
        "before",
        "after",
        "between",
        "across",
        "through",
        "into",
        "only",
        "even",
        "here",
        "there",
        "unlike",
        "instead",
        "however",
        "therefore",
        "because",
        "since",
        "given",
        "once",
        "until",
        "works",
        "breaks",
        "moves",
        "shows",
        "adds",
        "reads",
        "predict",
        "assumes",
        "ensures",
        "means",
        "lets",
        "makes",
        "allows",
        "forces",
        "requires",
        "avoids",
        "prevents",
        "reduces",
        "increases",
        "improves",
        "degrades",
        "why",
        "large",
        "small",
        "early",
        "late",
        "fixed",
        "static",
        "dynamic",
        "direct",
        "hashed",
        "shared",
        "split",
        "vertical",
        "horizontal",
        "single",
        "double",
        "primary",
        "official",
        "selected",
        "retrieved",
        "quantized",
        "uncalibrated",
        "long",
        "short",
        "full",
        "total",
        "capacity",
        "memory",
        "host",
        "device",
        "compute",
        "lookups",
        "lookup",
        "tokens",
        "token",
        "layers",
        "layer",
        "models",
        "model",
        "tables",
        "table",
        "rows",
        "row",
        "columns",
        "column",
        "gates",
        "gate",
        "heads",
        "head",
        "dimensions",
        "dimension",
        "placement",
        "routing",
        "offload",
        "prefetch",
        "prefetching",
        "architecture",
        "mental",
        "viewer",
        "compare",
        "separating",
        "doubling",
        "switching",
        "changing",
        "moving",
        "shifting",
        "keeping",
        "taking",
        "using",
        "assuming",
        "leaving",
        "blank",
        "do",
        "does",
        "are",
        "is",
        "can",
        "will",
        "may",
        "must",
        "not",
        "stack",
        "side",
        "context",
        "stream",
        "residual",
        "attention",
        "embedding",
        "embeddings",
        "input",
        "output",
        "cache",
        "decode",
        "prefill",
        "band",
        "bands",
        "grid",
        "pipe",
        "pipes",
        "rail",
        "strip",
        "map",
        "pool",
        "slice",
        "slices",
        "value",
        "values",
        "key",
        "keys",
        "index",
        "hash",
        "hashes",
        "hashing",
        "byte",
        "bytes",
        "width",
        "depth",
        "mass",
        "block",
        "blocks",
        "cell",
        "cells",
        "unit",
        "units",
        "frame",
        "frames",
        "page",
        "panel",
        "panels",
        "zone",
        "zones",
        "line",
        "lines",
        "step",
        "steps",
        "rate",
        "cost",
        "ratio",
        "scale",
        "scales",
        "scaling",
        "time",
        "latency",
        "bandwidth",
        "traffic",
        "footprint",
        "throughput",
        "accuracy",
        "collision",
        "collisions",
        "window",
        "windows",
        "weight",
        "weights",
        "parameter",
        "parameters",
        "activation",
        "backbone",
        "training",
        "inference",
        "hardware",
        "other",
        "more",
        "less",
        "same",
        "different",
        "separate",
        "later",
        "earlier",
        "higher",
        "lower",
        "bigger",
        "smaller",
        "narrow",
        "wide",
        "tall",
        "top",
        "bottom",
        "left",
        "right",
        "below",
        "above",
        "under",
        "over",
        "around",
        "within",
        "plus",
        "minus",
        "times",
        "per",
        "via",
        "then",
        "so",
        "or",
        "and",
        "but",
        "yet",
        "also",
        "still",
        "just",
        "already",
        "never",
        "always",
        "often",
        "sometimes",
        "usually",
        "typically",
        "roughly",
        "nearly",
        "about",
        "exact",
        "normal",
        "standard",
        "classic",
        "modern",
        "new",
        "old",
        "real",
        "true",
        "false",
        "clear",
        "good",
        "bad",
        "best",
        "worst",
        "next",
        "last",
        "final",
        "initial",
        "main",
        "core",
        "base",
        "raw",
        "synchronous",
        "asynchronous",
        "deterministic",
        "conditional",
        "local",
        "global",
        "external",
        "internal",
        "accelerator",
        "storage",
        "warehouse",
        "conveyor",
        "shelf",
        "shelves",
        "rung",
        "rungs",
        "ladder",
        "reservoir",
        "lattice",
        "valve",
        "valves",
        "tape",
        "ribbon",
        "tree",
        "balance",
        "diagram",
        "figure",
        "picture",
        "summary",
        "mechanism",
        "fails",
        "stops",
        "starts",
        "grows",
        "shrinks",
        "drops",
        "rises",
        "crosses",
        "holds",
        "keeps",
        "pulls",
        "feeds",
        "enters",
        "exits",
        "stays",
        "runs",
        "matters",
        "depends",
        "ignores",
        "hides",
        "omits",
        "replaces",
        "matches",
        "differs",
    }
)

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
_PROPER_TOKEN_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9_.]*(?:-[A-Za-z0-9_.]+)*|vLLM|llama\.cpp|arXiv|py[A-Z]\w*)\b"
)
_MID_SENTENCE_CAP_RE = re.compile(r"(?<=[a-z,)]\s)([A-Z][A-Za-z0-9_.-]*)\b")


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


def _is_mixed_or_tagged_proper(tok: str) -> bool:
    """True for CamelCase, brand-dot, or digit-containing model/system tokens."""
    if tok.upper() in _GENERIC_ACRONYMS:
        return False
    if tok in ("vLLM", "llama.cpp", "arXiv"):
        return True
    for part in tok.split("-"):
        if not part or part.upper() in _GENERIC_ACRONYMS:
            continue
        has_digit = any(ch.isdigit() for ch in part)
        has_internal_cap = any(ch.isupper() for ch in part[1:])
        has_lower = any(ch.islower() for ch in part)
        if has_digit and any(ch.isalpha() for ch in part):
            return True
        if has_internal_cap and has_lower:
            return True
        if "." in part and any(ch.isalpha() for ch in part):
            return True
    return False


_PLAIN_ENGLISH_SUFFIXES = (
    "ing",
    "ed",
    "ly",
    "tion",
    "sion",
    "ment",
    "ness",
    "ity",
    "able",
    "ible",
    "ful",
    "less",
    "ous",
    "ive",
    "um",
    "line",
)


def _extract_proper_names(
    text: str, lowercase_vocab: set[str], *, is_title: bool = False
) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    mid_caps = set(_MID_SENTENCE_CAP_RE.findall(text))
    for tok in _PROPER_TOKEN_RE.findall(text):
        clean = tok.strip(".,;:!?\"'()[]")
        if not clean or clean in seen or len(clean) < 2:
            continue
        if clean.upper() in _GENERIC_ACRONYMS:
            continue
        if clean.endswith("'s"):
            clean = clean[:-2]
        if clean.lower() in {"n-gram", "n-grams", "k-gram", "k-grams"}:
            continue
        if _is_mixed_or_tagged_proper(clean):
            seen.add(clean)
            names.append(clean)
            continue
        # Ordinary English hyphenated compounds like "Side-channel", "Layer-indexed", "Per-Layer".
        if re.match(r"^[A-Z][a-z]+-[a-z]+$", clean):
            continue
        if "-" in clean and all(
            p.casefold() in _COMMON_CAPITALIZED_WORDS or p.casefold() in lowercase_vocab
            for p in clean.split("-")
            if p
        ):
            continue
        if is_title:
            continue
        low = clean.casefold()
        if clean in mid_caps:
            if low not in _COMMON_CAPITALIZED_WORDS and low not in lowercase_vocab:
                seen.add(clean)
                names.append(clean)
        elif (
            len(clean) >= 3
            and low not in _COMMON_CAPITALIZED_WORDS
            and low not in lowercase_vocab
            and not low.endswith(_PLAIN_ENGLISH_SUFFIXES)
        ):
            seen.add(clean)
            names.append(clean)
    return names


def _collect_reference_tokens(texts: Iterable[str]) -> set[str]:
    tokens: set[str] = set()
    for t in texts:
        if not t:
            continue
        for tok in re.findall(r"[A-Za-z0-9_.+-]+", t):
            clean = tok.strip(".,;:!?\"'()[]{}")
            if not clean:
                continue
            if clean.endswith("'s"):
                clean = clean[:-2]
            tokens.add(clean)
            for sub in clean.split("-"):
                if sub:
                    tokens.add(sub)
                    # Alpha family root (e.g. Qwen4 -> Qwen, DeepSeek-V4 -> DeepSeek)
                    m = re.match(r"^([A-Za-z]{3,})\d", sub)
                    if m:
                        tokens.add(m.group(1))
    return tokens


def _proper_name_supported(name: str, ref_tokens: set[str]) -> bool:
    if name in ref_tokens:
        return True
    parts = [p for p in name.split("-") if p and p.upper() not in _GENERIC_ACRONYMS]
    if parts and all(p in ref_tokens or p.rstrip("s") in ref_tokens or p.isdigit() for p in parts):
        return True
    return False


def find_ungrounded_details(
    mental_object: MentalObjectSpec,
    treatments: Sequence[TreatmentSpec],
    claims: Sequence[ClaimProposal],
) -> dict[str, list[str]]:
    """Check every number and proper name in mental_object and treatments against claims."""
    claim_texts: list[str] = []
    for c in claims:
        claim_texts.append(c.text)
        if c.quote:
            claim_texts.append(c.quote)
        if c.calculation is not None:
            claim_texts.extend(c.calculation.derived_from)
    claim_strs, claim_vals = _collect_claim_numbers(claims)
    ref_tokens = _collect_reference_tokens(claim_texts)

    title_texts: list[str] = []
    target_texts = [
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

    combined_all = "\n".join(claim_texts + title_texts + target_texts)
    lowercase_vocab = {w for w in re.findall(r"\b[a-z][a-z0-9_-]{2,}\b", combined_all)}

    bad_numbers: list[str] = []
    bad_names: list[str] = []
    seen_num: set[str] = set()
    seen_name: set[str] = set()

    for block in title_texts:
        for raw, val in _extract_numbers(block):
            if not _number_in_claims(raw, val, claim_strs, claim_vals) and raw not in seen_num:
                seen_num.add(raw)
                bad_numbers.append(raw)
        for name in _extract_proper_names(block, lowercase_vocab, is_title=True):
            if not _proper_name_supported(name, ref_tokens) and name not in seen_name:
                seen_name.add(name)
                bad_names.append(name)

    for block in target_texts:
        for raw, val in _extract_numbers(block):
            if not _number_in_claims(raw, val, claim_strs, claim_vals) and raw not in seen_num:
                seen_num.add(raw)
                bad_numbers.append(raw)
        for name in _extract_proper_names(block, lowercase_vocab):
            if not _proper_name_supported(name, ref_tokens) and name not in seen_name:
                seen_name.add(name)
                bad_names.append(name)

    return {"numbers": bad_numbers, "proper_names": bad_names}


def find_ungrounded_claim_names(
    claims: Sequence[ClaimProposal], evidence_texts: Iterable[str]
) -> list[str]:
    """Return proper names in claim texts that do not appear in fetched sources/notes/quotes."""
    ev_list = [t for t in evidence_texts if t]
    for c in claims:
        if c.quote:
            ev_list.append(c.quote)
    ref_tokens = _collect_reference_tokens(ev_list)
    combined = "\n".join(ev_list + [c.text for c in claims])
    lowercase_vocab = {w for w in re.findall(r"\b[a-z][a-z0-9_-]{2,}\b", combined)}

    bad: list[str] = []
    seen: set[str] = set()
    for c in claims:
        for name in _extract_proper_names(c.text, lowercase_vocab):
            if not _proper_name_supported(name, ref_tokens) and name not in seen:
                seen.add(name)
                bad.append(name)
    return bad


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
