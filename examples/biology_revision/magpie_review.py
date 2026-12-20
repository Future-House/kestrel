"""Optional example adapter for the public Magpie typed reasoning API."""

from dataclasses import asdict

from magpie import (
    Model,
    Relation,
    analyze_revision_impact,
    context,
    hypothesis,
    independent_evidence_lines,
)
from receipt import DIRECTIONS

from kestrel.integrations.magpie import add_observation
from kestrel.models.evidence import EvidenceRef
from kestrel.models.scoped_evidence import SourceAssertion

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
        add_observation(
            model, direction_observed,
            SourceAssertion(
                id=source_id,
                source=EvidenceRef(uri=f"{source_id}.txt", sha256=versions[source_id]),
                context=item["context"], outcome=item["outcome"], value=item["direction"],
                group=item["group"], quote=dossier["sources"][source_id]["text"], start=0,
            ),
            study_design={"intervention": "interventional"}[item["study_design"]],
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
