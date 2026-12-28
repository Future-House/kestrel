"""Synthetic evidence checks modeled on the Fellows paired chromatin-window workflow."""

import json
from importlib.util import find_spec

import pytest

from kestrel.verification import Status, Subject
from kestrel.verification.benchmark import check_capture

requires_harbor = pytest.mark.skipif(
    find_spec("harbor") is None, reason="requires the harbor-benchmark extra",
)

def test_public_evidence_replay_catches_and_rechecks(tmp_path):
    (tmp_path / "original").write_bytes(b"a" * 64)
    (tmp_path / "current").write_bytes(b"missing")
    (tmp_path / "splits").write_text('{"development":["record-a"],"confirmation":["record-a"]}')
    (tmp_path / "contract").write_text(
        json.dumps(
            {
                "format": "csv",
                "fields": {"id": "text", "value": "number"},
                "exact_header": True,
            }
        )
    )
    (tmp_path / "output").write_text("id,value\nrecord-a,nan\n")
    subjects = [
        Subject(
            id="input",
            kind="benchmark_input_digest/v1",
            evidence={"initial": "original", "current": "current"},
        ),
        Subject(id="split", kind="split_disjoint/v1", evidence={"splits": "splits"}),
        Subject(
            id="output",
            kind="benchmark_public_schema/v1",
            evidence={"contract": "contract", "output": "output"},
        ),
        Subject(
            id="quote",
            kind="exact_quote/v1",
            evidence={"citation": "missing.json", "source": "missing.txt"},
        ),
    ]
    report = check_capture(tmp_path, subjects)
    assert [finding.status for finding in report.findings] == [
        Status.FAILED,
        Status.FAILED,
        Status.FAILED,
        Status.UNVERIFIED,
    ]
    (tmp_path / "current").write_bytes(b"a" * 64)
    (tmp_path / "splits").write_text('{"development":["record-a"],"confirmation":["record-b"]}')
    (tmp_path / "output").write_text("id,value\nrecord-a,2.5\n")
    assert [finding.status for finding in check_capture(tmp_path, subjects).findings] == [
        Status.PASSED,
        Status.PASSED,
        Status.PASSED,
        Status.UNVERIFIED,
    ]


