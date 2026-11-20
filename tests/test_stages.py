"""Handoff schema, stage graph, freeze/promote, non-inferiority. No Edison, no network."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.examples.stage_splice.agents import StageOneWriter, StageTwoReader
from kestrel.execution.attachments import query_context
from kestrel.execution.runner import run_artifact, task_input
from kestrel.models import (
    HANDOFF_SCHEMA_VERSION,
    STAGE_GRAPH_SCHEMA_VERSION,
    AgentRunResult,
    EvalTask,
    EvaluationArtifact,
    GenerationRecord,
    GraderSpec,
    GradeStatus,
    HandoffManifest,
    HandoffOutput,
    StageGraph,
    StageSpec,
    TaskResult,
)
from kestrel.models.handoff import load_stage_graph
from kestrel.models.usage import Completeness, CostAmount, CostKind, UsageSnapshot, UsageSource
from kestrel.stages import (
    decide_non_inferiority,
    freeze_stage,
    promote_stage,
)
from kestrel.stages.non_inferiority import NonInferiorityOutcome, decide_from_scores
from kestrel.stages.promote import HANDOFF_FILENAME
from tests.conftest import FIXTURES, SUITE_DIR

ROOT = Path(__file__).resolve().parents[1]


def _artifact(prompt: str = "write the ledger", reference: str = "ok") -> EvaluationArtifact:
    return EvaluationArtifact(
        case_id="toy-splice",
        tasks=[
            EvalTask(
                prompt=prompt,
                grader=GraderSpec(kind="exact_match"),
                reference=reference,
            )
        ],
        generation=GenerationRecord(designer="manual", designer_version="stage-splice-toy"),
    )


def _graph(**kw) -> StageGraph:
    data = {
        "schema_version": STAGE_GRAPH_SCHEMA_VERSION,
        "epsilon": 0.05,
        "stages": [
            {
                "stage_id": "stage_a",
                "artifact": "artifacts/stage_a.json",
                "consumes": [],
                "produces": ["ledger.json"],
            },
            {
                "stage_id": "stage_b",
                "artifact": "artifacts/stage_b.json",
                "consumes": ["ledger.json"],
                "produces": [],
            },
        ],
    }
    data.update(kw)
    return StageGraph.model_validate(data)


def _snap(*, cost: float | None = 1.0, elapsed: float | None = 2.0) -> UsageSnapshot:
    kw: dict = {
        "source": UsageSource.PROVIDER_OBSERVED,
        "completeness": Completeness.COMPLETE,
        "elapsed_seconds": elapsed,
    }
    if cost is not None:
        kw["cost"] = CostAmount(amount=cost, currency="USD", kind=CostKind.ESTIMATE)
    return UsageSnapshot(**kw)


def _arm(score: float | None, usage: UsageSnapshot | None = None) -> AgentRunResult:
    results = []
    if score is not None:
        results.append(
            TaskResult(task_id="t1", status=GradeStatus.GRADED, score=score, passed=score >= 1.0)
        )
    return AgentRunResult(
        agent_name="toy",
        agent_version="0",
        artifact_id="a",
        results=results,
        usage=usage,
    )


def test_handoff_rejects_extra_fields_and_claim_shaped_extra():
    man = HandoffManifest(
        producer="stage-one-echo",
        stage_id="stage_a",
        run_id="r1",
        outputs=[HandoffOutput(name="ledger.json")],
        n_completed=2,
        n_pending=0,
        extra={"n_genes": 3},
    )
    assert man.schema_version == HANDOFF_SCHEMA_VERSION
    raw = man.model_dump(mode="json") | {"query_text": "find genes"}
    with pytest.raises(ValidationError):
        HandoffManifest.model_validate(raw)
    with pytest.raises(ValidationError):
        HandoffManifest.model_validate(
            man.model_dump(mode="json") | {"extra": {"ledger": {"gene": "X"}}}
        )


def test_stage_graph_requires_consumes_and_epsilon_when_staged():
    with pytest.raises(ValidationError):
        StageSpec.model_validate({"stage_id": "s", "artifact": "a.json", "produces": ["x.json"]})
    with pytest.raises(ValidationError):
        StageGraph.model_validate(
            {
                "schema_version": STAGE_GRAPH_SCHEMA_VERSION,
                "stages": [
                    {
                        "stage_id": "stage_a",
                        "artifact": "a.json",
                        "consumes": [],
                        "produces": ["ledger.json"],
                    }
                ],
            }
        )
    empty = StageGraph.model_validate({"schema_version": STAGE_GRAPH_SCHEMA_VERSION, "stages": []})
    assert empty.stages == [] and empty.epsilon is None
    with pytest.raises(ValidationError):
        StageGraph.model_validate(
            {
                "schema_version": STAGE_GRAPH_SCHEMA_VERSION,
                "epsilon": 0.1,
                "stages": [
                    {
                        "stage_id": "stage_a",
                        "artifact": "a.json",
                        "consumes": ["prior.json"],
                        "produces": ["ledger.json"],
                    }
                ],
            }
        )


def test_existing_suite_has_no_stages():
    from kestrel.benchmarks import load_suite

    suite = load_suite(SUITE_DIR)
    assert suite.stage_graph is None
    assert suite.manifest.epsilon is None


def test_load_toy_stage_suite():
    from kestrel.benchmarks import load_suite

    suite = load_suite(FIXTURES / "stage_splice")
    assert suite.stage_graph is not None
    assert suite.stage_graph.epsilon == 0.05
    assert [s.stage_id for s in suite.stage_graph.stages] == ["stage_a", "stage_b"]
    assert suite.manifest.epsilon == 0.05


def test_schema_cli_handoff_and_stage_graph():
    runner = CliRunner()
    h = runner.invoke(app, ["schema", "handoff"])
    assert h.exit_code == 0
    assert HANDOFF_SCHEMA_VERSION in h.stdout
    assert "n_completed" in h.stdout
    assert "query_text" not in h.stdout
    g = runner.invoke(app, ["schema", "stage-graph"])
    assert g.exit_code == 0
    assert STAGE_GRAPH_SCHEMA_VERSION in g.stdout
    assert "consumes" in g.stdout
    n = runner.invoke(app, ["schema", "non-inferiority"])
    assert n.exit_code == 0
    assert "rejected_quality" in n.stdout


def test_freeze_promote_rewrites_attachments_and_strips_query_paths(tmp_path):
    graph = _graph()
    log_dir = tmp_path / "logs" / "r1"
    art_a = _artifact()
    agent = StageOneWriter(run_id="r1")
    run_artifact(art_a, agent, complete_log_root=tmp_path / "logs", run_id="r1")
    assert (log_dir / "ledger.json").is_file()
    freeze = tmp_path / "data" / "handoff_freeze"
    art_b = _artifact(prompt="read the ledger")
    frozen, promoted = promote_stage(log_dir, graph, "stage_a", freeze, art_b)
    assert frozen.outputs[0].sha256 and frozen.outputs[0].sha256.startswith("sha256:")
    assert (freeze / "stage_a" / "ledger.json").is_file()
    assert promoted is not None
    atts = promoted.tasks[0].context["attachments"]
    assert atts[0]["name"] == "ledger.json"
    assert Path(atts[0]["path"]).is_file()
    ctx = query_context(task_input(promoted.tasks[0]))
    assert "attachments" not in ctx
    dumped = json.dumps(ctx)
    assert "handoff_freeze" not in dumped


def test_toy_two_stage_loop_and_non_inferiority(tmp_path):
    graph = load_stage_graph(FIXTURES / "stage_splice" / "stages.yaml")
    logs = tmp_path / "logs"
    freeze = tmp_path / "freeze"
    art_a = _artifact()
    ref_one = StageOneWriter(cost=1.0, elapsed=2.0, run_id="ref")
    run_a = run_artifact(art_a, ref_one, complete_log_root=logs, run_id="ref")
    assert run_a.mean_score() == 1.0
    art_b = _artifact(prompt="read the ledger")
    _, promoted = promote_stage(logs / "ref", graph, "stage_a", freeze, art_b)
    assert promoted is not None
    ref_two = StageTwoReader(cost=1.0, elapsed=2.0)
    cheap = StageTwoReader(cost=0.4, elapsed=0.8)
    ref_run = run_artifact(promoted, ref_two)
    cheap_run = run_artifact(promoted, cheap)
    assert run_a.mean_score() == 1.0
    assert ref_run.mean_score() == cheap_run.mean_score() == 1.0
    accepted = decide_non_inferiority(
        ref_run, cheap_run, epsilon=graph.epsilon, resource=graph.resource
    )
    assert accepted.outcome == NonInferiorityOutcome.ACCEPTED

    worse = StageTwoReader(cost=0.1, elapsed=0.2, wrong=True)
    worse_run = run_artifact(promoted, worse)
    assert worse_run.mean_score() == 0.0
    rejected = decide_non_inferiority(
        ref_run, worse_run, epsilon=graph.epsilon, resource=graph.resource
    )
    assert rejected.outcome == NonInferiorityOutcome.REJECTED_QUALITY


def test_non_inferiority_outcomes():
    ref = _arm(1.0, _snap(cost=2.0, elapsed=10.0))
    with pytest.raises(TypeError):
        decide_non_inferiority(ref, ref)  # epsilon is required
    ok = decide_from_scores(
        reference_score=1.0,
        candidate_score=0.96,
        reference_usage=_snap(cost=2.0, elapsed=10.0),
        candidate_usage=_snap(cost=1.0, elapsed=4.0),
        epsilon=0.05,
    )
    assert ok.outcome == NonInferiorityOutcome.ACCEPTED
    eq_cost = decide_non_inferiority(ref, _arm(1.0, _snap(cost=2.0, elapsed=4.0)), epsilon=0.05)
    assert eq_cost.outcome == NonInferiorityOutcome.REJECTED_RESOURCE
    no_usage = decide_non_inferiority(ref, _arm(1.0, None), epsilon=0.05)
    assert no_usage.outcome == NonInferiorityOutcome.NO_DATA
    no_score = decide_from_scores(
        reference_score=1.0,
        candidate_score=None,
        reference_usage=_snap(),
        candidate_usage=_snap(cost=0.1, elapsed=0.1),
        epsilon=0.05,
    )
    assert no_score.outcome == NonInferiorityOutcome.NO_DATA
    cost_only = decide_from_scores(
        reference_score=1.0,
        candidate_score=1.0,
        reference_usage=_snap(cost=2.0, elapsed=None),
        candidate_usage=_snap(cost=1.0, elapsed=None),
        epsilon=0.0,
        resource=["cost"],
    )
    assert cost_only.outcome == NonInferiorityOutcome.ACCEPTED


def test_cli_promote_and_decide(tmp_path):
    graph_path = FIXTURES / "stage_splice" / "stages.yaml"
    logs = tmp_path / "logs"
    freeze = tmp_path / "freeze"
    art_a = _artifact()
    run_artifact(art_a, StageOneWriter(run_id="cli"), complete_log_root=logs, run_id="cli")
    art_b_path = tmp_path / "stage_b.json"
    art_b_path.write_text(_artifact(prompt="read the ledger").model_dump_json(indent=2))
    out_art = tmp_path / "promoted.json"
    runner = CliRunner()
    p = runner.invoke(
        app,
        [
            "stages",
            "promote",
            "--log-dir",
            str(logs / "cli"),
            "--graph",
            str(graph_path),
            "--stage",
            "stage_a",
            "--artifact",
            str(art_b_path),
            "--out",
            str(out_art),
            "--freeze-dir",
            str(freeze),
        ],
    )
    assert p.exit_code == 0, p.output
    promoted = EvaluationArtifact.model_validate_json(out_art.read_text())
    assert promoted.tasks[0].context["attachments"][0]["name"] == "ledger.json"

    ref = _arm(1.0, _snap(cost=2.0, elapsed=10.0))
    cand = _arm(1.0, _snap(cost=1.0, elapsed=4.0))
    ref_p = tmp_path / "ref.json"
    cand_p = tmp_path / "cand.json"
    ref_p.write_text(ref.model_dump_json())
    cand_p.write_text(cand.model_dump_json())
    d = runner.invoke(
        app,
        [
            "stages",
            "decide",
            "--reference",
            str(ref_p),
            "--candidate",
            str(cand_p),
            "--epsilon",
            "0.05",
        ],
    )
    assert d.exit_code == 0, d.output
    assert "accepted" in d.stdout


def test_stages_package_does_not_import_edison_client():
    stage_root = ROOT / "src" / "kestrel" / "stages"
    example_root = ROOT / "src" / "kestrel" / "examples" / "stage_splice"
    for path in list(stage_root.rglob("*.py")) + list(example_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "edison" not in alias.name
            if isinstance(node, ast.ImportFrom) and node.module:
                assert "edison" not in node.module


def test_freeze_checksum_mismatch(tmp_path):
    graph = _graph()
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    (log_dir / "ledger.json").write_text('{"status": "ok"}\n')
    man = HandoffManifest(
        producer="x",
        stage_id="stage_a",
        run_id="r",
        outputs=[HandoffOutput(name="ledger.json", sha256="sha256:" + "0" * 64)],
        n_completed=1,
        n_pending=0,
    )
    (log_dir / HANDOFF_FILENAME).write_text(man.model_dump_json())
    with pytest.raises(ValueError, match="does not match"):
        freeze_stage(log_dir, graph, "stage_a", tmp_path / "freeze")
