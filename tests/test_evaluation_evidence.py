import json
from hashlib import sha256
from importlib.util import find_spec

import pytest
from pydantic import ValidationError

from kestrel.metrics.base import AggregationPolicy
from kestrel.models.common import sha256_text
from kestrel.models.evidence import (
    EvaluationEvidence,
    SecondaryDecision,
    SecondaryDecisionPolicy,
)
from kestrel.models.results import AgentRunResult, MetricResult
from kestrel.variants.models import Variant


def ref(name):
    return {"uri": name, "sha256": sha256_text(name)}


@pytest.fixture
def policy():
    primary = {
        "measurement_id": "accuracy",
        "unit": "fraction",
        "margin": 0.05,
        "method": "paired accuracy",
        "tool": "scorer",
        "tool_version": "1",
        "interval_method": "paired cluster bootstrap",
        "conditions": {"cases": "frozen", "budget": 60},
    }
    secondary = {
        **primary,
        "measurement_id": "probe",
        "margin": 0.1,
        "method": "held-out probe contrast",
        "tool": "probe",
        "tool_version": "2",
    }
    return SecondaryDecisionPolicy.model_validate(
        {
            "evaluation": ref("evaluation.json"),
            "construct_id": "measurement-interpretation",
            "subject_id": "a",
            "reference_id": "b",
            "primary": primary,
            "secondary": secondary,
            "secondary_kind": "mechanistic_correlational",
            "secondary_direction": "higher",
            "confidence_level": 0.95,
            "relevance_rationale": "The probe distinguishes unit-equivalent readings.",
            "independence_rationale": "Probe labels come from a separate development sample.",
        }
    )


def record(policy, *, primary=False, bounds=(0.2, 0.4), **changes):
    endpoint = policy.primary if primary else policy.secondary
    subject = {
        "system_id": "a",
        "checkpoint": "a@1",
        "outcome": ref("a.json"),
        "conditions": {"cases": "frozen", "budget": 60},
    }
    reference = {**subject, "system_id": "b", "checkpoint": "b@2", "outcome": ref("b.json")}
    return EvaluationEvidence.model_validate(
        {
            "evaluation": policy.evaluation,
            "construct_id": policy.construct_id,
            "measurement_id": endpoint.measurement_id,
            "method": endpoint.method,
            "unit": endpoint.unit,
            "tool": endpoint.tool,
            "tool_version": endpoint.tool_version,
            "kind": "behavioral" if primary else policy.secondary_kind,
            "status": "assessed",
            "subject": subject,
            "reference": reference,
            "provenance": [ref("observations.json")],
            "limitations": ["Only the locked cases."],
            "value": sum(bounds) / 2,
            "uncertainty": {
                "lower": bounds[0],
                "upper": bounds[1],
                "level": 0.95,
                "method": endpoint.interval_method,
            },
            "policy_sha256": policy.digest(),
            **changes,
        }
    )


def test_import_roundtrip_and_no_aggregation(policy):
    probe = record(policy)
    wire = probe.model_dump_json()
    assert EvaluationEvidence.model_validate_json(wire) == probe
    assert json.loads(wire)["provenance"] == [ref("observations.json")]
    with pytest.raises(ValidationError, match="metric_id"):
        MetricResult.model_validate_json(wire)
    score, detail = AggregationPolicy(name="explicit", weights={"probe": 1}).aggregate([])
    assert score is None
    assert detail["missing"] == ["probe"]


