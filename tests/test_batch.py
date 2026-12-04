from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.text import Text
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.execution.batch import (
    batch_stop_reason,
    item_from_result,
    new_experiment_run,
    scalar_stats,
    summarize_batch,
)
from kestrel.models import AgentResponse, AgentRunResult, AgentRunStatus, GradeStatus, TaskResult
from kestrel.models.usage import CostAmount, CostKind, TokenCounts, UsageSnapshot


def _run(score: float | None, cost: float, tokens: int, elapsed: float) -> AgentRunResult:
    return AgentRunResult(
        agent_name="toy-science-agent",
        agent_version="0.1.0",
        artifact_id="a-test",
        results=[
            TaskResult(
                task_id="t1",
                status=(
                    GradeStatus.GRADED if score is not None else GradeStatus.UNGRADED_REQUIRES_JUDGE
                ),
                score=score,
                passed=True if score is not None else None,
            )
        ],
        status=AgentRunStatus.COMPLETE,
        usage=UsageSnapshot(
            elapsed_seconds=elapsed,
            tokens=TokenCounts(input=tokens, output=tokens, total=2 * tokens),
            cost=CostAmount(amount=cost, currency="USD", kind=CostKind.PROVIDER_OBSERVED),
        ),
    )


def test_scalar_stats_sample_stdev_and_missing() -> None:
    stats = scalar_stats([1.0, 3.0, None])
    assert stats.n == 2 and stats.n_missing == 1
    assert stats.mean == 2.0
    assert stats.min == 1.0 and stats.max == 3.0 and stats.range == 2.0
    assert stats.stdev is not None
    empty = scalar_stats([None, None])
    assert empty.n == 0 and empty.mean is None and empty.stdev is None


def test_summarize_batch_flags_disagreement() -> None:
    a = item_from_result(
        _run(1.0, 0.10, 100, 12.0),
        artifact="a.json",
        case_id="splice1-cerebellar-size",
        replicate=1,
        file_json_score=1.0,
        file_json_passed=True,
    )
    b = item_from_result(
        _run(None, 0.40, 400, 40.0),
        artifact="a.json",
        case_id="splice1-cerebellar-size",
        replicate=2,
        file_json_score=0.0,
        file_json_passed=False,
    )
    summary = summarize_batch([a, b], repeats=2)
    group = summary.groups[0]
    assert group.n == 2
    assert group.file_json_outcomes_agree is False
    assert group.n_distinct_file_json_scores == 2
    assert group.cost_amount.range == pytest.approx(0.30)
    assert group.token_subtotal.min == 200.0
    assert group.token_subtotal.max == 800.0


def test_batch_stop_reason_unknown_cost_is_not_under_budget() -> None:
    cheap = item_from_result(
        _run(1.0, 0.10, 100, 12.0),
        artifact="a.json",
        case_id="c",
        replicate=1,
    )
    assert batch_stop_reason(cheap, spent=0.0, max_batch_usd=1.0, stop_on_incomplete=True) is None
    assert (
        batch_stop_reason(cheap, spent=0.95, max_batch_usd=1.0, stop_on_incomplete=True)
        == "max_batch_usd"
    )
    missing = cheap.model_copy(update={"cost_amount": None})
    assert (
        batch_stop_reason(missing, spent=0.0, max_batch_usd=1.0, stop_on_incomplete=True)
        == "cost_unposted"
    )
    hung = cheap.model_copy(update={"status": "incomplete"})
    assert (
        batch_stop_reason(hung, spent=0.0, max_batch_usd=None, stop_on_incomplete=True)
        == "incomplete"
    )
    assert batch_stop_reason(hung, spent=0.0, max_batch_usd=None, stop_on_incomplete=False) is None


