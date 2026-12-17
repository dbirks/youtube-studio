"""Server-side policy checks: capabilities, depth, plan bounds, quotes, math, style."""

from __future__ import annotations

import ast
import operator
import re
from collections.abc import Iterable, Sequence
from typing import Any

from studio.director.config import RuntimeModels
from studio.director.schemas import CalculationSpec, PlanTask, TriageItem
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
