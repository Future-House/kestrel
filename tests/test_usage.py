"""Offline usage snapshots, Edison fake-client mapping, watch states, and report output."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from kestrel.execution.runner import run_artifact
from kestrel.integrations.edison_usage import EdisonUsageCollector, snapshot_from_job_event_usage
from kestrel.metrics import MetricContext, compute_metrics
from kestrel.models import (
    AgentRunResult,
    AgentRunStatus,
    DesignOutcome,
    DesignStatus,
    EvalTask,
    EvaluationArtifact,
    GenerationRecord,
    GraderSpec,
    GradeStatus,
    MetricStatus,
    UsageSnapshot,
)
from kestrel.models.usage import (
    USAGE_SNAPSHOT_SCHEMA_VERSION,
    ChildOverlap,
    Completeness,
    CostAmount,
    CostKind,
    ModelBreakdown,
    TokenCounts,
    UsageQuery,
    UsageSource,
)
from kestrel.reports import render
from kestrel.usage import (
    StaticUsageCollector,
    add_token_counts,
    combine_parent_and_child,
    dedupe_snapshots,
    evaluate_budget,
    sum_snapshots,
    token_subtotal,
)
from kestrel.usage.watch import BudgetThresholds, WatchStatus
from tests.conftest import case


def _task(prompt="Q?", reference="a"):
    return EvalTask(prompt=prompt, grader=GraderSpec(kind="exact_match"), reference=reference)


def _artifact(*prompts: str) -> EvaluationArtifact:
    prompts = prompts or ("Q?",)
    return EvaluationArtifact(
        case_id="c",
        tasks=[_task(p) for p in prompts],
        generation=GenerationRecord(designer="b", designer_version="1"),
    )


class _Echo:
    name, version = "echo", "0"

    def run(self, task):
        from kestrel.models import AgentResponse

        return AgentResponse(answer="a")


def _snap(**kw) -> UsageSnapshot:
    kw.setdefault("source", UsageSource.PROVIDER_OBSERVED)
    kw.setdefault("completeness", Completeness.PARTIAL)
    return UsageSnapshot(**kw)


def test_unknown_counts_are_not_zero():
    t = TokenCounts()
    assert t.input is None and t.output is None and t.total is None
    assert token_subtotal(t) is None
    assert add_token_counts(TokenCounts(input=3), TokenCounts()).input is None


def test_cached_and_reasoning_are_not_folded_into_subtotal():
    t = TokenCounts(input=10, output=2, cached=4, reasoning=3)
    assert token_subtotal(t) == 12
    t2 = TokenCounts(input=10, output=2, total=20, cached=4)
    assert token_subtotal(t2) == 20


def test_estimate_is_distinct_from_observed_and_invoice():
    observed = CostAmount(amount=1.5, currency="USD", kind=CostKind.PROVIDER_OBSERVED)
    estimate = CostAmount(amount=1.5, currency="USD", kind=CostKind.ESTIMATE)
    invoice = CostAmount(amount=2.0, currency="USD", kind=CostKind.INVOICE)
    assert observed.kind != estimate.kind != invoice.kind
    snap = _snap(cost=estimate)
    assert snap.cost.kind == CostKind.ESTIMATE


def test_model_breakdown_is_not_a_parent_total():
    snap = _snap(
        tokens=TokenCounts(input=5, output=1),
        by_model=[
            ModelBreakdown(model="m1", tokens=TokenCounts(input=3, output=1)),
            ModelBreakdown(model="m2", tokens=TokenCounts(input=2, output=0)),
        ],
    )
    assert token_subtotal(snap.tokens) == 6
    assert sum(token_subtotal(b.tokens) or 0 for b in snap.by_model) == 6


def test_parent_child_not_added_unless_disjoint():
    snap = _snap(
        tokens=TokenCounts(input=10, output=1),
        child_tokens=TokenCounts(input=4, output=1),
        child_overlap=ChildOverlap.UNKNOWN,
        includes_children=False,
    )
    assert combine_parent_and_child(snap) is None
    snap = snap.model_copy(update={"child_overlap": ChildOverlap.DISJOINT})
    combined = combine_parent_and_child(snap)
    assert combined is not None and combined.input == 14


def test_duplicate_snapshots_and_events_are_collapsed():
    a = _snap(
        snapshot_id="s1",
        query=UsageQuery(execution_id="e1", execution_type="session"),
        tokens=TokenCounts(input=1, output=0),
    )
    b = a.model_copy(update={"tokens": TokenCounts(input=9, output=0)})
    out = dedupe_snapshots([a, b])
    assert len(out) == 1 and out[0].tokens.input == 9
    # last occurrence of the same identity wins
    assert dedupe_snapshots([b, a])[0].tokens.input == 1
    blank = _snap(tokens=TokenCounts(input=2, output=0))
    assert len(dedupe_snapshots([blank, blank])) == 1


def test_sum_snapshots_refuses_unknown_child_overlap_and_does_not_sum_elapsed():
    overlapping = _snap(
        tokens=TokenCounts(input=1, output=1),
        child_tokens=TokenCounts(input=1, output=0),
        child_overlap=ChildOverlap.UNKNOWN,
        query=UsageQuery(execution_id="a"),
        elapsed_seconds=3,
    )
    other = _snap(
        tokens=TokenCounts(input=1, output=1),
        query=UsageQuery(execution_id="b"),
        elapsed_seconds=4,
        child_overlap=ChildOverlap.DISJOINT,
    )
    assert sum_snapshots([overlapping, other]) is None
    ok = overlapping.model_copy(
        update={"child_tokens": None, "query": UsageQuery(execution_id="a")}
    )
    summed = sum_snapshots([ok, other])
    assert summed is not None
    assert summed.tokens.input == 2
    assert summed.elapsed_seconds is None


def test_usage_snapshot_roundtrip_and_rejects_unknown_schema():
    s = _snap(tokens=TokenCounts(input=1, output=None), notes="partial")
    again = UsageSnapshot.model_validate_json(s.model_dump_json())
    assert again == s and again.schema_version == USAGE_SNAPSHOT_SCHEMA_VERSION
    bad = s.model_dump(mode="json")
    bad["schema_version"] = "kestrel.usage_snapshot/v0"
    with pytest.raises(ValidationError):
        UsageSnapshot.model_validate(bad)


def test_legacy_agent_run_without_usage_still_loads():
    raw = {
        "agent_name": "echo",
        "agent_version": "0",
        "artifact_id": "a",
        "results": [{"task_id": "t-1", "status": "graded", "score": 1.0, "passed": True}],
    }
    run = AgentRunResult.model_validate(raw)
    assert run.usage is None and run.status == AgentRunStatus.COMPLETE
    assert run.results[0].usage is None


def test_watch_distinguishes_alert_stop_requested_and_confirmed():
    thr = BudgetThresholds(max_usd=2.0, alert_usd=1.0, max_tokens=100)
    under = _snap(cost=CostAmount(amount=0.5, currency="USD", kind=CostKind.PROVIDER_OBSERVED))
    assert evaluate_budget(under, thr).status == WatchStatus.OBSERVING
    alert = _snap(cost=CostAmount(amount=1.5, currency="USD", kind=CostKind.PROVIDER_OBSERVED))
    assert evaluate_budget(alert, thr).status == WatchStatus.ALERT
    over = _snap(
        cost=CostAmount(amount=3.0, currency="USD", kind=CostKind.PROVIDER_OBSERVED),
        tokens=TokenCounts(input=10, output=1),
    )
    d = evaluate_budget(over, thr)
    assert d.status == WatchStatus.STOP_REQUESTED and d.overshoot
    unconfirmed = evaluate_budget(over, thr, stop_was_requested=True)
    assert unconfirmed.status == WatchStatus.STOP_UNCONFIRMED
    stopped = evaluate_budget(over, thr, stop_confirmed=True)
    assert stopped.status == WatchStatus.STOPPED
    missing = evaluate_budget(_snap(), BudgetThresholds(max_usd=1.0))
    assert "usd" in missing.missing and missing.status == WatchStatus.OBSERVING


def test_paid_aut_defaults_cap_usd_and_env(monkeypatch):
    from kestrel.usage.watch import (
        DEFAULT_PAID_AUT_MAX_USD,
        apply_paid_aut_defaults,
        budget_from_caps,
        resolve_aut_usd_cap,
    )

    monkeypatch.delenv("KESTREL_AUT_MAX_USD", raising=False)
    monkeypatch.delenv("KESTREL_AUT_MAX_WALL_S", raising=False)
    assert resolve_aut_usd_cap(1.5) == 1.5
    assert resolve_aut_usd_cap(None) is None
    paid = apply_paid_aut_defaults({}, allow_paid=True)
    assert paid["usd_cap"] == DEFAULT_PAID_AUT_MAX_USD
    assert apply_paid_aut_defaults({"usd_cap": 0.25}, allow_paid=True)["usd_cap"] == 0.25
    assert "usd_cap" not in apply_paid_aut_defaults({}, allow_paid=False)
    monkeypatch.setenv("KESTREL_AUT_MAX_USD", "0.75")
    assert resolve_aut_usd_cap(None) == 0.75
    assert apply_paid_aut_defaults({}, allow_paid=True)["usd_cap"] == 0.75
    b = budget_from_caps(max_usd=2.0, max_wall_s=30.0)
    assert b is not None and b.max_usd == 2.0 and b.max_wall_s == 30.0


def test_watch_does_not_treat_missing_tokens_as_zero():
    d = evaluate_budget(
        _snap(tokens=TokenCounts()),
        BudgetThresholds(max_tokens=0),
    )
    assert d.status == WatchStatus.OBSERVING and "tokens" in d.missing


def test_edison_mapper_keeps_subagents_separate(monkeypatch):
    eid = uuid4()
    resp = SimpleNamespace(
        execution_id=eid,
        execution_type=SimpleNamespace(value="session"),
        input_token_count=10,
        completion_token_count=3,
        cost_usd=0.4,
        subagent_input_token_count=8,
        subagent_completion_token_count=2,
        subagent_cost_usd=0.2,
        executions=[
            SimpleNamespace(
                execution_id=eid,
                execution_type=SimpleNamespace(value="session"),
                agent="kosmos",
                input_token_count=10,
                completion_token_count=3,
                cost_usd=0.4,
                by_model=[
                    SimpleNamespace(
                        model="claude",
                        input_token_count=10,
                        completion_token_count=3,
                        cost_usd=0.4,
                    )
                ],
            )
        ],
    )
    snap = snapshot_from_job_event_usage(resp, collected_at="2026-01-01T00:00:00+00:00")
    assert snap.provider == "edison"
    assert snap.includes_children is False
    assert snap.tokens.input == 10 and snap.child_tokens.input == 8
    assert combine_parent_and_child(snap) is None
    assert snap.cost.amount == 0.4 and snap.child_cost.amount == 0.2
    assert snap.by_model[0].model == "claude"
    assert "cached_tokens" in snap.missing_fields
    assert snap.completeness == Completeness.UNKNOWN

    class Fake:
        def get_job_event_usage(self, execution_id, execution_type):
            self.seen = (str(execution_id), execution_type)
            return resp

    client = Fake()
    got = EdisonUsageCollector(client).collect(UsageQuery(execution_id=str(eid)))
    assert got is not None and got.tokens.input == 10
    assert EdisonUsageCollector(client).collect(UsageQuery()) is None


def test_edison_child_usage_tree_is_not_summed_or_marked_disjoint():
    requested = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    peer = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    resp = SimpleNamespace(
        execution_id=requested,
        execution_type="trajectory",
        input_token_count=10,
        completion_token_count=2,
        cost_usd=1.0,
        subagent_input_token_count=90,
        subagent_completion_token_count=8,
        subagent_cost_usd=9.0,
        executions=[
            SimpleNamespace(
                execution_id=requested,
                execution_type="trajectory",
                agent="job-futurehouse-data-analysis-heron",
                by_model=[],
            ),
            SimpleNamespace(
                execution_id=peer,
                execution_type="trajectory",
                agent="job-futurehouse-data-analysis-heron",
                by_model=[],
            ),
        ],
    )
    snap = snapshot_from_job_event_usage(resp)
    assert snap.tokens.input == 10
    assert snap.child_tokens.input == 90
    assert snap.includes_children is False
    assert snap.child_overlap == ChildOverlap.UNKNOWN
    assert combine_parent_and_child(snap) is None
    assert snap.extra["n_executions"] == 2
    assert snap.extra["child_execution_ids"] == [peer]
    assert snap.cost.kind == CostKind.PROVIDER_OBSERVED


def test_edison_zeros_from_parsed_response_are_observed_not_unknown():
    resp = SimpleNamespace(
        execution_id="e",
        execution_type="trajectory",
        input_token_count=0,
        completion_token_count=0,
        cost_usd=0.0,
        subagent_input_token_count=0,
        subagent_completion_token_count=0,
        subagent_cost_usd=0.0,
        executions=[],
    )
    snap = snapshot_from_job_event_usage(resp)
    assert snap.tokens.input == 0 and snap.cost.amount == 0.0
    assert snap.source == UsageSource.PROVIDER_OBSERVED


def test_runner_records_wall_clock_and_can_mark_incomplete():
    art = _artifact("Q1?", "Q2?")
    collector = StaticUsageCollector(
        _snap(
            tokens=TokenCounts(input=80, output=5),
            cost=CostAmount(amount=1.0, currency="USD", kind=CostKind.PROVIDER_OBSERVED),
            completeness=Completeness.PARTIAL,
            query=UsageQuery(execution_id="job-1"),
        )
    )
    done = run_artifact(art, _Echo(), collector=collector)
    assert done.status == AgentRunStatus.COMPLETE
    assert done.usage is not None
    assert done.usage.elapsed_seconds is not None
    assert done.usage.tokens.input == 80
    assert done.usage.source == UsageSource.MIXED

    stopped = run_artifact(
        art,
        _Echo(),
        collector=collector,
        budget=BudgetThresholds(max_tokens=10),
    )
    assert stopped.status == AgentRunStatus.INCOMPLETE
    assert stopped.incomplete_reason
    statuses = [r.status for r in stopped.results]
    assert GradeStatus.NOT_RUN in statuses
    assert statuses[0] != GradeStatus.NOT_RUN


def test_aut_metrics_missing_vs_computed(suite):
    req = case(suite, "dev-lit-evidence")
    art = _artifact()
    out = DesignOutcome(designer="x", case_id=req.case_id, status=DesignStatus.SUPPORTED)
    none = {m.metric_id: m for m in compute_metrics(MetricContext(req, out, art))}
    assert none["aut.input_tokens"].status == MetricStatus.NOT_APPLICABLE
    assert none["aut.wall_time_s"].value is None

    run = run_artifact(art, _Echo())
    ctx = MetricContext(req, out, art, reference_run=run)
    wall = {m.metric_id: m for m in compute_metrics(ctx)}
    assert wall["aut.wall_time_s"].status == MetricStatus.COMPUTED
    assert wall["aut.input_tokens"].status == MetricStatus.MISSING_LABEL
    assert wall["aut.input_tokens"].value is None
    assert wall["aut.run_complete"].value == 1.0

    run.status = AgentRunStatus.INCOMPLETE
    run.incomplete_reason = "budget stop requested"
    run.usage = run.usage.model_copy(
        update={
            "tokens": TokenCounts(input=4, output=1),
            "cost": CostAmount(amount=0.2, currency="USD", kind=CostKind.ESTIMATE),
        }
    )
    filled = {
        m.metric_id: m for m in compute_metrics(MetricContext(req, out, art, reference_run=run))
    }
    assert filled["aut.input_tokens"].value == 4
    assert filled["aut.cost"].detail.startswith("estimate")
    assert filled["aut.run_complete"].value == 0.0
    assert filled["aut.token_subtotal"].value == 5


def test_report_lists_resource_use_separately_from_quality():
    run = {
        "schema_version": "kestrel.bench_run/v3",
        "run_id": "u",
        "created": "2026-01-01T00:00:00+00:00",
        "suite": {
            "suite_id": "s",
            "version": "0",
            "provenance": "synthetic_fixture",
            "fingerprint": "f" * 32,
            "cases": {"c": {"split": "dev", "area": "a", "domain": "d"}},
            "variants": [],
            "detection_threshold": 0.1,
            "agent": None,
        },
        "config": {
            "suite_path": ".",
            "designers": ["d"],
            "split": "dev",
            "case_ids": ["c"],
            "seed": 0,
            "allow_paid_api": False,
            "run_variants": True,
            "designer_info": {},
        },
        "environment": {
            "kestrel_version": "0",
            "python": "3",
            "platform": "x",
            "packages": {},
            "git_commit": None,
        },
        "inputs": None,
        "outcomes": [],
        "metrics": {
            "c": {
                "d": [
                    {
                        "metric_id": "aut.cost",
                        "metric_version": "1",
                        "dimension": "resource_use",
                        "tier": "core",
                        "method": "objective",
                        "status": "computed",
                        "value": 1.25,
                        "higher_is_better": False,
                    },
                    {
                        "metric_id": "integrity.schema_valid",
                        "metric_version": "1",
                        "dimension": "integrity",
                        "tier": "core",
                        "method": "objective",
                        "status": "computed",
                        "value": 1.0,
                        "higher_is_better": True,
                    },
                ]
            }
        },
        "detections": {},
        "aggregates": {},
        "caveats": [],
    }
    md = render(run)
    assert "### Resource Use" in md
    assert "`aut.cost`" in md
    assert "not a quality score" in md


def test_partial_telemetry_records_missing_fields():
    s = _snap(tokens=TokenCounts(input=3), missing_fields=["provider"])
    names = s.recorded_missing()
    assert "tokens.output" in names and "cost.amount" in names and "provider" in names
    assert "tokens.input" not in names