@pytest.mark.parametrize("status", ["unassessed", "unavailable", "unsupported", "failed"])
def test_missing_is_not_zero_or_evidence_of_absence(policy, status):
    primary = record(policy, primary=True, bounds=(-0.02, 0.03))
    missing = record(policy, status=status, value=None, uncertainty=None, detail="No valid probe.")
    assert policy.decide(primary, missing) == SecondaryDecision.NO_COMPARABLE_SECONDARY
    assert policy.decide(primary) == SecondaryDecision.NO_COMPARABLE_SECONDARY
    with pytest.raises(ValidationError, match="cannot carry results"):
        record(policy, status=status, value=0, detail="No valid probe.")
    null = record(policy, bounds=(-0.03, 0.02))
    assert policy.decide(primary, null) == SecondaryDecision.SECONDARY_EQUIVALENCE_ESTABLISHED
    imprecise = record(policy, bounds=(-0.3, 0.3))
    assert policy.decide(primary, imprecise) == SecondaryDecision.INCONCLUSIVE_SECONDARY


def test_secondary_can_only_break_prespecified_practical_tie(policy):
    primary = record(policy, primary=True, bounds=(-0.04, 0.04))
    secondary = record(policy)
    assert policy.decide(primary, secondary) == SecondaryDecision.PREFER_SUBJECT
    assert policy.decide(primary, record(policy, bounds=(-0.4, -0.2))) == (
        SecondaryDecision.PREFER_REFERENCE
    )
    imprecise = record(policy, primary=True, bounds=(-0.08, 0.08))
    assert (
        policy.decide(imprecise, secondary) == SecondaryDecision.PRIMARY_EQUIVALENCE_NOT_ESTABLISHED
    )
    for edit in (
        {"tool_version": "old"},
        {"kind": "attribution"},
        {"policy_sha256": None},
        {"variant_hash": "v-1234567890abcdef"},
        {"uncertainty": None},
        {"subject": {**secondary.subject.model_dump(), "outcome": ref("other.json")}},
        {"subject": {**secondary.subject.model_dump(), "conditions": {"budget": 120}}},
        {"subject": {**secondary.subject.model_dump(), "checkpoint": "a@unknown"}},
        {
            "subject": {**secondary.subject.model_dump(), "conditions": {"budget": 120}},
            "reference": {**secondary.reference.model_dump(), "conditions": {"budget": 120}},
        },
    ):
        assert policy.decide(primary, record(policy, **edit)) == (
            SecondaryDecision.NO_COMPARABLE_SECONDARY
        )
    with pytest.raises(ValidationError, match="must be distinct"):
        SecondaryDecisionPolicy.model_validate({**policy.model_dump(), "secondary": policy.primary})


@pytest.mark.parametrize(
    "changes",
    [
        {"value": None},
        {"value": float("nan")},
        {"provenance": []},
        {"provenance": [{"uri": "observations.json", "sha256": "unverified"}]},
        {"uncertainty": {"lower": 2, "upper": 1, "level": 0.95, "method": "paired"}},
        {"variant_hash": "v-1234567890abcdef", "reference": None},
    ],
)
def test_malformed_measurement_is_rejected(policy, changes):
    with pytest.raises(ValidationError):
        record(policy, **changes)


@pytest.mark.skipif(find_spec("nnsight") is None, reason="optional NNsight runtime")
def test_nnsight_intervention_evidence_links_graded_runs(tmp_path):
    from examples.nnsight_evidence import evidence_demo

    out = tmp_path / "evidence"
    evidence_demo(out)
    for variant, delta, scores in [
        ("replace-channel", -2.0, [0, 1]),
        ("identity-hook", 0.0, [1, 1]),
    ]:
        evidence = EvaluationEvidence.model_validate_json(
            (out / f"{variant}.evidence.json").read_bytes()
        )
        assert evidence.value == delta
        assert evidence.reference is not None
        intervention = Variant.model_validate_json((out / f"{variant}.variant.json").read_bytes())
        assert evidence.variant_hash == intervention.content_hash()
        for linked in (
            evidence.evaluation,
            evidence.reference.outcome,
            evidence.subject.outcome,
            *evidence.provenance,
        ):
            assert linked.sha256 == "sha256:" + sha256((out / linked.uri).read_bytes()).hexdigest()
        outcome = AgentRunResult.model_validate_json(
            (out / evidence.subject.outcome.uri).read_bytes()
        )
        assert [result.score for result in outcome.results] == scores
