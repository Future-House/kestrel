import hashlib
import json

from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.observation import Observation
from kestrel.reports.trajectory import build_pi_trajectory
from kestrel.usage.trajectory import summarize_pi_observations
from kestrel.verification.trajectory import read_pi_trajectory


def _line(entry):
    return json.dumps(entry).encode() + b"\n"


def _session(tmp_path, *entries):
    path = tmp_path / "private-file.jsonl"
    path.write_bytes(
        _line({"type": "session", "version": 3, "id": "private-session", "cwd": "/secret/project"})
        + b"".join(map(_line, entries))
    )
    return path


def _message(identifier, role, parent=None, **data):
    return {
        "type": "message",
        "id": identifier,
        "parentId": parent,
        "message": {"role": role, **data},
    }


def _report(session, *args):
    result = CliRunner().invoke(app, ["verify", "trajectory", str(session), *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_accounting_and_reporting_consume_same_ingested_observations(tmp_path):
    path = _session(tmp_path, _message("a", "assistant", content="private-message"))
    session = read_pi_session(path)
    expected = read_pi_trajectory(path, budget_usd=0)
    path.unlink()  # Neither consumer needs the raw session after ingestion.

    assert (session.source_format, session.session_id) == ("pi_session/v3", "private-session")
    (obs,) = session.observations
    assert isinstance(obs, Observation)
    assert obs.failed is None
    assert obs.usage is not None and obs.usage.tokens.total is None
    summary = summarize_pi_observations(session.observations, budget_usd=0)
    report = build_pi_trajectory(session, budget_usd=0)
    assert report == expected
    assert report.publication.summary == summary
    assert summary.assistant_messages == summary.assistant_messages_without_cost == 1
    assert summary.budget_status == "indeterminate"
    assert "private" not in report.publication.model_dump_json()


def test_assistant_accounting_does_not_add_nested_records_or_token_subsets(tmp_path):
    billed = _message(
        "a",
        "assistant",
        provider="private-provider",
        model="private-model",
        thinkingLevel="low",
        content=[{"type": "text", "text": "private-prompt"}],
        usage={
            "input": 7,
            "output": 5,
            "cacheRead": 8,
            "cacheWrite": 3,
            "reasoning": 2,
            "totalTokens": 23,
            "cost": {"total": 0.01, "totalFromProvider": True},
        },
    )
    estimated = _message(
        "b",
        "assistant",
        "a",
        usage={
            "input": 2,
            "output": 3,
            "cacheRead": 0,
            "cacheWrite": 0,
            "totalTokens": 5,
            "cost": {"total": 0.03},
        },
    )
    path = _session(
        tmp_path,
        billed,
        _message(
            "t",
            "toolResult",
            "a",
            toolName="private-tool",
            isError=True,
            usage={"totalTokens": 23, "cost": {"total": 0.01}},
        ),
        {"type": "usage", "id": "nested", "parentId": "t", "usage": billed["message"]["usage"]},
        estimated,
        estimated,
    )
    report = _report(path, "--json", "--budget-usd", "0.03")
    summary = report["publication"]["summary"]
    assert summary["assistant_tokens"] == {
        "input": 9,
        "output": 8,
        "cached": 8,
        "reasoning": None,
        "total": 28,
    }
    assert summary["assistant_cache_write_tokens"] == 3
    assert summary["assistant_messages"] == 2
    assert summary["assistant_messages_without_cost"] == 0
    assert summary["provider_reported_usd_subtotal"] == 0.01
    assert summary["catalog_estimated_usd_subtotal"] == 0.03
    assert summary["budget_status"] == "above"
    assert (
        summary["tool_results"],
        summary["tool_failures"],
        summary["excluded_usage_records"],
    ) == (
        1,
        1,
        2,
    )
    obs = report["observations"][0]
    assert obs["thinking_level"] == "low"
    assert obs["usage"]["provider"] == "private-provider"
    assert obs["record"] == {"line": 2, "sha256": hashlib.sha256(_line(billed)).hexdigest()}
    released = _report(path, "--publication")
    assert released["source_prefix_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert "private" not in json.dumps(released)
    assert "secret" not in json.dumps(released)
    assert set(released) == {
        "schema_version",
        "source_format",
        "source_prefix_sha256",
        "complete_lines",
        "ignored_partial_tail",
        "summary",
    }


def test_placeholder_zero_unknown_total_and_explicit_billed_zero(tmp_path):
    path = _session(
        tmp_path,
        _message(
            "a",
            "assistant",
            usage={
                "input": 4,
                "output": 1,
                "cost": {
                    "total": 0,
                    "totalFromProvider": True,
                },
            },
        ),
        _message(
            "b",
            "assistant",
            "a",
            stopReason="error",
            usage={"totalTokens": 0, "input": 0, "cost": {"total": 0}},
        ),
        _message("t", "toolResult", "b"),
    )
    result = _report(path, "--publication", "--budget-usd", "0.1")["summary"]
    assert result["provider_reported_usd_subtotal"] == 0
    assert result["catalog_estimated_usd_subtotal"] is None
    assert result["assistant_tokens"]["total"] is None
    assert result["assistant_messages_without_cost"] == 1
    assert result["assistant_failures_or_aborts"] == 1
    assert result["budget_status"] == "indeterminate"
    assert result["tool_results_without_outcome"] == 1


def test_partial_prefix_recovers_and_corrupt_complete_line_is_rejected(tmp_path):
    path = _session(tmp_path, _message("a", "assistant"))
    original = _report(path, "--publication")
    line = _line(_message("b", "assistant", "a"))
    with path.open("ab") as file:
        file.write(line[:10])
    partial = _report(path, "--publication")
    assert partial == {**original, "ignored_partial_tail": True}
    with path.open("ab") as file:
        file.write(line[10:])
    recovered = _report(path, "--publication")
    assert recovered["summary"]["assistant_messages"] == 2
    assert recovered["ignored_partial_tail"] is False
    with path.open("ab") as file:
        file.write(b"invalid line\n")
    error = CliRunner().invoke(app, ["verify", "trajectory", str(path), "--publication"])
    assert error.exit_code == 2
    assert "invalid JSON at complete session line 4" in error.stderr
    assert not error.stdout


def test_conflicting_duplicate_id_rejected(tmp_path):
    path = _session(tmp_path, _message("a", "assistant"), _message("a", "user"))
    error = CliRunner().invoke(app, ["verify", "trajectory", str(path)])
    assert error.exit_code == 2
    assert "conflicting duplicate" in error.stderr
