"""Optional example adapter for the public Magpie typed reasoning API."""

from dataclasses import asdict

from magpie import (
    Model,
    Relation,
    analyze_revision_impact,
    context,
    evidence,
    hypothesis,
    independent_evidence_lines,
    provenance,
)
from receipt import DIRECTIONS

direction_observed = Relation("direction_observed")
direction_reported = Relation("direction_reported")


def compile_model(active, dossier, review, versions):
    model = Model(dossier["id"])
    for setting in sorted({record["context"] for record in review["conclusions"].values()}):
        model.add_context(context(setting, system="garden_cress"))
    for key, claim in review["conclusions"].items():
        hypotheses = {direction: direction_reported(key, direction) for direction in DIRECTIONS}
        model.add_hypothesis_space(
            key,
            *(
                hypothesis(f"{key}_{direction}", finding)
                for direction, finding in hypotheses.items()
            ),
        )
        for direction, finding in hypotheses.items():
            model.expects(
                direction_observed(claim["outcome"], direction),
                given=finding,
                in_context=claim["context"],
                id=f"{key}_observation_{direction}",
            )

    for source_id in active:
        item = review["observations"][source_id]
        model.add_evidence(
            evidence(
                source_id,
                cite=source_id,
                context=item["context"],
                assay=item["outcome"],
                observes=direction_observed(item["outcome"], item["direction"]),
                source_group=item["group"],
                study_design={"intervention": "interventional"}[item["study_design"]],
                provenance=provenance(
                    quote=dossier["sources"][source_id]["text"],
                    artifact_ref=f"{source_id}.txt",
                    content_hash=versions[source_id],
                ),
            )
        )
    return model.build()


def typed_groups(model, claim):
    groups = {}
    for direction in DIRECTIONS:
        ledger = independent_evidence_lines(
            model, direction_observed(claim["outcome"], direction), context_id=claim["context"]
        )
        if ledger.supporting_lines:
            groups[direction] = {
                line.independence_key: list(line.evidence_ids) for line in ledger.supporting_lines
            }
    return groups


def compare(before, after):
    impact = analyze_revision_impact(before, after)
    return {
        "triggers": impact.triggers,
        "solver_state_diff": asdict(impact.state_diff),
        "affected_spaces": impact.affected_spaces,
        "unaffected_spaces": impact.unaffected_spaces,
        "interpretation": "Model dependencies can change while the review direction holds.",
    }
