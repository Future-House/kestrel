import pytest

from kestrel.designers import ComposerV0Designer, DeterministicTemplateDesigner
from kestrel.metrics import AggregationPolicy, MetricContext, compute_metrics
from kestrel.models import DesignOutcome, DesignStatus, MetricResult, MetricStatus
from tests.conftest import case


def _metrics(req, art, **kw):
    out = DesignOutcome(designer="x", case_id=req.case_id, status=DesignStatus.SUPPORTED)
    return {
        m.metric_id: m
        for m in compute_metrics(MetricContext(request=req, outcome=out, artifact=art, **kw))
    }


def test_metrics_cover_all_six_dimensions(suite, ctx):
    req = case(suite, "dev-lit-evidence")
    ms = _metrics(req, ComposerV0Designer().design(req, ctx))
    assert {m.dimension for m in ms.values()} == {
        "construct_validity",
        "diagnostic_sensitivity",
        "integrity",
        "executability",
        "researcher_efficiency",
        "resource_use",
        "reproducibility",
    }
    assert all(m.metric_version for m in ms.values())


def test_integrity_checks_flag_template_problems(suite, ctx):
    req = case(suite, "dev-expdesign-controls")
    ms = _metrics(req, DeterministicTemplateDesigner().design(req, ctx))
    assert ms["integrity.answer_leakage_rate"].value > 0
    assert ms["construct.recall_task_rate"].value > 0
    assert ms["integrity.answer_leakage_rate"].evidence["leaked"]


def test_split_contamination_and_offline_gradable(suite, ctx):
    req = case(suite, "heldout-lit-mechanism")
    t = _metrics(req, DeterministicTemplateDesigner().design(req, ctx))
    c = _metrics(req, ComposerV0Designer().design(req, ctx))
    assert t["integrity.split_contamination_rate"].value > 0
    assert c["integrity.split_contamination_rate"].value == 0
    assert t["exec.offline_gradable_rate"].value < 1 == c["exec.offline_gradable_rate"].value


def test_expert_metrics_missing_unless_labelled(suite, ctx):
    req = case(suite, "dev-lit-evidence")
    art = ComposerV0Designer().design(req, ctx)
    assert _metrics(req, art)["construct.expert_validity"].status == MetricStatus.MISSING_LABEL
    labelled = _metrics(req, art, expert_labels={"construct.expert_validity": 0.6})
    assert labelled["construct.expert_validity"].value == 0.6
    assert labelled["construct.expert_validity"].method == "expert"


def test_no_artifact_gives_not_applicable(suite):
    req = case(suite, "dev-lit-evidence")
    out = DesignOutcome(designer="x", case_id=req.case_id, status=DesignStatus.UNSUPPORTED)
    ms = compute_metrics(MetricContext(request=req, outcome=out, artifact=None))
    assert all(m.status in {MetricStatus.NOT_APPLICABLE} for m in ms)
    assert all(m.value is None for m in ms)


def test_unmapped_constructs_are_not_scored_as_zero_coverage(suite, ctx):
    from kestrel.designers import BenchmarkAgentDesigner
    from tests.conftest import FIXTURES

    ctx.imports_dir = FIXTURES
    req = case(suite, "dev-lit-evidence")
    ms = _metrics(req, BenchmarkAgentDesigner().design(req, ctx))
    assert ms["construct.capability_coverage"].status == MetricStatus.NOT_APPLICABLE
    assert ms["construct.recall_task_rate"].status == MetricStatus.NOT_APPLICABLE
    assert ms["construct.task_tag_relevance"].status == MetricStatus.NOT_APPLICABLE
    assert ms["integrity.grading_semantics_preserved"].value == 0
    assert ms["repro.pinned_source_rate"].value == 0
    assert ms["exec.offline_gradable_rate"].value == 0


def _r(mid, value, status="computed"):
    return MetricResult(
        metric_id=mid,
        metric_version="1",
        dimension="d",
        method="objective",
        status=status,
        value=value,
    )


def test_aggregation_is_explicit_and_handles_missing():
    pol = AggregationPolicy(name="p", weights={"a": 1, "b": 1, "c": 2}, invert=["b"])
    val, info = pol.aggregate([_r("a", 1.0), _r("b", 0.25), _r("c", None, "missing_label")])
    assert val == pytest.approx((1.0 + 0.75) / 2) and info["missing"] == ["c"]
    strict = pol.model_copy(update={"on_missing": "null"})
    assert strict.aggregate([_r("a", 1.0), _r("b", 0.25)])[0] is None
    with pytest.raises(ValueError):
        AggregationPolicy(name="p", weights={"a": 1}).aggregate([_r("a", 3.0)])
