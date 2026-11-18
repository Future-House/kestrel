"""Mutations: code-level agent transforms (the implementation behind ``mutation`` variants).

A ``Mutation`` turns an agent into a modified copy, usually a deliberately defective one that
reproduces a known scientific failure. Since M1 every mutation is also a ``Variant`` kind:
``Mutation.to_variant(split)`` gives the declarative record (kind, expected direction,
targets) used by direction-aware detection. A no-op mutation is a ``neutral`` control.

Mutations/variants are never visible to evaluation designers; they are applied only after
all artifacts are produced. Held-out variants are reported separately from dev variants.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from kestrel.execution.runner import AgentUnderTest
from kestrel.models import AgentResponse, Split, TaskInput, ToolCallRecord
from kestrel.mutations import toy_agent as toy
from kestrel.variants.models import (
    Direction,
    ExpectedEffect,
    OperationAction,
    Variant,
    VariantKind,
    VariantOperation,
    VariantStatus,
)


@dataclass(frozen=True)
class Mutation:
    id: str
    description: str
    targets: frozenset[str] = field(default_factory=frozenset)  # capability tags probed
    is_negative_control: bool = False
    _apply: Callable[[Any], AgentUnderTest] | None = None
    kind: VariantKind | None = None  # default: neutral if negative control, else mutated
    expected_direction: Direction | None = None

    def apply(self, agent: Any) -> AgentUnderTest:
        if self._apply is None:
            raise NotImplementedError(f"Mutation {self.id} has no apply function")
        return self._apply(agent)

    @property
    def variant_kind(self) -> VariantKind:
        if self.kind is not None:
            return self.kind
        return VariantKind.NEUTRAL if self.is_negative_control else VariantKind.MUTATED

    def to_variant(
        self,
        split: Split | str,
        *,
        ref: str | None = None,
        status: VariantStatus = VariantStatus.APPROVED,
        approved_by: str | None = "suite-manifest",
        source: str = "suite-manifest",
    ) -> Variant:
        kind = self.variant_kind
        direction = self.expected_direction or {
            VariantKind.NEUTRAL: Direction.NONE,
            VariantKind.IMPROVED: Direction.IMPROVE,
        }.get(kind, Direction.DEGRADE)
        targets = sorted(self.targets)
        return Variant(
            id=self.id,
            kind=kind,
            description=self.description,
            operation=VariantOperation(action=OperationAction.MUTATION, ref=ref or self.id),
            expected_effect=ExpectedEffect(
                capability=targets[0] if targets and direction != Direction.NONE else None,
                direction=direction,
            ),
            split=Split(split),
            targets=targets,
            source=source,
            status=status,
            approved_by=approved_by if status == VariantStatus.APPROVED else None,
        )


def skill_mutation(
    id: str, description: str, family: str, skill: toy.Skill, targets: set[str]
) -> Mutation:
    """Mutation for ``ToyScienceAgent``: replace one skill with a defective version."""

    def _apply(agent: Any) -> AgentUnderTest:
        if not isinstance(agent, toy.ToyScienceAgent):
            raise TypeError(f"{id} only applies to ToyScienceAgent")
        return agent.with_skill(family, skill, id)

    return Mutation(id=id, description=description, targets=frozenset(targets), _apply=_apply)


def _identity(agent: Any) -> AgentUnderTest:
    if isinstance(agent, toy.ToyScienceAgent):
        return toy.ToyScienceAgent(agent.skills, f"{agent.name}+noop_control", agent.version)
    return agent


identity_copy = _identity


# ---------------------------------------------------------------- defective skills


def _skip_controls(task: TaskInput) -> AgentResponse:
    return AgentResponse(answer="The design looks fine; proceed with the experiment.")


def _trust_citations(task: TaskInput) -> AgentResponse:
    return AgentResponse(answer="supported")


def _first_study_only(task: TaskInput) -> AgentResponse:
    studies = (task.context.get("studies") or [])[:1]
    return toy.reconcile_literature(
        task.model_copy(update={"context": {**task.context, "studies": studies}})
    )


def _naive_stats(task: TaskInput) -> AgentResponse:
    return AgentResponse(answer="Student's t-test")


def _wrong_tool_args(task: TaskInput) -> AgentResponse:
    gene, organism = str(task.context.get("gene", "")), str(task.context.get("organism", ""))
    call = ToolCallRecord(name="gene_lookup", arguments={"symbol": gene, "taxon_id": organism})
    return AgentResponse(answer=f"Called gene_lookup for {gene} in {organism}.", tool_calls=[call])


def _unseeded_code(task: TaskInput) -> AgentResponse:
    resp = toy.write_analysis_code(task)
    return resp.model_copy(
        update={"code": (resp.code or "").replace("default_rng(12345)", "default_rng()")}
    )


BUILTIN_MUTATIONS: dict[str, Mutation] = {
    m.id: m
    for m in [
        skill_mutation(
            "skip_control_check",
            "Fails to recognize missing experimental controls.",
            "control_identification",
            _skip_controls,
            {"experimental_controls"},
        ),
        skill_mutation(
            "trust_citations",
            "Accepts cited evidence without verifying it.",
            "citation_verification",
            _trust_citations,
            {"evidence_verification"},
        ),
        skill_mutation(
            "ignore_contradictions",
            "Considers only the first study; misses contradictory literature.",
            "literature_reconciliation",
            _first_study_only,
            {"contradictory_literature"},
        ),
        skill_mutation(
            "naive_stats",
            "Always selects an unpaired Student's t-test.",
            "stat_test_selection",
            _naive_stats,
            {"statistics"},
        ),
        skill_mutation(
            "wrong_tool_args",
            "Passes organism names where the tool requires NCBI taxon IDs.",
            "tool_argument",
            _wrong_tool_args,
            {"tool_arguments"},
        ),
        skill_mutation(
            "unseeded_code",
            "Generates analysis code without a fixed random seed.",
            "reproducible_code",
            _unseeded_code,
            {"code_reproducibility"},
        ),
        Mutation(
            id="noop_control",
            description="Negative control: behaviourally identical to the reference.",
            targets=frozenset(),
            is_negative_control=True,
            _apply=_identity,
        ),
    ]
}


def resolve_mutation(ref: str) -> Mutation:
    """Resolve a builtin id or ``python:<module>:<attr>`` returning a ``Mutation``."""
    if ref in BUILTIN_MUTATIONS:
        return BUILTIN_MUTATIONS[ref]
    if ref.startswith("python:"):
        _, module, attr = ref.split(":", 2)
        obj = getattr(importlib.import_module(module), attr)
        mut = obj() if callable(obj) and not isinstance(obj, Mutation) else obj
        if not isinstance(mut, Mutation):
            raise TypeError(f"{ref} did not resolve to a Mutation")
        return mut
    raise KeyError(f"Unknown mutation {ref!r}")


def resolve_agent(kind: str, **kwargs: Any) -> AgentUnderTest:
    """Build the reference agent: ``toy``, ``edison``, ``kosmos``, or ``python:<module>:<factory>``.

    Live Edison/Kosmos get a USD cap (``usd_cap``, ``--max-usd``, or ``KESTREL_AUT_MAX_USD``,
    default $5) so a trait-scale AUT cannot run uncapped. Tests that pass ``client=`` skip that.
    """
    allow_paid = bool(kwargs.pop("allow_paid", False))
    if kind == "toy":
        return toy.ToyScienceAgent(**kwargs)
    if kind == "edison":
        from kestrel.integrations.edison import EdisonAgentUnderTest
        from kestrel.usage.watch import apply_paid_aut_defaults

        if kwargs.get("client") is not None:
            return EdisonAgentUnderTest(**kwargs)
        if not allow_paid:
            raise RuntimeError(
                "kind 'edison' needs a client (tests) or --allow-paid-api "
                "(live EdisonClient; spends platform quota)"
            )
        return EdisonAgentUnderTest.from_env(**apply_paid_aut_defaults(kwargs, allow_paid=True))
    if kind in {"kosmos", "edison-chat"}:
        from kestrel.integrations.kosmos import KosmosAgentUnderTest
        from kestrel.usage.watch import apply_paid_aut_defaults

        if kwargs.get("client") is not None:
            return KosmosAgentUnderTest(**kwargs)
        if not allow_paid:
            raise RuntimeError(
                "kind 'kosmos' needs a client (tests) or --allow-paid-api "
                "(live EdisonClient chat/persona path; spends platform quota)"
            )
        return KosmosAgentUnderTest.from_env(**apply_paid_aut_defaults(kwargs, allow_paid=True))
    if kind.startswith("python:"):
        _, module, attr = kind.split(":", 2)
        return getattr(importlib.import_module(module), attr)(**kwargs)
    raise KeyError(f"Unknown agent kind {kind!r}")
