import json
import os
from dataclasses import replace

import pytest
from typer.testing import CliRunner

from kestrel.models.observation import Observation, ObservedSession, RecordRef
from kestrel.models.usage import CostAmount, CostKind, TokenCounts, UsageSnapshot
from kestrel.usage.accounting import AdvisoryBudget, ResourceReport, summarize_resources
from kestrel.usage.cli import app
from kestrel.usage.efficiency import diagnose_efficiency, render_resources
from kestrel.usage.trajectory import summarize_pi_observations


def observation(identifier="a", *, usage=True, **kwargs):
    return Observation(
        id=identifier,
        parent_id=None,
        record=RecordRef(line=2, sha256=identifier),
        kind="assistant",
        usage=UsageSnapshot(snapshot_id=identifier, tokens=TokenCounts(total=10))
        if usage
        else None,
        **kwargs,
    )


def session(*observations, identifier="session", partial=False):
    return ObservedSession(
        source_format="pi_session/v3",
        session_id=identifier,
        source_path="/private/session",
        source_prefix_sha256="prefix",
        complete_lines=len(observations) + 1,
        ignored_partial_tail=partial,
        observations=list(observations),
    )


def test_cli_does_not_aggregate_a_fork_with_copied_history(tmp_path):
    from kestrel.cli import app as kestrel

    paths = [tmp_path / name for name in ("original.jsonl", "fork.jsonl")]
    for i, path in enumerate(paths):
        header = {"type": "session", "version": 3, "id": str(i)}
        if i:
            header["parentSession"] = str(paths[0])
        path.write_text(json.dumps(header) + "\n")
    runner = CliRunner()
    rejected = runner.invoke(kestrel, ["usage", *(str(p) for p in paths)])
    assert rejected.exit_code == 2
    assert "double-counting" in rejected.stderr
    recovered = runner.invoke(kestrel, ["usage", str(paths[1]), "--json"])
    assert recovered.exit_code == 0
    assert json.loads(recovered.stdout)["sessions"] == 1


def test_summary_missing_usage_is_not_complete_coverage():
    a = observation()
    a.usage.cost = CostAmount(amount=0, currency="USD", kind=CostKind.PROVIDER_OBSERVED)
    result = summarize_pi_observations([a, observation("b", usage=False)], budget_usd=1)
    assert result.assistant_messages == 2
    assert result.assistant_messages_without_cost == 1
    assert result.assistant_tokens.total is None
    assert result.budget_status == "indeterminate"


def test_summary_cost_requires_amount_currency_and_basis():
    a = observation()
    a.usage.cost = CostAmount(amount=3, currency="EUR", kind=CostKind.PROVIDER_OBSERVED)
    b = observation("b")
    b.usage.cost = CostAmount(currency="USD", kind=CostKind.ESTIMATE)
    result = summarize_pi_observations([a, b], budget_usd=1)
    assert result.provider_reported_usd_subtotal is None
    assert result.catalog_estimated_usd_subtotal is None
    assert result.assistant_messages_without_cost == 2
    assert result.budget_status == "indeterminate"


def test_summary_replay_and_conflict():
    a = observation()
    assert summarize_pi_observations([a, a]).assistant_messages == 1
    with pytest.raises(ValueError, match="conflicting"):
        summarize_pi_observations([a, a.model_copy(update={"failed": True})])


@pytest.mark.parametrize(
    "amount,kind,currency",
    [
        (0, CostKind.PROVIDER_OBSERVED, "USD"),
        (0.25, CostKind.ESTIMATE, "USD"),
        (2, CostKind.INVOICE, "EUR"),
        (3, CostKind.UNKNOWN, None),
    ],
)
def test_cost_basis_zero_and_roundtrip(amount, kind, currency):
    a = observation()
    a.usage.cost = CostAmount(amount=amount, kind=kind, currency=currency)
    a.usage.extra = {"pricing_basis": "fixture_catalog", "rate_date": "2026-01-01"}
    a.usage.collected_at = "2026-01-02T00:00:00Z"
    report = summarize_resources([session(a)])
    assert report.totals.costs[0].amount == amount
    assert report.totals.costs[0].kind == kind
    assert report.totals.costs[0].currency == currency
    assert report.records[0].observation.usage == a.usage
    assert ResourceReport.model_validate_json(report.model_dump_json()) == report
    if currency:
        result = summarize_resources(
            [session(a)],
            budgets=[
                AdvisoryBudget(dimension="cost", limit=amount, currency=currency, cost_kind=kind)
            ],
        ).budgets[0]
        assert result.status == "within_observed_scope"


