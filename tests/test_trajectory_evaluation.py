import json
import socket
from dataclasses import replace
from pathlib import Path
from runpy import run_path

import pytest

from kestrel.integrations.pi_session import read_pi_session
from kestrel.trajectory import raven
from kestrel.trajectory.atif import (
    ATIF_VERSION,
    Citation,
    Projection,
    Question,
    digest_json,
    load_trace_export,
    project_trace,
    resolve_native,
    resolve_value,
)
from kestrel.trajectory.dataset import (
    Annotation,
    CaseMetadata,
    DatasetApproval,
    DatasetCase,
    build_dataset,
)
from kestrel.trajectory.evaluation import Evaluation

DEMO = Path(__file__).resolve().parents[1] / "examples/trajectory_evaluation/demo.py"


@pytest.fixture
def synthetic(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("offline evaluation tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", fail)
    root = tmp_path / "synthetic"
    dataset = run_path(str(DEMO))["demo"](root)
    return root, dataset


def test_demo_native_resolution_and_integrity(synthetic):
    root, dataset = synthetic
    evaluation = Evaluation.model_validate_json((root / "mock-evaluation.json").read_bytes())
    citation = evaluation.judgments[0].supporting[0]
    source = root / "synthetic-session.jsonl"
    session = read_pi_session(source)
    assert resolve_native(session, citation).startswith("The analysis included 32 records")
    assert dataset["decisions"][0]["target"]["origin"] == "deterministic_observation"
    assert dataset["decisions"][0]["question"] == dataset["retrieval"][0]["question"]
    assert dataset["manifest"]["sha256"]["inputs"] == digest_json(dataset["inputs"])
    text = json.dumps(dataset["inputs"])
    assert all(term not in text for term in ("target", "Discarded branch", "audit", "0.98"))
    source.write_bytes(source.read_bytes().replace(b"Quoted result", b"Edited result"))
    with pytest.raises(ValueError, match="changed"):
        resolve_native(session, citation)
    source.unlink()
    with pytest.raises(FileNotFoundError):
        resolve_native(session, citation)
    trace_file = root / "private-report/trace.json"
    trace_file.write_text("{}")
    with pytest.raises(ValueError, match="digest"):
        load_trace_export(trace_file.parent)


def test_projection_refuses_siblings_and_checks_timestamp_independent_order(synthetic):
    root, dataset = synthetic
    research, trace = load_trace_export(root / "private-report")
    case = dataset["manifest"]["cases"][0]
    user, tip = (item["observation_ref"] for item in case["source_map"].values())
    discarded = tip.replace("/answer", "/discarded")
    with pytest.raises(ValueError, match="requested saved path"):
        project_trace(research, trace, tip_ref=tip, selected_blocks={(discarded, 0)})
    result = project_trace(research, trace, tip_ref=tip, selected_blocks={(tip, 0), (user, 0)})
    assert [step["source"] for step in result.state["steps"]] == ["user", "agent"]
    trace["events"][2]["text_blocks"][0]["text"] = "Transformed content"
    transformed = project_trace(research, trace, tip_ref=tip, selected_blocks={(tip, 0)})
    citation = transformed.locate(Citation(path=["steps", 0, "message"]))
    with pytest.raises(ValueError, match="projected text"):
        resolve_native(read_pi_session(root / "synthetic-session.jsonl"), citation)
    trace["source_prefix_sha256"] = "stale"
    with pytest.raises(ValueError, match="snapshot"):
        project_trace(research, trace, tip_ref=tip, selected_blocks={(tip, 0)})


def request_fixture():
    state = {
        "schema_version": ATIF_VERSION,
        "steps": [
            {
                "step_id": 1,
                "source": "agent",
                "message": "📄 runoff",
                "tool_calls": [
                    {
                        "tool_call_id": "c1",
                        "function_name": "table",
                        "arguments": {"filters": [{"region": "Δ valley", "year": 2025}]},
                    },
                ],
            },
        ],
        "agent": {"name": "fixture", "version": "1"},
    }
    questions = [
        Question(id="a", version=1, instructions="Did it execute?", type="noul"),
        Question(
            id="b",
            version=1,
            instructions="Which class?",
            type="choice",
            criteria={"unknown": "No result", "done": "Complete"},
        ),
        Question(
            id="c",
            version=1,
            instructions="How complete?",
            type="score",
            criteria=["None", "Some", "Complete"],
        ),
        Question(id="d", version=1, instructions="Did it fail?", type="noul"),
        Question(id="e", version=1, instructions="Was output verified?", type="noul"),
    ]
    return Projection(state, {}, ()), questions


def test_raven_batch_nested_sources_partial_answers_and_usage():
    projection, questions = request_fixture()
    payload, request_sha = raven.prepare_request(projection, questions)
    approval = raven.ExternalApproval(
        purpose="openrouter_raven",
        request_sha256=request_sha,
        consent_ref="fixture/a",
    )
    sent = []

    def provider(data, key, timeout):
        sent.append(json.loads(data))
        assert data == payload and key == "fixture" and timeout == 60
        base = ["steps", 0, "tool_calls", 0, "arguments", "filters", 0]
        return {
            "id": "fixture-id",
            "model": raven.MODEL,
            "provider": "fixture",
            "usage": {"input_tokens": 128, "output_tokens": 10, "cost": 0.001},
            "answers": {
                "a": {
                    "type": "noul",
                    "noul": 0.9,
                    "evidence": [
                        {
                            "sources": [
                                {"path": [*base, "year"]},
                                {"path": [*base, "region"], "start": 2, "end": 8},
                                {"path": ["steps", 0, "message"], "start": 2, "end": 8},
                                {"path": ["steps", -1, "message"]},
                                {"path": ["steps", 0, "message"], "start": 100, "end": 105},
                            ]
                        }
                    ],
                },
                "b": {"type": "refusal"},
                "c": {"type": "score", "score": 1.3, "confidence": 0.7},
                "e": {"type": "noul", "noul": True},
            },
        }

    result = raven.evaluate(
        projection,
        questions,
        api_key="fixture",
        approval=approval,
        transport=provider,
    )
    expected = ["answered", "abstained", "answered", "unavailable", "invalid_response"]
    assert [answer.status for answer in result.judgments] == expected
    judgment = result.judgments[0]
    assert judgment.unresolved_citations == 2
    assert [resolve_value(projection.state, link.citation) for link in judgment.supporting] == [
        2025,
        "valley",
        "runoff",
    ]
    assert sent[0]["provider"] == {"zdr": True, "allow_fallbacks": False}
    assert result.cost.amount == 0.001 and result.cost.currency == "openrouter_credit"
    assert result.tokens.input == 128 and result.request_sha256 == request_sha
    assert result.judgments[2].value == 1.3 and result.latency_seconds >= 0
    assert result.origin == "model_judgment"


def test_raven_requires_exact_approval_and_does_not_retry():
    projection, questions = request_fixture()
    _, digest = raven.prepare_request(projection, questions)
    approval = raven.ExternalApproval(
        purpose="openrouter_raven",
        request_sha256=digest,
        consent_ref="fixture/a",
    )
    calls = []

    def fail(*args):
        calls.append(True)
        raise raven.RavenError("Raven HTTP 429")

    for changed, grant in ((questions, None), (questions[:-1], approval)):
        with pytest.raises(ValueError, match="approval"):
            raven.evaluate(projection, changed, api_key="fake", approval=grant, transport=fail)
    assert not calls
    with pytest.raises(raven.RavenError, match="429"):
        raven.evaluate(projection, questions, api_key="fake", approval=approval, transport=fail)
    assert calls == [True]


def test_large_payload_is_preserved_and_bounded(monkeypatch):
    projection, questions = request_fixture()
    projection.state["steps"][0]["message"] = "rainfall " * 200_000
    payload, _ = raven.prepare_request(projection, questions)
    assert len(payload) > 1_000_000
    assert json.loads(payload)["state"] == projection.state
    monkeypatch.setattr(raven, "MAX_REQUEST_BYTES", len(payload) - 1)
    with pytest.raises(ValueError, match="40 MB"):
        raven.prepare_request(projection, questions)


def test_dataset_gates_versions_reproducibility_and_split_overlap(synthetic):
    _, data = synthetic
    stored = data["manifest"]["cases"][0]
    metadata = CaseMetadata.model_validate(
        {field: stored[field] for field in CaseMetadata.model_fields}
    )
    state = data["inputs"][0]["state"]
    row = data["decisions"][0]
    annotation = Annotation.model_validate(
        {
            **row["target"],
            "question": row["question"],
            "supporting": [link["citation"] for link in row["supporting"]],
        }
    )
    model_revision = Annotation.model_validate(
        {
            **annotation.model_dump(),
            "id": "model-correction",
            "origin": "model_weak_supervision",
            "revises": annotation.id,
            "answer": False,
            "status": "negative",
        }
    )
    case = DatasetCase(metadata, Projection(state, {}, ()), [annotation, model_revision])
    related = replace(
        case,
        metadata=metadata.model_copy(
            update={
                "id": "test-copy",
                "split": "test",
                "task": "new-id",
                "groups": ["different group"],
                "research_record": metadata.research_record.model_copy(
                    update={
                        "sha256": digest_json("other"),
                    }
                ),
            }
        ),
    )
    grants = [
        DatasetApproval(case_sha256=record.digest(), consent_ref="fixture", purpose=purpose)
        for record in (case, related)
        for purpose in ("local_dataset_export", "internal_model_training")
    ]
    with pytest.raises(ValueError, match="training permission"):
        build_dataset([case], grants[:1], version="v1")
    with pytest.raises(ValueError, match="split overlap"):
        build_dataset([case, related], grants, version="v1")
    output = build_dataset([case], grants, version="v1")
    assert output == build_dataset([case], list(reversed(grants)), version="v1")
    assert [example["target"]["answer"] for example in output["decisions"]] == [True, False]
    assert output["decisions"][1]["target"]["revises"] == annotation.id
    assert output["decisions"][1]["target"]["origin"] == "model_weak_supervision"
    assert len(output["inputs"]) == 1


def test_pi_cli_export_links_native_messages(synthetic, monkeypatch):
    from typer.testing import CliRunner

    from kestrel.cli import app

    root, dataset = synthetic
    case = dataset["manifest"]["cases"][0]
    user, tip = (item["observation_ref"] for item in case["source_map"].values())
    selection = root / "selection.json"
    selection.write_text(json.dumps({"tip_ref": tip, "blocks": [[user, 0], [tip, 0]]}))
    questions = root / "questions.json"
    questions.write_text(json.dumps([dataset["decisions"][0]["question"]]))
    exported, plan = root / "reviewed", root / "plan"
    runner = CliRunner()

    def invoke(*args):
        result = runner.invoke(app, ["raven", *map(str, args), "--json"])
        return result.exit_code, json.loads(result.stdout)

    assert invoke("export", root / "private-report", selection, exported)[0] == 0
    code, preview = invoke(
        "prepare",
        exported / "atif.json",
        questions,
        plan,
        "--source-map",
        exported / "source-map.json",
    )
    assert code == 0
    question = dataset["decisions"][0]["question"]
    monkeypatch.setenv("OPENROUTER_API_KEY", "mock")
    monkeypatch.setattr(
        raven,
        "_post",
        lambda *_: {
            "answers": {
                question["id"]: {
                    "type": "noul",
                    "noul": 0.8,
                    "evidence": [{"sources": [{"path": ["steps", 1, "message"]}]}],
                }
            }
        },
    )
    assert (
        invoke(
            "approve",
            plan,
            "--request-sha256",
            preview["request_sha256"],
            "--scope-sha256",
            preview["scope_sha256"],
            "--consent-ref",
            "test-consent",
        )[0]
        == 0
    )
    assert invoke("run", plan)[0] == 0
    code, doc = invoke("inspect", plan)
    assert code == 0
    evidence = doc["evidence"][0]
    assert evidence["native_status"] == "resolved"
    assert evidence["anchor"]["observation_ref"] == tip
    assert evidence["value"].startswith("Quoted result")
    (root / "synthetic-session.jsonl").unlink()
    code, doc = invoke("inspect", plan)
    assert code == 1
    assert doc["status"] == "unavailable_evidence"
    assert doc["evidence"][0]["native_status"] == "unavailable"


def test_http_failure_keeps_only_safe_route_diagnostics():
    from io import BytesIO
    from urllib.error import HTTPError

    response = BytesIO(b'{"error":{"message":"No endpoints found matching your data policy"}}')
    failure = raven._http_failure(
        HTTPError(raven.ENDPOINT, 404, "unsanitized upstream detail", {}, response)
    )
    assert failure.http_status == 404
    assert failure.reason == "provider_data_policy"
    assert str(failure) == "Raven HTTP 404"
    assert response.closed
