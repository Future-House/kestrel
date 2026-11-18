"""Deterministic variant proposer (v0.1, no model).

Proposes variants from an ``AgentSpec`` component inventory and the requested capabilities:

- every enabled, removable component -> ``ablated`` ("remove X"); expected to *degrade* the
  first requested capability the component claims to support, or an off-target control
  (expected: no change) if it claims none of them;
- every disabled component -> ``improved`` ("enable X"); expected to *improve* what it supports;
- every enabled prompt file -> ``neutral`` cosmetic (wording-only) control;
- mutations from a supplied catalogue whose targets match requested capabilities -> ``mutated``;
- always one ``noop_control`` (neutral).

Model components get no automatic variant (a weaker-model swap needs a human choice).
Every proposal has ``status: proposed``; nothing runs until a named scientist approves it
(see ``kestrel.variants.approval``). Split assignment is a deterministic default (every
third directional variant of each kind is held out); the scientist may change it, but
held-out variants should ideally come from someone other than the method's authors.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from kestrel.models import AgentSpec, ComponentKind, Split
from kestrel.variants.models import (
    Direction,
    ExpectedEffect,
    OperationAction,
    Variant,
    VariantKind,
    VariantOperation,
    VariantSet,
    VariantStatus,
)

if TYPE_CHECKING:
    from kestrel.mutations.base import Mutation

PROPOSER_ID = "kestrel-variant-proposer/0.1"
_ABLATABLE = {
    ComponentKind.SKILL,
    ComponentKind.TOOL,
    ComponentKind.PROMPT_FILE,
    ComponentKind.SUBAGENT,
    ComponentKind.PHASE,
    ComponentKind.OTHER,
}


def _first_match(supports: list[str], caps: set[str]) -> str | None:
    return next((s for s in supports if s in caps), None)


def propose_variants(
    spec: AgentSpec,
    capabilities: Iterable[str],
    *,
    mutations: Iterable[Mutation] = (),
    heldout_every: int = 3,
) -> VariantSet:
    caps = set(capabilities)
    out: list[Variant] = []
    skipped: list[str] = []

    def add(**kw) -> None:
        out.append(
            Variant(source=PROPOSER_ID, status=VariantStatus.PROPOSED, split=Split.DEV, **kw)
        )

    for comp in spec.components:
        if comp.kind == ComponentKind.MODEL:
            skipped.append(f"{comp.id}: model swaps need a human choice of replacement")
            continue
        cap = _first_match(comp.supports, caps)
        if comp.enabled and comp.removable and comp.kind in _ABLATABLE:
            on_target = cap is not None
            add(
                id=f"ablate:{comp.id}",
                kind=VariantKind.ABLATED,
                description=f"Remove {comp.kind} '{comp.id}'.",
                operation=VariantOperation(
                    action=OperationAction.REMOVE_COMPONENT, component_id=comp.id
                ),
                expected_effect=ExpectedEffect(
                    capability=cap, direction=Direction.DEGRADE if on_target else Direction.NONE
                ),
                targets=list(comp.supports),
                rationale=(
                    f"'{comp.id}' is claimed to support '{cap}'; removing it should degrade it."
                    if on_target
                    else f"'{comp.id}' claims none of the requested capabilities; off-target "
                    "control (expected: no change on requested capabilities)."
                ),
            )
        if not comp.enabled:
            add(
                id=f"enable:{comp.id}",
                kind=VariantKind.IMPROVED,
                description=f"Enable {comp.kind} '{comp.id}'.",
                operation=VariantOperation(
                    action=OperationAction.ENABLE_COMPONENT, component_id=comp.id
                ),
                expected_effect=ExpectedEffect(capability=cap, direction=Direction.IMPROVE),
                targets=list(comp.supports),
                rationale=f"'{comp.id}' is available but disabled; enabling it should improve "
                f"'{cap or ', '.join(comp.supports) or 'unspecified'}'.",
            )
        if comp.kind == ComponentKind.PROMPT_FILE and comp.enabled:
            add(
                id=f"cosmetic:{comp.id}",
                kind=VariantKind.NEUTRAL,
                description=f"Wording-only rewrite of '{comp.id}' (meaning preserved).",
                operation=VariantOperation(action=OperationAction.COSMETIC, component_id=comp.id),
                expected_effect=ExpectedEffect(direction=Direction.NONE),
                rationale="Cosmetic control: scores should not change.",
            )

    seen = {v.id for v in out}
    for m in mutations:
        if m.id in seen:
            continue
        if m.is_negative_control or set(m.targets) & caps:
            v = m.to_variant(Split.DEV, status=VariantStatus.PROPOSED, approved_by=None)
            out.append(
                v.model_copy(
                    update={
                        "source": PROPOSER_ID,
                        "rationale": f"Catalogue mutation: {m.description}",
                    }
                )
            )
            seen.add(m.id)
    if (
        not any(v.operation.action == OperationAction.NOOP for v in out)
        and "noop_control" not in seen
    ):
        add(
            id="noop_control",
            kind=VariantKind.NEUTRAL,
            description="Negative control: behaviourally identical copy of the agent.",
            operation=VariantOperation(action=OperationAction.NOOP),
            expected_effect=ExpectedEffect(direction=Direction.NONE),
            rationale="False-alarm control.",
        )

    # Deterministic default split: within each kind, every `heldout_every`-th directional
    # variant (sorted by id) is held out. Controls stay in dev.
    by_kind: dict[VariantKind, list[Variant]] = {}
    for v in out:
        if not v.is_control:
            by_kind.setdefault(v.kind, []).append(v)
    heldout = {
        v.id
        for vs in by_kind.values()
        for i, v in enumerate(sorted(vs, key=lambda x: x.id))
        if heldout_every > 0 and i % heldout_every == heldout_every - 1
    }
    final = []
    for v in out:
        v = v.model_copy(update={"split": Split.HELDOUT if v.id in heldout else Split.DEV})
        final.append(v.model_copy(update={"proposal_hash": v.content_hash()}))
    notes = "Proposed deterministically from the AgentSpec; edit, then approve with a named actor."
    if skipped:
        notes += " Skipped: " + "; ".join(skipped)
    return VariantSet(
        agent=spec.name,
        agent_spec_hash=spec.spec_hash(),
        proposed_by=PROPOSER_ID,
        notes=notes,
        variants=final,
    )
