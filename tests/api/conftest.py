"""Fixtures for the local API: a temp runs dir with hand-built, schema-valid runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kestrel.models import (
    AgentRunResult,
    DataSource,
    DesignOutcome,
    DesignStatus,
    EvalTask,
    EvaluationArtifact,
    GenerationRecord,
    GraderKind,
    GraderSpec,
    MetricResult,
    MetricStatus,
    TaskResult,
)
from kestrel.models.results import GradeStatus
from kestrel.models.run import AgentRunsManifest, BenchRun


def make_artifact(case_id: str = "case-a", designer: str = "des-a") -> EvaluationArtifact:
    return EvaluationArtifact(
        case_id=case_id,
        title="t",
        tasks=[
            EvalTask(
                prompt="What is 2+2?",
                reference="4",
                grader=GraderSpec(kind=GraderKind.EXACT_MATCH),
            )
        ],
        sources=[DataSource(source_id="s", kind="pool", uri="pools/x.yaml", revision="sha256:0")],
        generation=GenerationRecord(designer=designer, designer_version="0"),
    )


def make_run_dict(run_id: str = "run-a", **overrides: Any) -> dict[str, Any]:
    outcomes = [
        DesignOutcome(
            designer="des-a",
            case_id="case-a",
            status=DesignStatus.SUPPORTED,
            artifact_path="artifacts/case-a/des-a.json",
        ),
        DesignOutcome(
            designer="des-b", case_id="case-a", status=DesignStatus.UNSUPPORTED, reason="no key"
        ),
    ]
    metric = MetricResult(
        metric_id="integrity.schema_valid",
        metric_version="1",
        dimension="integrity",
        method="objective",
        status=MetricStatus.COMPUTED,
        value=1.0,
        higher_is_better=True,
    )
    run: dict[str, Any] = {
        "run_id": run_id,
        "created": "2026-01-01T00:00:00+00:00",
        "suite": {
            "suite_id": "fixture-suite",
            "version": "0.0.1",
            "provenance": "synthetic_fixture",
            "fingerprint": "sha256:abc",
            "cases": {"case-a": {"split": "dev", "area": "a", "domain": "d"}},
            "variants": [],
            "variant_set": None,
            "agent": None,
            "agent_spec_hash": None,
            "detection_threshold": 0.1,
        },
        "config": {
            "suite_path": "suite",
            "designers": ["des-a", "des-b"],
            "split": "all",
            "case_ids": ["case-a"],
            "seed": 0,
            "allow_paid_api": False,
            "run_variants": True,
            "aggregation": None,
            "designer_info": {},
        },
        "environment": {
            "kestrel_version": "test",
            "python": "3.12",
            "platform": "test",
            "git_commit": None,
        },
        "inputs": {
            "suite_manifest": {
                "path": "inputs/suite.yaml",
                "source": "suite.yaml",
                "sha256": "sha256:0",
            },
            "cases": {
                "case-a": {
                    "path": "inputs/cases/case-a.yaml",
                    "source": "cases/case-a.yaml",
                    "sha256": "sha256:1",
                }
            },
        },
        "outcomes": [o.model_dump(mode="json") for o in outcomes],
        "metrics": {"case-a": {"des-a": [metric.model_dump(mode="json")]}},
        "detections": {},
        "aggregates": {},
        "caveats": [{"id": "fixture", "text": "fixture caveat"}],
    }
    # Normalise through the backend model so fixtures are exactly what run_bench writes.
    run = BenchRun.model_validate(run).model_dump(mode="json")
    run.update(overrides)
    return run


def make_v2_run_dict(run_id: str = "run-v2") -> dict[str, Any]:
    """The same run as a pre-M3.5 v2 file (no caveats/inputs; git_commit 'HEAD')."""
    run = make_run_dict(run_id)
    for k in ("inputs", "caveats", "migrated_from"):
        run.pop(k)
    run["schema_version"] = "kestrel.bench_run/v2"
    run["environment"]["git_commit"] = "HEAD"
    return run


def make_agent_run(name: str, score: float) -> AgentRunResult:
    return AgentRunResult(
        agent_name=name,
        agent_version="0",
        artifact_id=make_artifact().artifact_id,
        results=[
            TaskResult(task_id="t1", status=GradeStatus.GRADED, score=score, passed=score > 0)
        ],
    )


def write_run(runs_dir: Path, run_id: str = "run-a", **overrides: Any) -> Path:
    d = runs_dir / run_id
    (d / "artifacts" / "case-a").mkdir(parents=True, exist_ok=True)
    (d / "run.json").write_text(json.dumps(make_run_dict(run_id, **overrides)))
    (d / "report.md").write_text(f"# Run {run_id}\n\n## Caveats\n\n- fixture\n")
    (d / "artifacts" / "case-a" / "des-a.json").write_text(make_artifact().model_dump_json())
    adir = d / "agent_runs" / "case-a" / "des-a"
    adir.mkdir(parents=True, exist_ok=True)
    (adir / "reference.json").write_text(make_agent_run("ref", 1.0).model_dump_json())
    (adir / "variant__drop_x.json").write_text(make_agent_run("var", 0.0).model_dump_json())
    manifest = AgentRunsManifest(
        case_id="case-a",
        designer="des-a",
        artifact_id=make_artifact().artifact_id,
        reference="reference.json",
        variants={"drop:x": "variant__drop_x.json"},
    )
    (adir / "manifest.json").write_text(manifest.model_dump_json())
    return d


@pytest.fixture
def runs_dir(tmp_path: Path) -> Path:
    root = tmp_path / "runs"
    root.mkdir()
    write_run(root, "run-a")
    # A secret next to (outside) the runs dir that traversal must never reach.
    (tmp_path / "secret.json").write_text('{"token": "do-not-serve"}')
    return root


# ---------------------------------------------------------------- workspace fixtures
ACTOR = "expert:tester"
FIXTURE_SUITE = Path(__file__).resolve().parents[2] / "src/kestrel/examples/design_bench"


@pytest.fixture
def workspace_dir(tmp_path: Path) -> Path:
    """A workspace holding a copy of the (synthetic) design-bench suite, outside any checkout."""
    from kestrel.api.workspace import Workspace, init_workspace

    root = init_workspace(tmp_path / "ws")
    Workspace(root).new_suite(FIXTURE_SUITE, "bench")
    return root


@pytest.fixture
def variants_rel() -> str:
    return "suites/bench/variants/toy-science-agent.variants.yaml"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """API tests are offline: any non-loopback connect attempt fails the test."""
    import socket

    real = socket.socket.connect

    def guarded(self: socket.socket, address: object) -> None:
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError(f"network access attempted in an offline test: {address!r}")
        return real(self, address)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", guarded)
