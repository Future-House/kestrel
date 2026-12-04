"""Trusted project code for declared species scope, not biological claim support."""

import json

from kestrel.verification import Result, Status, Verifier


def declared_species(inputs):
    claim = json.loads(inputs["claim"])
    annotation = json.loads(inputs["source_context"])
    taxon = claim.get("taxon_id")
    taxa = annotation.get("taxon_ids")
    if not isinstance(taxon, str) or not taxon.strip() or not isinstance(taxa, list) or not taxa:
        return Result(
            status=Status.UNVERIFIED,
            detail="Claim or source annotation lacks species identity.",
            next_action="Resolve taxonomy identifiers and annotate the source's organism scope.",
        )
    if any(not isinstance(item, str) or not item.strip() for item in taxa):
        raise ValueError("taxon_ids must contain nonempty strings")
    if annotation.get("scope") != "resolved":
        return Result(
            status=Status.REQUIRES_REVIEW,
            detail="Source species scope is ambiguous.",
            next_action="Review the experiment; distinguish tested from discussed species.",
        )
    if taxon not in taxa:
        return Result(
            status=Status.FAILED,
            detail="Claim species is absent from the declared source scope.",
            next_action="Correct species attribution or justify extrapolation separately.",
        )
    return Result(
        status=Status.PASSED, detail="Claim species occurs in the supplied source annotation."
    )


REGISTRY = {
    "declared_species/v1": Verifier(
        "deterministic",
        ("claim", "source_context"),
        "Compares supplied taxonomy strings only; source annotation is not independently verified. "
        "Does not resolve genes or taxa, infer organism scope from text, or establish biological "
        "context, direction, causal support, contradictory evidence or coverage.",
        declared_species,
    ),
}
