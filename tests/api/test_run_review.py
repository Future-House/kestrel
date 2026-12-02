"""Offline review checks: inspect only an identified benchmark and its recorded evidence."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from kestrel.api.app import Settings, create_app
from kestrel.models.batch import BatchItem, BatchRun

from .conftest import make_agent_run


def test_synthetic_catalog_fixture_is_browsable():
    runs = Path(__file__).resolve().parents[1] / "fixtures" / "run_catalog"
    with TestClient(create_app(Settings(runs_dir=runs)), base_url="http://localhost") as client:
        catalog = client.get("/api/run-catalog").json()["runs"]
        assert any(run["run_id"] == "batch:demo-synthetic:demo-synthetic" for run in catalog)
        review = client.get("/api/runs/batch:demo-synthetic:demo-synthetic/review")
    assert review.status_code == 200
    body = review.json()
    kinds = {n["kind"] for n in body["nodes"]}
    assert {"run", "task", "session", "message", "tool_call", "execution"} <= kinds
    task = next(n for n in body["nodes"] if n["kind"] == "task")
    assert task["score"] == 1.0
    assert task["usage"]["source"] == "synthetic_fixture"
    assert task["usage"]["tokens"]["input"] is not None
    assert task["usage"]["tokens"]["output"] is not None
    assert task["usage"]["cost"]["kind"] == "estimate"
    assert task["usage"]["cost"]["currency"] == "USD"
    assert task["usage"]["elapsed_seconds"] is not None
    assert any(a["kind"] == "answer" and a["text"] for a in task["activity"])
    assert any(a["kind"] == "tool_call" for a in task["activity"])
    assert any(n["kind"] == "message" and n["parent"] for n in body["nodes"])
    assert set(body["provenance"]) <= {"case", "replicate", "agent", "agent version"}


def test_project_chat_and_default_run_catalog(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with TestClient(
        create_app(Settings(runs_dir=tmp_path / "runs", chat="replay", allow_writes=True)),
        base_url="http://localhost",
    ) as client:
        assert client.get("/api/session").json()["workspace"] == tmp_path.name
        assert client.get("/api/chat").json()["engine"] == "replay"
        assert client.get("/api/run-catalog").json()["runs"] == []


def test_batch_catalog_requires_a_matching_local_result(runs_dir, tmp_path):
    harvest_root = tmp_path / "harvest"
    batch_dir = harvest_root / "batches" / "offline"
    batch_dir.mkdir(parents=True)
    result = make_agent_run("toy", 0.5)
    result_path = batch_dir / "result.json"
    result_path.write_text(result.model_dump_json())
    (batch_dir / "alias.json").symlink_to(result_path)
    (batch_dir / "mismatch.json").write_text(result.model_dump_json())
    item = BatchItem(
        artifact="PRIVATE_SOURCE",
        artifact_id=result.artifact_id,
        status="complete",
        replicate=1,
        case_id="case-a",
        result_path="/previous/folder/result.json",
    )
    batch = BatchRun(
        repeats=1,
        items=[
            item,
            item.model_copy(update={"result_path": "alias.json"}),
            item.model_copy(update={"result_path": "mismatch.json", "artifact_id": "other"}),
        ],
    )
    (batch_dir / "batch.json").write_text(batch.model_dump_json())
    with TestClient(
        create_app(Settings(runs_dir=runs_dir, kosmos_logs_dir=harvest_root)),
        base_url="http://localhost",
    ) as client:
        catalog = client.get("/api/run-catalog").json()["runs"]
        assert [run["run_id"] for run in catalog] == ["run-a", "batch:offline:result"]
        assert "group" not in catalog[0]
        assert catalog[1]["group"] == "offline/case-a" and catalog[1]["label"] == "result"
        response = client.get("/api/runs/batch:offline:result/review")
        assert response.status_code == 200
        assert "/previous/" not in response.text and "PRIVATE_SOURCE" not in response.text
        review = response.json()
        assert review["provenance"]["replicate"] == "1"
        assert review["nodes"][0]["label"] == "offline/case-a/result"
        assert review["nodes"][1]["score"] == 0.5
        assert client.get("/api/runs/batch:offline:alias/review").status_code == 404


def test_projection_catalog_trace_and_attribution(runs_dir, tmp_path):
    root = tmp_path / "harvests"
    harvest = root / "attached"
    harvest.mkdir(parents=True)
    foreign = root / "standalone"
    foreign.mkdir()

    def write(directory, name, data):
        (directory / name).write_text(json.dumps(data))

    write(
        harvest,
        "manifest.json",
        {
            "persona_id": "persona-1", "project_id": "p1", "session_id": "s1",
            "project_task_ids": ["job-1", "job-2"],
        },
    )
    write(foreign, "manifest.json", {"run_id": "arbitrary-provider-run", "session_id": "s2"})
    (runs_dir / "arbitrary-provider-run").symlink_to(foreign, target_is_directory=True)
    (runs_dir / "empty").mkdir()
    write(
        harvest,
        "usage_session.json",
        {
            "execution_id": "s1",
            "cost_usd": 0,
            "subagent_cost_usd": 999,
            "executions": [
                {"execution_id": "job-1", "cost_usd": 2, "input_token_count": 0},
                {"execution_id": "job-1", "cost_usd": 2, "input_token_count": 0},
                {"execution_id": "job-2", "cost_usd": 4},
                {"execution_id": "job-2", "cost_usd": 5},
                {"execution_id": "unlinked", "cost_usd": 999},
            ],
        },
    )
    write(
        harvest,
        "conversation.json",
        {
            "messages": [
                {
                    "role": "assistant",
                    "content": "PRIVATE_MESSAGE",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "function": {
                                "name": "wait_for_subagents",
                                "arguments": "PRIVATE_ARGUMENTS",
                            },
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "call-1", "content": "TOOL_OUTPUT"},
                {"role": "tool", "tool_call_id": "unknown", "content": "UNMATCHED_OUTPUT"},
            ]
        },
    )
    results = runs_dir / "run-a/agent_runs/case-a/des-a"
    result_file = results / "reference.json"
    result = json.loads(result_file.read_text())
    result["results"][0]["response"] = {
        "answer": "PRIVATE_ANSWER",
        "citations": ["PRIVATE_SOURCE"],
        "trace": {
            "kind": "kosmos_complete_log_index",
            "kosmos_log_dir": str(harvest),
            "session_id": "s1",
            "project_id": "p1",
        },
    }
    write(results, "reference.json", result)
    with TestClient(
        create_app(Settings(runs_dir=runs_dir, kosmos_logs_dir=root)), base_url="http://localhost"
    ) as client:
        assert [r["run_id"] for r in client.get("/api/runs?catalog=true").json()["runs"]] == [
            "run-a"
        ]
        response = client.get("/api/runs/run-a/review")
        assert response.status_code == 200
        assert str(tmp_path) not in response.text
        assert "PRIVATE_SOURCE" not in response.text
        assert "999" not in response.text
        data = response.json()
        assert len({n["id"] for n in data["nodes"]}) == len(data["nodes"])
        nodes = {n["label"]: n for n in data["nodes"]}
        assert nodes["persona-1"]["kind"] == "persona"
        assert nodes["des-a"]["metrics"][0]["metric_id"] == "integrity.schema_valid"
        assert nodes["run-a"]["score"] is None
        def activity_text(kind: str) -> str:
            return " ".join(
                a["text"]
                for n in data["nodes"]
                if n["kind"] == kind
                for a in n.get("activity") or []
            )

        assert "PRIVATE_MESSAGE" in activity_text("message")
        assert "PRIVATE_ARGUMENTS" in activity_text("tool_call")
        call = next(n for n in data["nodes"] if n["kind"] == "tool_call")
        assert nodes["tool 1"]["parent"] == call["id"]
        assert nodes["tool 2"]["parent"] == nodes["s1"]["id"]
        assert "TOOL_OUTPUT" in activity_text("message")
        assert "PRIVATE_ANSWER" in activity_text("task")
        for n in data["nodes"]:
            if n["kind"] in {"message", "tool_call"}:
                assert n["execution"] is n["score"] is None
        assert nodes["s1"]["execution"]["usd"] == 0
        assert nodes["job-1"]["execution"]["usd"] == 2
        assert nodes["job-2"]["execution"]["usd"] is None
        assert nodes["unlinked"]["execution"] is None
        assert {link["kind"] for link in data["links"]} >= {
            "usage_membership",
            "matched session and project",
            "recorded_tool_call",
            "tool_response",
        }
        assert client.get("/api/runs/arbitrary-provider-run/review").status_code == 404

        # A subsequent harvest at the same path can no longer substantiate this task.
        write(harvest, "manifest.json", {"project_id": "p1", "session_id": "s2"})
        assert all(
            n["kind"] != "session" for n in client.get("/api/runs/run-a/review").json()["nodes"]
        )
        # A link to another directory is not a substitute, even inside the harvest root.
        result["results"][0]["response"]["trace"]["session_id"] = "s2"
        alias = root / "alias"
        alias.symlink_to(harvest, target_is_directory=True)
        result["results"][0]["response"]["trace"]["kosmos_log_dir"] = str(alias)
        write(results, "reference.json", result)
        assert all(
            n["kind"] != "session" for n in client.get("/api/runs/run-a/review").json()["nodes"]
        )
