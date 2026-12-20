"""Adapt audited Kestrel assertions to Magpie's public scoped evidence tool."""

from dataclasses import asdict
from itertools import combinations

from kestrel.models.scoped_evidence import AssessmentRequest, ScopedAssessment, SourceAssertion


def add_observation(model, relation, item: SourceAssertion, *, study_design=None):
    from magpie import evidence, provenance

    end = item.start + len(item.quote.encode())
    model.add_evidence(
        evidence(
            item.id,
            cite=item.source.uri,
            context=item.context,
            assay=item.outcome,
            observes=relation(item.outcome, item.value),
            source_group=item.group,
            study_design=study_design,
            provenance=provenance(
                quote=item.quote,
                artifact_ref=item.source.uri,
                content_hash=item.source.sha256,
                location=f"{item.start}:{end}",
                location_conforms_to="kestrel:utf8-byte-range/v1",
            ),
        )
    )


def assess(request: AssessmentRequest) -> ScopedAssessment:
    from magpie import Model, Relation, context, tool_assess_evidence

    from kestrel.verification.scoped_gate import request_digest

    version = "magpie.evidence_assessment/v1"
    binding = request_digest(request)
    proposal = request.proposal
    scope = proposal.claim
    model = Model(binding)
    observed = Relation("direction_observed")
    for context_id in sorted({scope.context, *(item.context for item in request.evidence)}):
        model.add_context(context(context_id, **request.settings.model_dump()))
    for item in request.evidence:
        add_observation(model, observed, item)
    # Each outcome in this contract is a single categorical value. Declare the
    # alternatives explicitly and leave scoping, grouping, and assessment to Magpie.
    values = {proposal.value, *(e.value for e in request.evidence if e.outcome == scope.outcome)}
    for left, right in combinations(sorted(values), 2):
        model.conflicts(observed(scope.outcome, left), observed(scope.outcome, right))

    snapshot = model.build()
    claim = observed(scope.outcome, proposal.value)
    target = {"relation": claim.relation, "args": list(claim.args), "polarity": claim.polarity}
    response = tool_assess_evidence(
        schema_version=version,
        snapshot=snapshot.to_dict(),
        claim=target,
        context_id=scope.context,
    )
    if response.get("schema_version") != version or response.get("ok") is not True:
        raise ValueError("Magpie did not produce a successful scoped assessment.")
    if (
        response["snapshot_fingerprint"] != snapshot.fingerprint()
        or response["context_id"] != scope.context
        or response["claim"] != asdict(claim)
    ):
        raise ValueError("Magpie result belongs to a different snapshot, claim, or context.")
    result = response["assessment"]
    support = {
        line["independence_key"]: list(line["evidence_ids"]) for line in result["supporting_lines"]
    }
    conflict = {
        line["independence_key"]: list(line["evidence_ids"]) for line in result["conflicting_lines"]
    }
    applicable = {item["id"]: item for item in result["applicable_evidence"]}
    expected = {item.id: asdict(item) for item in snapshot.evidence}
    for side, groups in (("support", support), ("conflict", conflict)):
        for key, ids in groups.items():
            for evidence_id in ids:
                found = applicable.get(evidence_id)
                original = expected.get(evidence_id)
                if (
                    original is None
                    or original["source_group"] != key
                    or found != {**original, "disposition": side}
                ):
                    raise ValueError("Magpie returned inconsistent evidence attribution.")
    grouped = {item for group in (*support.values(), *conflict.values()) for item in group}
    if set(applicable) != grouped:
        raise ValueError("Magpie applicable evidence and group membership differ.")
    return ScopedAssessment(
        request_sha256=binding,
        engine=version,
        snapshot_fingerprint=response["snapshot_fingerprint"],
        status=result["status"],
        reason=result["reason"],
        supporting_groups=support,
        conflicting_groups=conflict,
        excluded=sorted(expected.keys() - applicable.keys()),
    )