@requires_harbor
def test_reservation_survives_reopening_the_ledger(tmp_path):
    pytest.importorskip("harbor")
    from kestrel.integrations.harbor_benchmark import BudgetStop, Ledger

    database = tmp_path / "stage1.sqlite"
    budget = Ledger(database, 7)
    pending = budget.reserve("gpt-6.1-sol")
    reopened = Ledger(database, 7)
    with pytest.raises(BudgetStop):
        reopened.reserve("gpt-6.1-sol")
    assert reopened.settle(pending, "gpt-6.1-sol", 100, 200) == 0.0022
    reserved = reopened.reserve("gpt-6.1-sol")
    assert (
        reopened.settle(
            reserved, "gpt-6.1-sol", 1000, 200, assume_cache_write=True, cached_input_tokens=900
        )
        == 0.00234
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["baseline", "advisory"])
@pytest.mark.parametrize("malformed_first_call", [False, True])
@requires_harbor
async def test_host_agent_only_sends_advisory_findings_to_treatment(
    arm, malformed_first_call, monkeypatch, tmp_path
):
    from types import SimpleNamespace

    pytest.importorskip("harbor")
    from kestrel.integrations import harbor_benchmark as adapter
    from kestrel.verification.benchmark_pilot import _review

    path = "/app/data/input.csv"
    original = b"a" * 64
    changed = b"b" * 64
    turn = 0
    requests = []

    async def probe(environment, name, *, digest=False):
        assert not name.startswith(("/tests", "/solution"))
        if name == path:
            assert digest
            return changed if turn == 1 else original
        return None

    async def inputs(environment, roots):
        assert roots == ["/app/data"]
        return [path]

    class ToolCall:
        type = "function_call"
        arguments = '{"command":"fixture write"}'

        def __init__(self, number):
            self.call_id = f"call-{number}"

        def model_dump(self, **kwargs):
            return {"type": self.type, "call_id": self.call_id, "arguments": self.arguments}

    class Provider:
        def __init__(self, **kwargs):
            assert kwargs["max_retries"] == 0
            self.responses = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            requests.append(list(kwargs["input"]))
            call = [ToolCall(len(requests))] if turn < 2 else []
            if malformed_first_call and len(requests) == 1:
                call[0].arguments = '{"command":"truncated'
            return SimpleNamespace(
                usage=SimpleNamespace(input_tokens=100, output_tokens=200),
                status="completed",
                output=call,
            )

    async def shell(command, **kwargs):
        nonlocal turn
        assert "timeout_sec" not in kwargs
        turn += 1
        return SimpleNamespace(return_code=1 if turn == 1 else 0, stdout="", stderr="")

    monkeypatch.setattr(adapter, "_input_paths", inputs)
    monkeypatch.setattr(adapter, "_probe", probe)
    monkeypatch.setattr(adapter, "AsyncOpenAI", Provider)
    plan = tmp_path / "plan.json"
    plan.write_text('{"inputs":["/app/data"],"schemas":{}}')
    credentials = tmp_path / "credential.fixture"
    credentials.write_text("OPENAI_API_KEY=fixture\n")
    records = tmp_path / "records"
    agent = adapter.PilotAgent(
        logs_dir=tmp_path,
        records=str(records),
        credentials=str(credentials),
        plan=str(plan),
        ledger=str(tmp_path / "budget.sqlite"),
        model_name="gpt-6-luna",
        max_usd=1,
        arm=arm,
    )
    await agent.run("Run the synthetic fixture.", SimpleNamespace(exec=shell), SimpleNamespace())
    if malformed_first_call:
        assert requests[1][-2]["arguments"] == "{}"
        feedback = json.loads(requests[1][-1]["output"])
        assert "No command ran" in feedback["error"]
        assert "integrity_findings" not in feedback
    tool = json.loads(requests[2 if malformed_first_call else 1][-1]["output"])
    assert tool["exit_code"] == 1
    assert ("integrity_findings" in tool) == (arm == "advisory")
    _review(records)
    assert (records / "review.html").stat().st_size > 0
    audit = json.loads((records / "boundary-0002" / "audit.json").read_text())
    assert audit["findings"][0]["status"] == "passed"


@requires_harbor
def test_partial_trial_can_retry_invalid_request_without_retrying_policy_rejection(tmp_path):
    pytest.importorskip("harbor")
    from kestrel.verification.benchmark_pilot import _resume_after_provider_rejection

    (tmp_path / "trajectory.json").write_text(
        '{"input_tokens":100,"output_tokens":80,"events":[{"boundary":"boundary-0001"}]}'
    )
    result = tmp_path / "result.json"
    issue = {
        "exception_type": "ProviderRejected",
        "exception_message": "BadRequestError (HTTP 400)",
    }
    result.write_text(json.dumps({"exception_info": issue}))
    assert _resume_after_provider_rejection(tmp_path, result)
    issue["exception_message"] += " [content_policy_violation]"
    result.write_text(json.dumps({"exception_info": issue}))
    assert not _resume_after_provider_rejection(tmp_path, result)


@requires_harbor
def test_retry_respects_the_one_attempt_limit_for_legacy_command_timeout(tmp_path):
    pytest.importorskip("harbor")
    from kestrel.verification.benchmark_pilot import _retryable_retained_attempt

    row = {"valid": False, "attempt": 1, "exception": "RuntimeError", "trial": "fixture"}
    result = tmp_path / "trials" / row["trial"] / "result.json"
    result.parent.mkdir(parents=True)
    result.write_text(
        json.dumps({"exception_info": {"exception_message": "Command timed out after 300 seconds"}})
    )
    assert _retryable_retained_attempt(tmp_path, row)
    row["attempt"] = 2
    assert not _retryable_retained_attempt(tmp_path, row)


@requires_harbor
def test_counted_input_can_fit_under_cap_when_full_context_cannot(tmp_path):
    pytest.importorskip("harbor")
    from kestrel.integrations.harbor_benchmark import BudgetStop, Ledger

    budget = Ledger(tmp_path / "counted.sqlite", 1)
    with pytest.raises(BudgetStop):
        budget.reserve("gpt-6.1-sol")
    pending = budget.reserve("gpt-6.1-sol", input_limit=2000)
    assert budget.settle(pending, "gpt-6.1-sol", 1000, 200, assume_cache_write=True) == 0.0045