def test_missing_components_keep_known_subtotals_and_explicit_zero():
    a = observation()
    a.usage.tokens = TokenCounts(input=0, total=0, cached=0, reasoning=0)
    b = observation("b", usage=False)
    report = summarize_resources([session(a, b)])
    assert report.totals.tokens.input is None
    assert report.totals.known_token_subtotals.input == 0
    assert report.totals.token_coverage["input"] == 1
    assert report.totals.known_token_subtotals.output is None
    assert report.totals.messages_without_cost == 2
    assert {f.code for f in diagnose_efficiency(report)} == {"resource_coverage"}


def test_project_aggregation_ancestors_branches_resume_and_identity():
    a, b, c = observation(), observation("b"), observation("c")
    b.parent_id = c.parent_id = "a"
    prefix = session(a, partial=True)
    full = session(a, b, c)
    other = session(a, identifier="other")  # Same bare IDs do not establish ancestry.
    report = summarize_resources([prefix, full, full, other])
    assert report.sessions == 2
    assert report.interrupted_sessions == 0
    assert report.totals.assistant_messages == 4
    assert report.totals.tokens.total == 40
    assert report.collapsed_observations == 4
    assert {g.label for g in report.attribution if g.dimension == "session"} == {
        "pi_session/v3:session",
        "pi_session/v3:other",
    }
    assert summarize_resources([full, prefix]).totals == summarize_resources([full]).totals
    assert summarize_resources([full, prefix]).interrupted_sessions == 0
    with pytest.raises(ValueError, match="conflicting"):
        summarize_resources([full, session(a.model_copy(update={"failed": True}))])


def test_attribution_is_explicit_and_not_scientific_productivity():
    a = observation()
    a.usage.model, a.usage.provider = "model", "provider"
    key = ("pi_session/v3", "session", "a")
    report = summarize_resources(
        [session(a)],
        associations={
            key: {
                "activity": "unresolved investigation",
                "experiment": "negative result",
                "stage": "analysis",
                "objective": "replication",
                "artifact": "plot",
            }
        },
    )
    assert {g.dimension for g in report.attribution} == {
        "session",
        "model",
        "provider",
        "activity",
        "experiment",
        "stage",
        "objective",
        "artifact",
    }
    assert (
        next(g for g in report.attribution if g.dimension == "experiment").totals.tokens.total == 10
    )
    with pytest.raises(ValueError, match="unsupported attribution"):
        summarize_resources([session(a)], associations={key: {"claim_count": "100"}})


def test_overlapping_intervals_are_union_not_sum():
    a, b = observation(), observation("b")
    a.usage.started_at, a.usage.ended_at = "2026-01-01T00:00:00Z", "2026-01-01T00:00:10Z"
    b.usage.started_at, b.usage.ended_at = "2026-01-01T00:00:05Z", "2026-01-01T00:00:15Z"
    a.usage.elapsed_seconds = b.usage.elapsed_seconds = 10
    report = summarize_resources([session(a), session(b, identifier="other")])
    assert report.totals.measured_interval_union_seconds == 15
    assert report.totals.messages_with_valid_interval == 2
    b.usage.ended_at = "2025-01-01T00:00:00Z"
    assert summarize_resources([session(a, b)]).totals.messages_with_valid_interval == 1
    a.usage.started_at = "2026-01-01T00:00:00"  # No assumed timezone.
    assert summarize_resources([session(a)]).totals.measured_interval_union_seconds is None