def _toy_artifact(path: Path, case_id: str) -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": "kestrel.evaluation_artifact/v2",
                "artifact_id": f"a-{case_id}",
                "case_id": case_id,
                "title": case_id,
                "constructs": [],
                "tasks": [
                    {
                        "task_id": "t-batch",
                        "construct_ids": [],
                        "family": "",
                        "construct_kind": "unknown",
                        "prompt": "unused",
                        "context": {},
                        "options": None,
                        "reference": "hi",
                        "grader": {"kind": "exact_match", "params": {}},
                        "required_tools": [],
                        "source": None,
                        "split": None,
                        "tags": [],
                    }
                ],
                "sources": [],
                "selection": None,
                "generation": {
                    "designer": "manual",
                    "designer_version": "batch-test",
                    "models": [],
                    "prompt_ids": [],
                    "sampling": {},
                    "wall_time_seconds": None,
                    "cost_usd": None,
                    "manual_interventions": None,
                    "notes": "",
                },
                "known_gaps": [],
                "recipe": None,
                "review": None,
                "extra": {},
            }
        ),
        encoding="utf-8",
    )


def _fixture_score(handoff_path, reference_path, meta):
    _fixture_preflight(reference_path, meta)
    passed = Path(handoff_path).read_bytes() == Path(reference_path).read_bytes()
    return {"score": float(passed), "passed": passed}


def _fixture_preflight(reference_path, meta):
    if meta.get("binding") != "fixture":
        raise ValueError("missing-fixture-binding")


_fixture_score.preflight = _fixture_preflight


@pytest.mark.parametrize("bound", [False, True])
def test_file_score_preflight_before_dispatch(tmp_path, monkeypatch, bound):
    monkeypatch.chdir(tmp_path)
    art = Path("case.json")
    _toy_artifact(art, "batch-case")
    fixture = json.loads(art.read_bytes())
    fixture["extra"] = {
        "score_fn": "tests.test_batch:_fixture_score",
        "reference_path": "reference.json",
    }
    if bound:
        fixture["tasks"][0]["grader"]["params"]["binding"] = "fixture"
    art.write_text(json.dumps(fixture))
    Path("reference.json").write_text("{}")
    Path("handoff.json").write_text("{}")
    submitted = []

    def execute(artifact, agent, **kwargs):
        submitted.append(artifact.artifact_id)
        result = _run(None, 0.01, 1, 1.0)
        result.results[0].response = AgentResponse(
            answer="", metadata={"handoff_path": "handoff.json"}
        )
        return result

    monkeypatch.setattr("kestrel.execution.run_artifact", execute)
    result = CliRunner().invoke(app, ["run-agent", "--artifact", str(art), "--out-dir", "out"])
    if bound:
        assert result.exit_code == 0, result.output
        assert len(submitted) == 1
        item = json.loads(Path("out/batch.json").read_bytes())["items"][0]
        assert (item["file_json_status"], item["file_json_score"], item["file_json_passed"]) == (
            "computed", 1.0, True
        )
    else:
        assert not submitted
        assert result.exit_code != 0
        assert "missing-fixture-binding" in result.output


@pytest.mark.parametrize(
    ("binding", "handoff", "expected"),
    [("fixture", False, "missing_label"), ("", True, "error"), ("fixture", True, "computed")],
)
def test_file_score_status_for_unavailable_and_failed_grades(tmp_path, binding, handoff, expected):
    from kestrel.metrics.file_json import score_files
    from kestrel.models import EvaluationArtifact

    path = tmp_path / "case.json"
    _toy_artifact(path, "case")
    artifact = EvaluationArtifact.model_validate_json(path.read_bytes())
    reference_path = tmp_path / "reference.json"
    reference_path.write_text("{}")
    handoff_path = tmp_path / "handoff.json"
    if handoff:
        handoff_path.write_text("[]")
    artifact.extra.update(
        score_fn="tests.test_batch:_fixture_score", reference_path=str(reference_path),
        binding=binding,
    )
    result = _run(None, 0.01, 1, 1.0)
    result.results[0].response = AgentResponse(
        answer="", metadata={"handoff_path": str(handoff_path)}
    )
    metric = score_files(artifact, result)
    assert metric.status == expected
    assert (metric.value, metric.evidence.get("passed")) == (
        (0.0, False) if expected == "computed" else (None, None)
    )


