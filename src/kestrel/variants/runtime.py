"""Turn a declarative ``Variant`` into a runnable agent."""

from __future__ import annotations

from typing import Any

from kestrel.execution.runner import AgentUnderTest
from kestrel.variants.models import OperationAction, Variant


class VariantNotApplicable(RuntimeError):
    """The AUT adapter cannot realize this variant (recorded, never silently skipped)."""


def apply_variant(agent: Any, variant: Variant) -> AgentUnderTest:
    """Apply ``variant`` to the reference agent.

    - ``mutation``: resolve the mutation ref (builtin id or ``python:<module>:<attr>``).
    - ``noop``: behaviourally identical copy.
    - component and external operations: delegated to ``agent.apply_variant_operation(op)``.
      The adapter resolves external refs and returns a separate runnable agent; grading still
      uses the same evaluation artifact. The ref is never imported or executed by Kestrel.
    """
    from kestrel.mutations.base import identity_copy, resolve_mutation  # lazy: avoids a cycle

    op = variant.operation
    if op.action == OperationAction.MUTATION:
        return resolve_mutation(op.ref or variant.id).apply(agent)
    if op.action == OperationAction.NOOP:
        return identity_copy(agent)
    hook = getattr(agent, "apply_variant_operation", None)
    if hook is None:
        raise VariantNotApplicable(
            f"agent {getattr(agent, 'name', agent)!r} has no apply_variant_operation(); "
            f"cannot apply {op.action} to {(op.component_id or op.ref)!r}"
        )
    try:
        return hook(op)
    except (KeyError, NotImplementedError) as exc:
        raise VariantNotApplicable(str(exc)) from exc