@pytest.mark.parametrize(
    "partial,missing,limit,status",
    [
        (False, False, 10, "within_observed_scope"),
        (False, False, 9, "above"),
        (True, False, 10, "indeterminate"),
        (False, True, 10, "indeterminate"),
        (True, True, 9, "above"),
    ],
)
def test_budget_threshold_and_incomplete_coverage(partial, missing, limit, status):
    observations = [observation()]
    if missing:
        observations.append(observation("b", usage=False))
    result = summarize_resources(
        [session(*observations, partial=partial)],
        budgets=[AdvisoryBudget(dimension="tokens", limit=limit)],
    ).budgets[0]
    assert result.status == status
    assert result.coverage_complete == (not missing and not partial)


def test_duration_budget_and_advisory_diagnostic():
    a = observation()
    a.usage.started_at = "2026-01-01T00:00:00Z"
    a.usage.ended_at = "2026-01-01T00:00:10Z"
    report = summarize_resources(
        [session(a)], budgets=[AdvisoryBudget(dimension="duration", limit=9)]
    )
    assert report.budgets[0].known_consumption == 10
    assert report.budgets[0].status == "above"
    assert "advisory_budget_exceeded" in {f.code for f in diagnose_efficiency(report)}
    with pytest.raises(ValueError, match="apply only to cost"):
        AdvisoryBudget(dimension="tokens", limit=1, currency="USD")


def test_cost_budget_does_not_mix_currencies_or_estimates_with_reported():
    a, b = observation(), observation("b")
    a.usage.cost = CostAmount(amount=0.1, currency="USD", kind=CostKind.ESTIMATE)
    b.usage.cost = CostAmount(amount=10, currency="USD", kind=CostKind.PROVIDER_OBSERVED)
    budget = AdvisoryBudget(dimension="cost", limit=1, currency="USD", cost_kind=CostKind.ESTIMATE)
    result = summarize_resources([session(a, b)], budgets=[budget]).budgets[0]
    assert result.known_consumption == 0.1
    assert result.status == "indeterminate"
    b.usage.cost.currency = "EUR"
    assert summarize_resources([session(a, b)], budgets=[budget]).budgets[0] == result
    with pytest.raises(ValueError, match="require currency"):
        AdvisoryBudget(dimension="cost", limit=1)
    for invalid in (float("inf"), float("nan"), -1):
        with pytest.raises(ValueError):
            AdvisoryBudget(dimension="tokens", limit=invalid)


def test_monitoring_usage_separate_and_nested_durations_not_added():
    from kestrel.verification import Audit

    monitor = observation("monitor", origin="kestrel_reported", probe_elapsed_seconds=0.5)
    monitor.audit = Audit(
        protocol_id="test",
        protocol_version=1,
        protocol_sha256="hash",
        objective="fixture",
        changed_path=None,
        elapsed_seconds=0.2,
        findings=[],
    )
    report = summarize_resources([session(observation(), monitor)])
    assert report.totals.assistant_messages == 1
    assert report.totals.tokens.total == 10
    assert len(report.totals.kestrel_usage) == 1
    assert report.totals.audit_seconds_sum == 0.2
    assert report.totals.probe_seconds_sum == 0.5
    assert summarize_pi_observations([observation(), monitor]).assistant_messages == 1
    assert "includes audit" in render_resources(report)


def test_failures_are_not_inferred_retries_and_unknown_is_not_success():
    failed = [
        observation(str(i), usage=False, failed=True, tool_name="fetch", tool_call_id=str(i))
        for i in range(2)
    ]
    unknown = observation("unknown", usage=False, tool_name="fetch")
    success = observation("success", usage=False, tool_name="fetch", failed=False)
    for o in [*failed, unknown, success]:
        o.kind = "tool_result"
    report = summarize_resources([session(*failed, unknown, success)])
    assert report.totals.tool_results == 4
    assert report.totals.tool_failures == 2
    assert report.totals.tool_results_without_outcome == 1
    (finding,) = diagnose_efficiency(report)
    assert finding.code == "repeated_tool_failures"
    assert finding.basis == "measured"
    assert len(finding.observation_refs) == 2
    assert "before calling them retries" in finding.message