@pytest.mark.parametrize("explicit_handoff", [False, True])
def test_published_file_score_replays_without_staging(tmp_path, monkeypatch, explicit_handoff):
    from kestrel.metrics.file_json import score_files
    from kestrel.models import EvaluationArtifact, MetricStatus

    monkeypatch.chdir(tmp_path)
    art = Path("case.json")
    _toy_artifact(art, "batch-case")
    fixture = json.loads(art.read_bytes())
    fixture["extra"] = {
        "score_fn": "tests.test_batch:_fixture_score",
        "reference_path": str(tmp_path / "reference.json"),
        "binding": "fixture",
        "handoff_file": "handoff.json",
    }
    art.write_text(json.dumps(fixture))
    Path("reference.json").write_text("{}")
    staged = []

    def execute(artifact, agent, *, complete_log_root, **kwargs):
        agent.complete_log_dir = complete_log_root
        agent.last_session_id = "session"
        complete_log_root.mkdir(parents=True)
        (complete_log_root / "manifest.json").write_text('{"session_id":"session"}')
        (complete_log_root / "handoff.json").write_text("{}")
        result = _run(None, 0.01, 1, 1.0)
        metadata = {"kosmos_log_dir": str(complete_log_root)}
        if explicit_handoff:
            metadata["handoff_path"] = str(complete_log_root / "handoff.json")
        result.results[0].response = AgentResponse(answer="", metadata=metadata)
        result.usage.extra["kosmos_log_dir"] = str(complete_log_root)
        staged.append((complete_log_root, result, score_files(artifact, result)))
        return result

    monkeypatch.setattr("kestrel.mutations.resolve_agent", lambda *a, **kw: SimpleNamespace())
    monkeypatch.setattr("kestrel.execution.run_artifact", execute)
    result = CliRunner().invoke(app, ["run-agent", "--agent", "kosmos", "--artifact", str(art)])
    assert result.exit_code == 0, result.output
    staging, original, before = staged[0]
    assert not staging.exists()
    expected = (MetricStatus.COMPUTED, 1, True)
    assert (before.status, before.value, before.evidence["passed"]) == expected
    batch_path = next(Path("results/batches").glob("*/batch.json"))
    item = json.loads(batch_path.read_bytes())["items"][0]
    assert (item["file_json_score"], item["file_json_passed"]) == (1.0, True)
    artifact = EvaluationArtifact.model_validate_json(
        (batch_path.parent / "inputs/batch-case_r01.json").read_bytes()
    )
    provider = Path(item["complete_log"])
    assert score_files(artifact, original).status == MetricStatus.MISSING_LABEL
    recovered = score_files(artifact, original, complete_log_dir=provider)
    assert (recovered.status, recovered.value, recovered.evidence.get("passed")) == expected
    assert score_files(artifact, original).status == MetricStatus.MISSING_LABEL
    for path in (Path(item["result_path"]), provider.parent / "evaluation.json"):
        saved = AgentRunResult.model_validate_json(path.read_bytes())
        replay = score_files(artifact, saved)
        assert (replay.status, replay.value, replay.evidence.get("passed")) == expected
        assert saved.usage.extra["kosmos_log_dir"] == str(provider)
        if explicit_handoff:
            assert saved.results[0].response.metadata["handoff_path"] == str(
                provider / "handoff.json"
            )


