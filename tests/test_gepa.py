from pathlib import Path

import pytest

from kestrel.integrations.gepa import development_evaluator, optimize_text
from kestrel.models import MetricResult, MetricStatus


def metric(name: str, value: float | None, status=MetricStatus.COMPUTED) -> MetricResult:
    return MetricResult(
        metric_id=name,
        metric_version="1",
        dimension=name,
        method="objective",
        status=status,
        value=value,
        detail="private reference text",
        evidence={"reference": "answer-key-canary"},
    )


def test_development_feedback_releases_only_declared_fields():
    calls = []

    def evaluate(prompt, case):
        calls.append((prompt, case))
        return [metric("attribution", 0), metric("format", 1), metric("private", 1)]

    evaluator = development_evaluator(
        {"dev": evaluate},
        minimums={"attribution": 1, "format": 1},
        corrections={"attribution": "Quote the sentence containing the measurement."},
    )
    score, info = evaluator("a prompt", "dev")
    assert score == 0
    assert info["checks"]["attribution"] == {
        "status": "computed",
        "value": 0,
        "minimum": 1,
        "passed": False,
        "correction": "Quote the sentence containing the measurement.",
    }
    assert info["checks"]["format"]["passed"] is True
    assert all(word not in str(info) for word in ("private", "answer-key-canary"))
    with pytest.raises(KeyError):
        evaluator("a prompt", "confirmation")
    assert calls == [("a prompt", "dev")]


@pytest.mark.parametrize(
    "metrics",
    [
        [],
        [metric("a", 1, MetricStatus.ERROR)],
        [metric("a", None, MetricStatus.MISSING_LABEL)],
        [metric("a", None)],
        [metric("a", float("nan"))],
    ],
)
def test_unavailable_metric_never_earns_reward(metrics):
    evaluator = development_evaluator({"dev": lambda *_: metrics}, minimums={"a": 1})
    score, info = evaluator("", "dev")
    assert score == 0
    assert info["checks"]["a"]["value"] is None
    assert info["checks"]["a"]["passed"] is None


def test_reflector_only_receives_reviewed_feedback():
    pytest.importorskip("gepa")
    from gepa.optimize_anything import log

    calls = []

    def evaluate(prompt, case):
        calls.append((prompt, case))
        log("unreviewed-log-canary")
        return [metric("attribution", float(prompt == "repair"))]

    def reflect(feedback):
        assert "Review attribution." in feedback
        assert "unreviewed-log-canary" not in feedback
        assert "answer-key-canary" not in feedback
        return "```\nrepair\n```"

    result = optimize_text(
        "baseline",
        {"dev": evaluate},
        minimums={"attribution": 1},
        corrections={"attribution": "Review attribution."},
        reflection_lm=reflect,
        max_evaluations=8,
        max_proposals=1,
    )
    assert result.best_candidate == "repair"
    assert 1 < len(calls) <= 8
    assert {case for _, case in calls} == {"dev"}


def test_offline_loop_preserves_packages_and_checks_confirmation(tmp_path: Path):
    pytest.importorskip("gepa")
    from examples.evidence_extraction.improvement import run_improvement

    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    report = run_improvement(alias / "review")
    assert report["eligible_for_review"] is True
    assert report["promotion"] == "not promoted"
    dev = report["development"]
    assert dev["baseline"]["reward"] == 0
    assert dev["baseline"]["checks"]["evidence_quote"]["passed"] is False
    assert dev["candidate"]["reward"] == 1
    assert dev["neutral"]["checks"] == dev["candidate"]["checks"]
    assert report["confirmation"]["candidate"]["reward"] == 1
    assert report["confirmation"]["baseline"]["reward"] == 0
    assert report["confirmation"]["downstream"]["candidate"] is True
    assert report["confirmation"]["downstream"]["baseline"] is False
    assert not any("confirmation" in str(row) for row in report["optimization_evaluations"])
    assert report["optimization_evaluations"]
    assert report["artifacts"]["baseline"] != report["artifacts"]["candidate"]
    assert (tmp_path / "review/report.md").is_file()
    with pytest.raises(FileExistsError):
        run_improvement(tmp_path / "review")