def test_no_manifest_cli_interruption_recovery_and_failure(tmp_path):
    path = tmp_path / "session.jsonl"
    header = {"type": "session", "version": 3, "id": "fixture"}
    entry = {
        "type": "message",
        "id": "a",
        "parentId": None,
        "message": {
            "role": "assistant",
            "model": "fixture-model",
            "provider": "fixture-provider",
            "usage": {"input": 3, "output": 2, "totalTokens": 5, "cost": {"total": 0.04}},
        },
    }
    path.write_text(json.dumps(header) + "\n" + json.dumps(entry) + "\n")
    runner = CliRunner()
    result = runner.invoke(app, ["usage", str(path), "--json", "--budget-usd", "0.03"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["totals"]["costs"][0]["kind"] == "estimate"
    assert report["budgets"][0]["status"] == "above"
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_text() == json.dumps(header) + "\n" + json.dumps(entry) + "\n"
    assert "Cost subtotal: 0.04 USD (estimate)" in runner.invoke(app, ["usage", str(path)]).stdout
    # The incomplete append contributes nothing until it is complete.
    second = {**entry, "id": "b", "parentId": "a"}
    raw = json.dumps(second) + "\n"
    with path.open("a") as stream:
        stream.write(raw[:10])
    partial = runner.invoke(app, ["usage", str(path), "--json"])
    assert json.loads(partial.stdout)["interrupted_sessions"] == 1
    with path.open("a") as stream:
        stream.write(raw[10:])
    recovered = json.loads(runner.invoke(app, ["usage", str(path), str(path), "--json"]).stdout)
    assert recovered["totals"]["assistant_messages"] == 2
    assert recovered["totals"]["costs"][0]["amount"] == 0.08
    diagnostics = runner.invoke(app, ["efficiency", str(path), "--json"])
    assert diagnostics.exit_code == 0
    assert json.loads(diagnostics.stdout)[0]["code"] == "resource_coverage"
    error = runner.invoke(app, ["usage", str(tmp_path / "missing")])
    assert error.exit_code == 2
    assert not error.stdout


def test_empty_capture_does_not_claim_zero_or_budget_compliance():
    report = summarize_resources([], budgets=[AdvisoryBudget(dimension="tokens", limit=1)])
    assert report.totals.tokens is None
    assert report.totals.known_token_subtotals.total is None
    assert report.totals.costs == []
    assert report.budgets[0].status == "indeterminate"


def test_shared_ancestor_copy_does_not_require_raw_file():
    original = session(observation())
    copy = replace(original, source_path="/copy", source_prefix_sha256="other")
    report = summarize_resources([original, copy])
    assert report.totals.tokens.total == 10
    assert report.collapsed_observations == 1


@pytest.mark.skipif(os.environ.get("KESTREL_PROFILE_USAGE") != "1", reason="opt-in local profile")
def test_accounting_profile():
    """Measure aggregation and JSON separately on 1,000 synthetic messages, ten repeats.

    Fixture construction and source ingestion are excluded. No live provider is used.
    Peak allocation is measured in a separate pass because tracemalloc adds overhead.
    This is a local instrumentation benchmark, not a scientific efficiency comparison.
    """
    import cProfile
    import statistics
    import time
    import tracemalloc

    source = session(*(observation(str(i)) for i in range(1000)))
    summarize_resources([source])  # Warm caches before timing.
    aggregation, serialization = [], []
    for _ in range(10):
        start = time.perf_counter()
        report = summarize_resources([source])
        aggregation.append(time.perf_counter() - start)
        start = time.perf_counter()
        report.model_dump_json()
        serialization.append(time.perf_counter() - start)
    tracemalloc.start()
    report = summarize_resources([source])
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    profile = cProfile.Profile()
    profile.runcall(summarize_resources, [source])
    assert report.totals.tokens.total == 10000
    print(
        json.dumps(
            {
                "messages": 1000,
                "repeats": 10,
                "aggregation_median_seconds": statistics.median(aggregation),
                "aggregation_max_seconds": max(aggregation),
                "json_median_seconds": statistics.median(serialization),
                "aggregation_peak_bytes": peak,
            },
            sort_keys=True,
        )
    )
    profile.print_stats(sort="cumulative")
