"""Deprecated module: detection moved to :mod:`kestrel.variants.detection` in M1.

``detect_mutations`` remains as a thin wrapper that converts ``(Mutation, split)`` pairs to
variants and runs direction-aware detection.
"""

from __future__ import annotations

from kestrel.execution.runner import AgentUnderTest
from kestrel.models import AgentRunResult, EvaluationArtifact
from kestrel.mutations.base import Mutation
from kestrel.variants.detection import VariantDetection, detect_variants, paired_stats

MutationDetection = VariantDetection  # deprecated alias


def paired_delta(
    ref: AgentRunResult, mut: AgentRunResult, *, n_boot: int = 2000, seed: int = 0
) -> tuple[int, float | None, float | None, float | None, tuple[float, float] | None]:
    """Pre-M1 API: (n, ref_mean, mutant_mean, ref - mutant, CI of ref - mutant)."""
    n, rmean, vmean, effect, ci, _ = paired_stats(ref, mut, n_boot=n_boot, seed=seed)
    if effect is None or ci is None:
        return n, rmean, vmean, None, None
    return n, rmean, vmean, -effect, (-ci[1], -ci[0])


def detect_mutations(
    artifact: EvaluationArtifact,
    reference: AgentUnderTest,
    mutations: list[tuple[Mutation, str]],
    case_tags: set[str],
    *,
    threshold: float,
    seed: int = 0,
) -> tuple[AgentRunResult, dict[str, AgentRunResult], list[VariantDetection]]:
    variants = [m.to_variant(split) for m, split in mutations]
    transforms = {m.id: m.apply for m, _ in mutations}
    return detect_variants(
        artifact,
        reference,
        variants,
        case_tags,
        threshold=threshold,
        seed=seed,
        transforms=transforms,
    )
