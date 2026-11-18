"""Offline Edison AUT adapter: fake client only. No credentials, no network."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import ValidationError

from kestrel.execution.runner import run_artifact
from kestrel.integrations.edison import (
    EdisonAgentUnderTest,
    resolve_job_name,
    response_from_edison_conversation,
    response_from_edison_task,
)
from kestrel.metrics import MetricContext, MetricProfile, compute_metrics
from kestrel.metrics.profile import metrics_for_request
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
from kestrel.models.usage import CostAmount, CostKind, TokenCounts
from kestrel.mutations import resolve_agent
from kestrel.reports import render
from tests.conftest import case


def _task(prompt="Reply with the single word: pong", reference="pong"):
    return EvalTask(prompt=prompt, grader=GraderSpec(kind="exact_match"), reference=reference)


def _artifact(*prompts: str) -> EvaluationArtifact:
    prompts = prompts or ("Reply with the single word: pong",)
    return EvaluationArtifact(
        case_id="c",
        tasks=[_task(p) for p in prompts],
        generation=GenerationRecord(designer="b", designer_version="1"),
    )


class FakeEdison:
    def __init__(self, statuses=None, usage=None, missing_usage=False):
        self.creates = 0
        self.payloads = []
        self.usage_calls = []
        self._statuses = list(statuses or ["in progress", "success"])
        self._last_status = "success"
        self._usage = usage
        self._missing_usage = missing_usage
        self.tid = "11111111-1111-1111-1111-111111111111"
        self.cancels = []

    def create_task(self, task_data, files=None):
        self.creates += 1
        self.payloads.append(task_data)
        return self.tid

    def get_task(self, task_id=None, **kwargs):
        if self._statuses:
            self._last_status = self._statuses.pop(0)
        status = self._last_status
        return SimpleNamespace(
            status=status,
            answer="pong",
            formatted_answer=None,
            task_id=task_id,
            project_id="proj-1",
            session_id="sess-1",
        )

    def cancel_task(self, task_id=None):
        self.cancels.append(str(task_id))
        self._last_status = "cancelled"
        self._statuses = ["cancelled"]
        return True

    def get_job_event_usage(self, execution_id, execution_type):
        self.usage_calls.append((str(execution_id), str(execution_type)))
        if self._missing_usage:
            return None
        if self._usage is not None:
            return self._usage
        return SimpleNamespace(
            execution_id=execution_id,
            execution_type=execution_type,
            input_token_count=4,
            completion_token_count=1,
            cost_usd=0.02,
            subagent_input_token_count=0,
            subagent_completion_token_count=0,
            subagent_cost_usd=0.0,
            executions=[],
        )


def _agent(fake, **kw):
    kw.setdefault("timeout_s", 30)
    kw.setdefault("poll_interval_s", 0)
    return EdisonAgentUnderTest(fake, job_name="LITERATURE", sleep=lambda _s: None, **kw)


def test_job_name_aliases_and_custom_pass_through():
    assert resolve_job_name("LITERATURE") == "job-futurehouse-paperqa3"
    assert resolve_job_name("job-futurehouse-data-analysis-heron-dpev2").endswith("dpev2")


def test_resolve_agent_edison_needs_client_or_allow_paid():
    with pytest.raises(RuntimeError, match="allow-paid-api"):
        resolve_agent("edison")
    fake = FakeEdison()
    agent = resolve_agent("edison", client=fake, job_name="LITERATURE", poll_interval_s=0)
    assert agent.job_name == "job-futurehouse-paperqa3"
    assert agent.max_concurrency == 1


def test_submit_maps_answer_and_attaches_usage_without_summing_children():
    fake = FakeEdison()
    run = run_artifact(_artifact(), _agent(fake))
    assert fake.creates == 1
    assert fake.payloads[0]["query"].startswith("Reply with the single word")
    assert "runtime_config" not in fake.payloads[0]
    assert run.status == AgentRunStatus.COMPLETE
    assert run.results[0].status == GradeStatus.GRADED
    assert run.results[0].response.answer == "pong"
    assert run.usage is not None
    assert run.usage.tokens.input == 4
    assert run.usage.child_tokens.input == 0
    assert run.usage.cost.amount == 0.02
    assert run.usage.query.execution_id == fake.tid
    assert run.usage.query.execution_type == "trajectory"
    assert run.usage.elapsed_seconds is not None
    assert run.usage.extra.get("session_id") == "sess-1"
    assert fake.usage_calls[0][0] == fake.tid
    UUID(fake.usage_calls[0][0])


def test_environment_config_is_forwarded_when_set():
    fake = FakeEdison()
    run_artifact(_artifact(), _agent(fake, environment_config={"tool_names": ["search"]}))
    assert fake.payloads[0]["runtime_config"]["environment_config"]["tool_names"] == ["search"]


def test_missing_usage_keeps_wall_clock_and_null_tokens():
    fake = FakeEdison(missing_usage=True)
    run = run_artifact(_artifact(), _agent(fake))
    assert run.usage is not None
    assert run.usage.elapsed_seconds is not None
    assert run.usage.tokens.input is None
    assert run.usage.cost is None or run.usage.cost.amount is None


def test_parent_and_child_tokens_stay_separate():
    usage = SimpleNamespace(
        execution_id="e",
        execution_type="trajectory",
        input_token_count=10,
        completion_token_count=2,
        cost_usd=1.0,
        subagent_input_token_count=8,
        subagent_completion_token_count=1,
        subagent_cost_usd=0.5,
        executions=[],
    )
    fake = FakeEdison(usage=usage)
    run = run_artifact(_artifact(), _agent(fake))
    assert run.usage.tokens.input == 10
    assert run.usage.child_tokens.input == 8
    from kestrel.usage import combine_parent_and_child

    assert combine_parent_and_child(run.usage) is None


def test_timeout_is_incomplete_does_not_retry_create_and_skips_rest():
    fake = FakeEdison(statuses=["queued", "queued", "queued"])
    clock = iter([0.0, 0.0, 2.0])
    agent = _agent(fake, timeout_s=1.0, monotonic=lambda: next(clock, 2.0))
    run = run_artifact(_artifact("Q1?", "Q2?"), agent)
    assert fake.creates == 1
    assert run.status == AgentRunStatus.INCOMPLETE
    assert "still" in (run.incomplete_reason or "")
    assert run.results[0].status == GradeStatus.AGENT_ERROR
    assert run.results[1].status == GradeStatus.NOT_RUN


def test_usd_cap_cancels_trajectory_once():
    fake = FakeEdison(statuses=["in progress", "in progress"])
    run = run_artifact(_artifact(), _agent(fake, usd_cap=0.001, poll_interval_s=0))
    assert fake.creates == 1
    assert fake.cancels == [fake.tid]
    assert run.status == AgentRunStatus.INCOMPLETE
    assert "budget_cap" in (run.incomplete_reason or "")


def test_unposted_usage_can_trip_low_cap():
    zeros = SimpleNamespace(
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
    fake = FakeEdison(statuses=["in progress"], usage=zeros)
    run = run_artifact(
        _artifact(),
        _agent(fake, usd_cap=0.001, cancel_while_usage_unposted=True, min_runtime_s=0),
    )
    assert fake.cancels == [fake.tid]
    assert run.status == AgentRunStatus.INCOMPLETE
    assert "budget_cap" in (run.incomplete_reason or "")


def test_failed_job_is_error_not_silent_retry():
    fake = FakeEdison(statuses=["fail"])
    run = run_artifact(_artifact(), _agent(fake))
    assert fake.creates == 1
    assert run.status == AgentRunStatus.ERROR
    assert run.results[0].status == GradeStatus.AGENT_ERROR
    assert "fail" in run.results[0].detail


def test_run_json_roundtrip_with_edison_usage():
    fake = FakeEdison()
    run = run_artifact(_artifact(), _agent(fake))
    again = AgentRunResult.model_validate_json(run.model_dump_json())
    assert again.usage.query.execution_id == fake.tid
    legacy = {
        "agent_name": "echo",
        "agent_version": "0",
        "artifact_id": "a",
        "results": [{"task_id": "t-1", "status": "graded", "score": 1.0, "passed": True}],
    }
    old = AgentRunResult.model_validate(legacy)
    assert old.usage is None and old.status == AgentRunStatus.COMPLETE


def test_quality_per_usd_opt_in_missing_cost_is_not_zero(suite):
    req = case(suite, "dev-lit-evidence")
    art = _artifact()
    out = DesignOutcome(designer="x", case_id=req.case_id, status=DesignStatus.SUPPORTED)
    run = run_artifact(art, _agent(FakeEdison(missing_usage=True)))
    ctx = MetricContext(req, out, art, reference_run=run)
    profile = MetricProfile(
        name="q", extra_metrics=["python:kestrel.metrics.builtin:QualityPerUsd"]
    )
    ms = {m.metric_id: m for m in compute_metrics(ctx, metrics_for_request(req, profile))}
    assert "aut.quality_per_usd" in ms
    assert ms["aut.quality_per_usd"].status == MetricStatus.MISSING_LABEL
    assert ms["aut.quality_per_usd"].value is None
    assert ms["aut.cost"].status == MetricStatus.MISSING_LABEL

    run.usage = run.usage.model_copy(
        update={
            "tokens": TokenCounts(input=1, output=1),
            "cost": CostAmount(amount=0.2, currency="USD", kind=CostKind.PROVIDER_OBSERVED),
        }
    )
    ctx2 = MetricContext(req, out, art, reference_run=run)
    filled = {m.metric_id: m for m in compute_metrics(ctx2, metrics_for_request(req, profile))}
    assert filled["aut.quality_per_usd"].status == MetricStatus.COMPUTED
    assert filled["aut.quality_per_usd"].value == pytest.approx(
        filled["diag.reference_mean_score"].value / 0.2
    )

    run.usage = run.usage.model_copy(
        update={"cost": CostAmount(amount=0.0, currency="USD", kind=CostKind.PROVIDER_OBSERVED)}
    )
    ctx3 = MetricContext(req, out, art, reference_run=run)
    zero = {m.metric_id: m for m in compute_metrics(ctx3, metrics_for_request(req, profile))}
    assert zero["aut.quality_per_usd"].status == MetricStatus.MISSING_LABEL
    assert zero["aut.quality_per_usd"].value is None


def test_report_lists_opt_in_ratio_under_resource_use():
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
                        "metric_id": "aut.quality_per_usd",
                        "metric_version": "1",
                        "dimension": "resource_use",
                        "tier": "user",
                        "method": "objective",
                        "status": "computed",
                        "value": 5.0,
                        "higher_is_better": True,
                    }
                ]
            }
        },
        "detections": {},
        "aggregates": {},
        "caveats": [],
    }
    md = render(run)
    assert "### Resource Use" in md
    assert "`aut.quality_per_usd`" in md
    assert "Aggregate (`" not in md


def test_heron_task_maps_summary_not_nested_state():
    resp = SimpleNamespace(
        status="success",
        job_name="job-futurehouse-data-analysis-heron",
        answer=None,
        formatted_answer=None,
        task_summary="short heron summary",
        task_id="08eafe6a-ed45-4625-869b-ceeac109935d",
        project_id="e4d8ad8e-1e91-48b1-9745-036bd4c27705",
        session_id=None,
        started_at="2026-10-21T18:49:46Z",
        agent_state=[{"step": i, "state": {"secret": "do-not-copy"}} for i in range(3)],
        tool_history=None,
        environment_frame={"state": {"state": {"answer": "long nested"}}},
    )
    mapped = response_from_edison_task(resp)
    assert mapped.answer == "short heron summary"
    assert mapped.tool_calls == []
    assert mapped.metadata["trace_fetched"] is True
    assert mapped.metadata["agent_state_len"] == 3
    assert mapped.metadata["has_tool_history"] is False
    assert "session_id" not in mapped.metadata
    assert mapped.metadata["project_id"].startswith("e4d8ad8e")
    assert "long nested" not in mapped.answer
    assert "do-not-copy" not in str(mapped.metadata)


def test_conversation_page_maps_tool_calls_and_may_have_empty_answer():
    conv = SimpleNamespace(
        session_id="44c1df08-b965-44e5-a2a5-8fc50d6e797e",
        has_more=True,
        messages=[
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"name": "run_cell", "arguments": {"code": "print(1)"}}],
            },
            {"role": "tool", "name": "run_cell", "content": "ok", "tool_calls": None},
        ],
    )
    mapped = response_from_edison_conversation(conv)
    assert mapped.answer == ""
    assert [c.name for c in mapped.tool_calls] == ["run_cell"]
    assert mapped.tool_calls[0].arguments == {"code": "print(1)"}
    assert mapped.metadata["n_messages"] == 2
    assert mapped.metadata["has_more"] is True


def test_edison_client_not_imported_by_adapter_module():
    import sys

    sys.modules.pop("edison_client", None)
    import kestrel.integrations.edison as mod

    assert "edison_client" not in sys.modules
    assert mod.EdisonAgentUnderTest is EdisonAgentUnderTest


def test_usage_snapshot_rejects_unknown_schema_still():
    with pytest.raises(ValidationError):
        UsageSnapshot.model_validate(
            {"schema_version": "kestrel.usage_snapshot/v0", "source": "client_wall_clock"}
        )
