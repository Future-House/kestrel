from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.execution.batch import (
    batch_stop_reason,
    item_from_result,
    scalar_stats,
    summarize_batch,
)
from kestrel.models import AgentRunResult, AgentRunStatus, GradeStatus, TaskResult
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
    runs = list(batch_results(tmp_path / "runs"))
    assert len(runs) == 3
    assert len({key for key, *_ in runs}) == 3
    assert all(run_review(RunStore("runs"), key, None)["nodes"] for key, *_ in runs)
    art.unlink()  # The catalog snapshot supplies task context even if the original is gone.
    for key, *_ in runs:
        items = collect(RunStore("runs"), key, "lite", EvidenceSelection())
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
    catalog = tmp_path / "runs" / "batches" / "out"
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


def test_cli_schema_batch() -> None:
    result = CliRunner().invoke(app, ["schema", "batch"])
    assert result.exit_code == 0
    body = json.loads(result.output)
    assert body["properties"]["schema_version"]["default"] == "kestrel.batch_run/v1"


def test_cli_run_agent_help_lists_repeats() -> None:
    result = CliRunner().invoke(app, ["run-agent", "--help"])
    assert result.exit_code == 0
    assert "--repeats" in result.output
    assert "--out-dir" in result.output
    assert "--max-batch-usd" in result.output
