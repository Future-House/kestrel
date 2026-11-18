import pytest
from pydantic import ValidationError

from kestrel.models import (
    Construct,
    DesignRequest,
    EvalTask,
    EvaluationArtifact,
    GenerationRecord,
    GraderSpec,
    SourceRef,
    compute_task_id,
    stable_hash,
)
from kestrel.models.validate import semantic_errors, validate_artifact_json


def _task(prompt="Q?", **kw):
    return EvalTask(prompt=prompt, grader=GraderSpec(kind="exact_match"), reference="a", **kw)


def test_stable_hash_is_unambiguous_and_deterministic():
    assert stable_hash("ab", "c") != stable_hash("a", "bc")
    assert stable_hash({"b": 1, "a": 2}) == stable_hash({"a": 2, "b": 1})


def test_task_id_is_content_derived():
    a = _task(source=SourceRef(source_id="pool:x", original_item_id="1"))
    b = _task(source=SourceRef(source_id="pool:x", original_item_id="1"))
    c = _task(source=SourceRef(source_id="pool:x", original_item_id="2"))
    assert a.task_id == b.task_id == compute_task_id(a)
    assert a.task_id != c.task_id


def test_artifact_rejects_unknown_fields_and_roundtrips():
    art = EvaluationArtifact(
        case_id="c",
        tasks=[_task()],
        generation=GenerationRecord(designer="b", designer_version="1"),
    )
    again, errors = validate_artifact_json(art.model_dump_json())
    assert errors == [] and again == art
    bad = art.model_dump(mode="json") | {"surprise": 1}
    with pytest.raises(ValidationError):
        EvaluationArtifact.model_validate(bad)


def test_semantic_errors_detect_dangling_references():
    art = EvaluationArtifact(
        case_id="c",
        constructs=[Construct(id="c1", name="x")],
        tasks=[_task(construct_ids=["nope"]), _task("Q2?", options=["only"])],
        generation=GenerationRecord(designer="b", designer_version="1"),
    )
    errs = semantic_errors(art)
    assert any("undeclared constructs" in e for e in errs)
    assert any("fewer than two options" in e for e in errs)


def test_invalid_json_reports_errors():
    art, errs = validate_artifact_json('{"case_id": "c"}')
    assert art is None and any("generation" in e for e in errs)


def test_design_request_validation(suite):
    raw = suite.cases[0].model_dump(mode="json")
    with pytest.raises(ValidationError):
        DesignRequest.model_validate(raw | {"schema_version": "kestrel.design_request/v999"})
    dup = raw | {"required_capabilities": raw["required_capabilities"] * 2}
    with pytest.raises(ValidationError):
        DesignRequest.model_validate(dup)


def test_legacy_v1_artifact_and_request_migrate():
    from kestrel.benchmarks import load_case
    from kestrel.models import ARTIFACT_SCHEMA_VERSION, DESIGN_REQUEST_SCHEMA_VERSION
    from kestrel.models.validate import validate_artifact_file
    from tests.conftest import FIXTURES

    art, errs = validate_artifact_file(FIXTURES / "legacy" / "artifact_v1.json")
    assert not errs and art.schema_version == ARTIFACT_SCHEMA_VERSION
    assert art.generation.designer == "kestrel-composer-v0"
    import json

    raw = json.loads((FIXTURES / "legacy" / "artifact_v1.json").read_text())
    assert art.artifact_id == raw["artifact_id"]  # ids are stable across the migration
    req = load_case(FIXTURES / "legacy" / "design_request_v1.yaml")
    assert req.schema_version == DESIGN_REQUEST_SCHEMA_VERSION and req.agent_spec is None


def test_generated_provenance_requires_generator():
    from kestrel.models import DataSource

    with pytest.raises(ValidationError, match="generator"):
        DataSource(source_id="g", kind="generated", uri="x", provenance="generated")
    s = DataSource(
        source_id="g",
        kind="generated",
        uri="x",
        provenance="generated",
        generator={"model": "m", "prompt_id": "p"},
    )
    assert s.expert_reviewed is None


def test_generated_unreviewed_metric(suite, ctx):
    from kestrel.designers import ComposerV0Designer
    from kestrel.metrics import MetricContext, compute_metrics
    from kestrel.models import DesignOutcome
    from tests.conftest import case

    req = case(suite, "dev-lit-evidence")
    art = ComposerV0Designer().design(req, ctx)
    src = art.sources[0].model_copy(
        update={"provenance": "generated", "generator": {"model": "m", "prompt_id": "p"}}
    )
    art = art.model_copy(update={"sources": [src]})
    out = DesignOutcome(designer="x", case_id=req.case_id, status="supported")
    ms = {m.metric_id: m for m in compute_metrics(MetricContext(req, out, art))}
    assert ms["integrity.generated_unreviewed_rate"].value == 1.0


def test_deprecated_baselines_module_still_works():
    import importlib
    import warnings

    import kestrel.baselines as b

    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        importlib.reload(b)
    assert any("deprecated" in str(x.message) for x in w)
    from kestrel.designers import EvalDesigner

    assert (
        b.BaselineAdapter is EvalDesigner and b.KestrelComposerBaseline().info.kind == "rule_based"
    )
