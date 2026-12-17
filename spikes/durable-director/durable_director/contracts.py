"""Typed delegation contract and server-side capability registry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field, field_validator


@dataclass(frozen=True)
class Capability:
    id: str
    description: str


CAPABILITY_REGISTRY: dict[str, Capability] = {
    "research.web_read": Capability("research.web_read", "Read retrieved sources"),
    "research.extract": Capability("research.extract", "Extract claims with provenance"),
    "visual.plan": Capability("visual.plan", "Plan a visual explanation"),
    "visual.render_prompt": Capability("visual.render_prompt", "Author a deterministic render prompt"),
    "counterexample.construct": Capability("counterexample.construct", "Construct a boundary case"),
    "counterexample.validate": Capability("counterexample.validate", "Validate the counterexample"),
    "artifact.write": Capability("artifact.write", "Write a scoped artifact"),
    "owner.ask": Capability("owner.ask", "Ask the owner a question"),
    "publish.youtube": Capability("publish.youtube", "Publish to YouTube (owner approval only)"),
    "admin.configure": Capability("admin.configure", "Change server configuration"),
}

PARENT_CAPABILITIES: frozenset[str] = frozenset(
    {
        "research.web_read",
        "research.extract",
        "visual.plan",
        "visual.render_prompt",
        "counterexample.construct",
        "counterexample.validate",
        "artifact.write",
        "owner.ask",
    }
)


class GrantRefused(ValueError):
    """Raised when child capabilities are unknown or exceed the parent grant."""

    def __init__(self, reason: Literal["unknown", "excess"], capability: str, detail: str):
        self.reason = reason
        self.capability = capability
        super().__init__(detail)


def authorize_grants(parent: frozenset[str] | set[str], requested: list[str]) -> None:
    """Check unknown capabilities first, then verify requested ⊆ parent."""
    parent_set = frozenset(parent)
    for cap in requested:
        if cap not in CAPABILITY_REGISTRY:
            raise GrantRefused(
                "unknown", cap, f"capability {cap!r} is not in the server registry"
            )
    excess = [cap for cap in requested if cap not in parent_set]
    if excess:
        raise GrantRefused(
            "excess",
            excess[0],
            f"capability {excess[0]!r} is not granted to the parent "
            f"(parent has {sorted(parent_set)})",
        )


def authorize_depth(depth: int, max_depth: int) -> None:
    """Server-side depth check: top level is depth 0, children depth 1, etc."""
    if depth > max_depth:
        raise ValueError(f"depth {depth} exceeds max_depth {max_depth}")


class ChildTaskSpec(BaseModel):
    """What the director's fake model invents at runtime."""

    task_id: str = Field(min_length=1)
    kind: Literal["research", "visual", "counterexample"]
    goal: str = Field(min_length=1)
    capabilities: list[str] = Field(min_length=1)
    deadline_ms: int = Field(gt=0)
    expected_artifact: str = Field(min_length=1)
    slow: bool = False

    @field_validator("task_id")
    @classmethod
    def task_id_safe(cls, value: str) -> str:
        if not all(c.isalnum() or c in "-_" for c in value):
            raise ValueError("task_id must be alnum/-/_")
        return value


class DirectorPlan(BaseModel):
    tasks: list[ChildTaskSpec] = Field(min_length=1, max_length=5)


class ChildArtifact(BaseModel):
    task_id: str
    kind: Literal["research", "visual", "counterexample"]
    artifact_kind: str
    claim: str
    content: str
    capability_calls: list[str]


def default_plan(run_id: str) -> DirectorPlan:
    """Deterministic fake-model plan: exactly three unlike tasks with distinct grants."""
    return DirectorPlan(
        tasks=[
            ChildTaskSpec(
                task_id=f"{run_id}-research",
                kind="research",
                goal="Explain the durable delegation contract with source provenance.",
                capabilities=["research.web_read", "artifact.write"],
                deadline_ms=5000,
                expected_artifact="research_brief.md",
            ),
            ChildTaskSpec(
                task_id=f"{run_id}-visual",
                kind="visual",
                goal="Design a grid-anchored diagram showing task grants and artifacts.",
                capabilities=["visual.plan", "visual.render_prompt", "artifact.write"],
                deadline_ms=5000,
                expected_artifact="visual_spec.json",
            ),
            ChildTaskSpec(
                task_id=f"{run_id}-counterexample",
                kind="counterexample",
                goal="Find one boundary case where the invariant fails.",
                capabilities=["counterexample.construct", "counterexample.validate", "artifact.write"],
                deadline_ms=5000,
                expected_artifact="counterexample.md",
            ),
        ]
    )


def child_artifact(spec: ChildTaskSpec, content_extra: str = "") -> ChildArtifact:
    return ChildArtifact(
        task_id=spec.task_id,
        kind=spec.kind,
        artifact_kind=spec.expected_artifact,
        claim=f"{spec.kind} result for {spec.goal}",
        content=f"{spec.kind}:{spec.goal}:{content_extra}",
        capability_calls=list(spec.capabilities),
    )