def test_default_single_and_batch_are_catalogued(tmp_path: Path, monkeypatch) -> None:
    from kestrel.api.run_review import batch_results, run_review
    from kestrel.api.store import RunStore
    from kestrel.reviews.evidence import collect
    from kestrel.reviews.models import EvidenceSelection

    monkeypatch.chdir(tmp_path)
    art = tmp_path / "case.json"
    _toy_artifact(art, "batch-case")
    for extra in ([], ["--repeats", "2"]):
        result = CliRunner().invoke(app, ["run-agent", "--artifact", str(art), *extra])
        assert result.exit_code == 0, result.output
    runs = list(batch_results(tmp_path / "results"))
    assert len(runs) == 3
    assert len({key for key, *_ in runs}) == 3
    assert RunStore("results").list_runs() == []
    assert all(run_review(RunStore("results"), key, None)["nodes"] for key, *_ in runs)
    art.unlink()  # The catalog snapshot supplies task context even if the original is gone.
    for key, *_ in runs:
        items = collect(RunStore("results"), key, "lite", EvidenceSelection())
        assert items[0].context["prompt"] == "unused"


def test_cli_repeats_writes_batch_json(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    art = tmp_path / "case.json"
    _toy_artifact(art, "batch-case")
    out_dir = tmp_path / "out"
    result = CliRunner().invoke(
        app,
        ["run-agent", "--artifact", str(art), "--repeats", "2", "--out-dir", str(out_dir)],
    )
    assert result.exit_code == 0, result.output
    assert (out_dir / "batch-case_r01.json").is_file()
    assert (out_dir / "batch-case_r02.json").is_file()
    batch = json.loads((out_dir / "batch.json").read_text(encoding="utf-8"))
    assert batch["schema_version"] == "kestrel.batch_run/v1"
    assert batch["repeats"] == 2
    assert len(batch["items"]) == 2
    assert batch["groups"][0]["n"] == 2
    catalog = tmp_path / "results" / "batches" / "out"
    assert (catalog / "batch.json").is_file()
    assert (catalog / "batch-case_r01.json").is_file()


def test_cli_max_batch_usd_skips_remaining_when_cost_unposted(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    art = tmp_path / "case.json"
    _toy_artifact(art, "batch-case")
    out_dir = tmp_path / "out"
    result = CliRunner().invoke(
        app,
        [
            "run-agent",
            "--artifact",
            str(art),
            "--repeats",
            "3",
            "--out-dir",
            str(out_dir),
            "--max-batch-usd",
            "0.01",
        ],
    )
    assert result.exit_code == 0, result.output
    batch = json.loads((out_dir / "batch.json").read_text(encoding="utf-8"))
    assert batch["stopped_reason"] == "cost_unposted"
    assert batch["items"][0]["status"] == "complete"
    assert batch["items"][1]["status"] == "skipped_cost_unposted"
    assert batch["items"][2]["status"] == "skipped_cost_unposted"
    assert batch["groups"][0]["n"] == 1
    assert not (out_dir / "batch-case_r02.json").exists()


@pytest.mark.parametrize(
    "failure", ["once", "always", "setup_timeout", "dispatch", "cost_unposted"]
)
def test_grouped_required_handoff_attempts(tmp_path, monkeypatch, failure):
    from kestrel.api.run_review import batch_results, kosmos_records, run_review
    from kestrel.api.store import RunStore

    monkeypatch.chdir(tmp_path)
    art = Path("case.json")
    _toy_artifact(art, "batch-case")
    fixture = json.loads(art.read_bytes())
    fixture["extra"] = {"handoff_file": "stage.json", "freeze_files": ["stage.json"]}
    art.write_text(json.dumps(fixture))
    registration = Path("protocol.json")
    registration.write_text('{"purpose":"test"}')
    launched = []

    def execute(artifact, agent, *, complete_log_root, **kwargs):
        index = len(launched) + 1
        in_progress = json.loads((complete_log_root.parents[3] / "batch.json").read_bytes())
        assert in_progress["acquisition_state"] == "running"
        launched.append(index)
        setup_timeout = failure == "setup_timeout" and index == 1
        agent.setup_timed_out_before_dispatch = setup_timeout
        if not setup_timeout and failure != "dispatch":
            agent.last_session_id = f"session-{index}"
        else:
            agent.last_session_id = None
        agent.complete_log_dir = complete_log_root
        complete_log_root.mkdir(parents=True)
        log = {
            "session_id": agent.last_session_id,
            "project_id": f"p-{index}",
            "persona_id": "persona",
            "run_id": f"r{index}",
        }
        (complete_log_root / "manifest.json").write_text(json.dumps(log))
        if failure in {"once", "setup_timeout"} and index > 1:
            (complete_log_root / "stage.json").write_text('{"pending":[]}')
        result = _run(None, 0.10, 100, 12.0)
        result.artifact_id = artifact.artifact_id
        if setup_timeout or failure == "dispatch":
            result.status = AgentRunStatus.ERROR
            result.incomplete_reason = "dispatch failed without known disposition"
        else:
            result.results[0].response = AgentResponse(answer="")
        if setup_timeout or failure == "cost_unposted":
            result.usage.cost = None
        return result

    monkeypatch.setattr("kestrel.mutations.resolve_agent", lambda *a, **kw: SimpleNamespace())
    monkeypatch.setattr("kestrel.execution.run_artifact", execute)
    cmd = [
        "run-agent",
        "--artifact",
        str(art),
        "--agent",
        "kosmos",
        "--repeats",
        "2",
        "--require-handoff",
        "--max-replacement-attempts",
        "1",
        "--max-batch-usd",
        "1",
        "--project",
        "project",
        "--experiment",
        "study",
        "--experiment-run",
        "acquisition",
        "--experiment-registration",
        str(registration),
    ]
    if failure == "setup_timeout":
        cmd[cmd.index("--max-replacement-attempts") + 1] = "0"
    cmd.append("--continue-on-setup-timeout")
    result = CliRunner().invoke(app, cmd)
    assert result.exit_code == (0 if failure == "once" else 1), result.output
    root = tmp_path / "results"
    dir_ = root / "projects/project/experiments/study/runs/acquisition"
    assert f"acquisition={dir_.resolve()}" in result.output
    assert (dir_.parents[1] / "registration.json").read_bytes() == registration.read_bytes()
    batch = json.loads((dir_ / "batch.json").read_bytes())
    assert batch["repeats"] == 2
    assert batch["max_replacement_attempts"] == (0 if failure == "setup_timeout" else 1)
    statuses, stop, count = {
        "once": (["incomplete", "complete", "complete"], None, 3),
        "always": (["incomplete", "incomplete"], "incomplete", 2),
        "setup_timeout": (["error", "complete"], None, 2),
        "dispatch": (["error", "skipped_execution_error"], "execution_error", 1),
        "cost_unposted": (["incomplete", "skipped_cost_unposted"], "cost_unposted", 1),
    }[failure]
    assert [item["status"] for item in batch["items"]] == statuses
    assert batch["stopped_reason"] == stop and len(launched) == count
    assert batch["acquisition_state"] == ("published" if failure == "once" else "diagnostic")
    assert len({item["complete_log"] for item in batch["items"] if item["complete_log"]}) == count
    assert len(list(kosmos_records(root))) == count - int(failure in {"dispatch", "setup_timeout"})
    assert RunStore(root).list_runs() == []  # A grouped catalog is not a broken benchmark.
    runs = list(batch_results(root))
    assert len(runs) == count
    for key, path, item, _ in runs:
        assert key.startswith("batch:project:study:acquisition:")
        assert path.startswith("projects/project/experiments/study/runs/acquisition/attempts/")
        assert run_review(RunStore(root), key, None)["nodes"][0]["status"] == item.status
    assert CliRunner().invoke(app, cmd).exit_code != 0
    registration.write_text('{"purpose":"changed"}')
    cmd[cmd.index("acquisition")] = "another-acquisition"
    rejected = CliRunner().invoke(app, cmd)
    assert rejected.exit_code != 0 and "Registration differs" in rejected.output
    assert not (dir_.parent / "another-acquisition").exists()
    assert len(launched) == count


def test_acquisition_ids_are_dated_and_never_reused(tmp_path, monkeypatch):
    at = datetime(2026, 12, 1, 0, 7, 43, tzinfo=UTC)
    clock = SimpleNamespace(now=lambda tz: at.astimezone(tz))
    monkeypatch.setattr("kestrel.execution.batch.datetime", clock, raising=False)
    first = new_experiment_run(tmp_path, "project", "study-v03", None)
    second = new_experiment_run(tmp_path, "project", "study-v03", None)
    assert first == tmp_path / "projects/project/experiments/study-v03/runs/20261201T000743Z"
    assert second.name == "20261201T000743Z-02"
    explicit = new_experiment_run(tmp_path, "project", "study-v03", "registered-acquisition")
    assert explicit.name == "registered-acquisition"
    with pytest.raises(FileExistsError):
        new_experiment_run(tmp_path, "project", "study-v03", explicit.name)


def test_acquisition_catalog_and_confirmed_prune(tmp_path):
    def acquisition(name, state):
        path = new_experiment_run(tmp_path, "project", "study", name)
        (path / "batch.json").write_text(json.dumps({
            "repeats": 1, "acquisition_state": state, "spent_usd": 0.12,
            "items": [{"artifact": "a", "artifact_id": "a", "replicate": 1,
                       "status": "complete" if state == "published" else "incomplete"}],
        }))
        return path

    published = acquisition("completed", "published")
    diagnostic = acquisition("failed", "diagnostic")
    running = acquisition("active", "running")
    legacy = acquisition("legacy", None)
    runner = CliRunner()
    catalog = ["runs", "acquisitions", "--runs-dir", str(tmp_path)]
    assert [r["path"] for r in json.loads(runner.invoke(app, catalog).output)] == [str(published)]
    assert {r["state"] for r in json.loads(runner.invoke(app, [*catalog, "--all"]).output)} == {
        "published", "diagnostic", "running", "unclassified",
    }
    command = ["runs", "prune", "--runs-dir", str(tmp_path)]
    for path in [published, running, legacy, tmp_path]:
        assert runner.invoke(app, [*command, str(path)]).exit_code != 0
    command.append(str(diagnostic))
    (diagnostic / "evidence.json").write_text("{}")
    manifest = published / "manifest.json"
    relative = (diagnostic / "evidence.json").relative_to(tmp_path)
    manifest.write_text(json.dumps({"sources": {relative.as_posix(): "digest"}}))
    plan = json.loads(runner.invoke(app, command).output)
    assert plan["dependents"] == [str(manifest)] and plan["observed_usd"] == 0.12
    assert plan["attempts_without_posted_cost"] == 1 and diagnostic.is_dir()
    assert runner.invoke(app, [*command, "--approve", plan["approval_sha256"]]).exit_code != 0
    manifest.write_text("{}")
    assert runner.invoke(app, [*command, "--approve", plan["approval_sha256"]]).exit_code != 0
    ready = json.loads(runner.invoke(app, command).output)
    assert ready["dependents"] == [] and diagnostic.is_dir()
    (diagnostic / "late-log.json").write_text("{}")
    assert runner.invoke(app, [*command, "--approve", ready["approval_sha256"]]).exit_code != 0
    ready = json.loads(runner.invoke(app, command).output)
    result = runner.invoke(app, [*command, "--approve", ready["approval_sha256"]])
    assert result.exit_code == 0, result.output
    assert not diagnostic.exists() and all(p.is_dir() for p in [published, running, legacy])


def test_cli_schema_batch() -> None:
    result = CliRunner().invoke(app, ["schema", "batch"])
    assert result.exit_code == 0
    body = json.loads(result.output)
    assert body["properties"]["schema_version"]["default"] == "kestrel.batch_run/v1"


def test_cli_run_agent_help_lists_repeats() -> None:
    result = CliRunner().invoke(app, ["run-agent", "--help"])
    assert result.exit_code == 0
    output = Text.from_ansi(result.output).plain
    assert "--repeats" in output
    assert "--out-dir" in output
    assert "--max-batch-usd" in output
