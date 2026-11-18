import json
import shutil

import pytest
import yaml

from kestrel.bench import run_bench
from kestrel.benchmarks import load_suite
from kestrel.designers import ComposerV0Designer, DeterministicTemplateDesigner
from kestrel.metrics import MetricContext, MetricProfile, compute_metrics, metrics_for_request
from kestrel.models import (
    AcceptanceCriterion,
    CriterionCheck,
    DesignOutcome,
    DesignStatus,
    MetricStatus,
    MetricTier,
)
from kestrel.prereg import (
    Arm,
    Hypothesis,
    Preregistration,
    load_preregistration,
    lock_preregistration,
    suite_lock,
)
from tests.conftest import SUITE_DIR, case


def _metrics(req, art, profile=None, **kw):
    out = DesignOutcome(designer="x", case_id=req.case_id, status=DesignStatus.SUPPORTED)
    ctx = MetricContext(request=req, outcome=out, artifact=art, **kw)
    return {m.metric_id: m for m in compute_metrics(ctx, metrics_for_request(req, profile))}


def test_acceptance_criteria_compile_to_checks(suite, ctx):
    req = case(suite, "dev-expdesign-controls")
    comp = _metrics(req, ComposerV0Designer().design(req, ctx))
    tmpl = _metrics(req, DeterministicTemplateDesigner().design(req, ctx))
    assert comp["accept.ac-1"].value == 1.0 and comp["accept.ac-2"].value == 1.0
    assert tmpl["accept.ac-2"].value == 0.0  # template keeps a judge-graded item
    # free-text criterion: never guessed
    assert comp["accept.ac-3"].status == MetricStatus.MISSING_LABEL
    assert comp["accept.criteria_met_rate"].value == 1.0
    assert comp["accept.criteria_met_rate"].evidence["unevaluated"] == ["accept.ac-3"]
    assert comp["accept.ac-1"].tier == MetricTier.USER
    labelled = _metrics(
        req, ComposerV0Designer().design(req, ctx), expert_labels={"accept.ac-3": 0.0}
    )
    assert labelled["accept.ac-3"].value == 0.0 and labelled["accept.ac-3"].method == "expert"


def test_criterion_check_kinds(suite, ctx):
    req = case(suite, "dev-lit-evidence")
    art = ComposerV0Designer().design(req, ctx)
    crit = [
        ("a", {"kind": "min_tasks", "value": 1}, 1.0),
        ("b", {"kind": "max_tasks", "value": 1}, 0.0),
        ("c", {"kind": "allowed_grader_kinds", "value": ["exact_match"]}, None),
        ("d", {"kind": "allowed_licenses", "value": ["CC0-1.0"]}, 1.0),
        ("e", {"kind": "required_families", "value": ["citation_verification"]}, 1.0),
        ("f", {"kind": "metric_threshold", "metric": "nope.metric", "op": ">=", "value": 1}, "na"),
    ]
    req = req.model_copy(
        update={
            "acceptance_criteria": [
                AcceptanceCriterion(id=i, description=i, source="test", check=CriterionCheck(**c))
                for i, c, _ in crit
            ]
        }
    )
    ms = _metrics(req, art)
    for i, _, want in crit:
        m = ms[f"accept.{i}"]
        if want == "na":
            assert m.status == MetricStatus.NOT_APPLICABLE
        elif want is not None:
            assert m.value == want, i
    with pytest.raises(ValueError):
        CriterionCheck(kind="metric_threshold")


def test_profile_cannot_disable_core_and_adds_thresholds(suite, ctx):
    req = case(suite, "dev-lit-evidence")
    with pytest.raises(ValueError, match="core"):
        MetricProfile(name="p", disable=["integrity.schema_valid"]).build_metrics(req)
    p = MetricProfile(
        name="p",
        disable=["construct.task_tag_relevance"],
        thresholds={"integrity.near_duplicate_rate": {"max": 0.0}},
        extra_metrics=["python:tests.custom_metrics:TaskCount"],
        weights={"integrity.provenance_complete": 1.0},
    )
    ms = _metrics(req, ComposerV0Designer().design(req, ctx), profile=p)
    assert "construct.task_tag_relevance" not in ms
    assert ms["profile.threshold.integrity.near_duplicate_rate"].value == 1.0
    assert ms["custom.task_count"].tier == MetricTier.USER and ms["custom.task_count"].value > 0
    assert p.aggregation().weights == {"integrity.provenance_complete": 1.0}
    with pytest.raises(ValueError, match="unknown metric"):
        MetricProfile(name="q", thresholds={"nope": {"min": 1}}).build_metrics(req)


def _prereg(suite, profile=None):
    return Preregistration(
        study_id="s1",
        title="t",
        authors=["fixture"],
        hypotheses=[
            Hypothesis(
                id="H1",
                statement="s",
                primary_metric="diag.relevant_variant_detection_rate.heldout",
                comparison="K0 > T",
                expected_direction="higher",
                falsified_if="CI includes 0",
            )
        ],
        primary_metrics=["diag.relevant_variant_detection_rate.heldout"],
        arms=[Arm(name="K0", designer="kestrel-composer-v0")],
        suite=suite_lock(suite),
        metric_profile_hash=profile.profile_hash() if profile else None,
    )


def test_preregistration_lock_and_run_check(tmp_path, suite):
    p = tmp_path / "prereg.yaml"
    p.write_text(yaml.safe_dump(_prereg(suite).model_dump(mode="json")))
    with pytest.raises(ValueError, match="not locked"):
        load_preregistration(p)
    locked = lock_preregistration(p)
    assert load_preregistration(p).lock_hash == locked.lock_hash
    run = run_bench(
        SUITE_DIR, runs_dir=tmp_path, run_id="pr", designers=["kestrel-composer-v0"], prereg_path=p
    )
    rj = json.loads((run / "run.json").read_text())
    assert rj["config"]["preregistration"]["lock_hash"] == locked.lock_hash
    snap = rj["inputs"]["preregistration"]
    assert (run / snap["path"]).read_text() == p.read_text()  # self-describing run
    # unregistered designer -> refused
    with pytest.raises(ValueError, match="not registered"):
        run_bench(
            SUITE_DIR,
            runs_dir=tmp_path,
            run_id="pr2",
            designers=["deterministic-template"],
            prereg_path=p,
        )
    # tampering after lock -> refused
    p.write_text(p.read_text().replace("title: t", "title: changed"))
    with pytest.raises(ValueError, match="changed after locking"):
        load_preregistration(p)


def test_preregistration_detects_suite_change(tmp_path, suite):
    dst = tmp_path / "suite"
    shutil.copytree(SUITE_DIR, dst)
    p = tmp_path / "prereg.yaml"
    p.write_text(yaml.safe_dump(_prereg(load_suite(dst)).model_dump(mode="json")))
    lock_preregistration(p)
    (dst / "suite.yaml").write_text(
        (dst / "suite.yaml")
        .read_text()
        .replace("detection_threshold: 0.1", "detection_threshold: 0.2")
    )
    with pytest.raises(ValueError, match="deviates"):
        run_bench(
            dst, runs_dir=tmp_path, run_id="x", designers=["kestrel-composer-v0"], prereg_path=p
        )
