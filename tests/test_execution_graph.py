"""Offline execution graph evidence and coverage."""

import json

from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.execution_graph import build_execution_graph
from tests.test_kosmos_logs import CHILD, EXTRA, MISSING, PROJECT, SESSION


def test_graph_evidence_and_deduplication(tmp_path):
    def write(name, obj):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj))

    write("manifest.json", {"session_id": SESSION, "project_id": PROJECT})
    write(
        "usage_session.json",
        {
            "executions": [
                {"execution_id": CHILD, "execution_type": "trajectory", "cost_usd": 2},
                {"execution_id": CHILD, "execution_type": "trajectory", "cost_usd": 2},
                {"execution_id": MISSING, "execution_type": "trajectory", "cost_usd": None},
            ],
            "subagent_cost_usd": 999,
        },
    )
    write("project_tasks.json", [{"id": EXTRA}])
    write(f"trajectories/{CHILD}.json", {"session_id": SESSION, "task_summary": "SECRET"})
    write(
        "conversation.json",
        {
            "messages": [
                {"role": "tool", "name": "run_cell", "content": f"verifier {CHILD} SECRET"},
                {
                    "role": "assistant",
                    "tool_calls": [{"name": "wait_for_subagents", "arguments": {"ids": [CHILD]}}],
                },
            ]
        },
    )
    (tmp_path / "spans.jsonl").write_text(
        json.dumps({"execution_id": CHILD, "parent_id": EXTRA, "role": "unknown"}) + "\n"
    )
    graph = build_execution_graph(tmp_path)
    assert "SECRET" not in json.dumps(graph)
    child = next(n for n in graph["nodes"] if n["id"] == CHILD)
    assert child["cost_usd"] == 2
    assert {e["type"] for e in graph["edges"] if e["to"] == f"trajectory:{CHILD}"} >= {
        "usage_membership",
        "notebook_output_mention",
        "wait_reference",
        "task_parent",
        "span_parent_assertion",
    }
    assert graph["coverage"] == {
        "trajectories": 3,
        "unlinked_trajectories": 2,
        "ambiguous_trajectories": 1,
        "missing_usage_trajectories": 2,
        "usage_conflicts": 0,
    }
    result = CliRunner().invoke(app, ["runs", "execution-graph", str(tmp_path)])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == graph


def test_missing_and_conflicting_usage(tmp_path):
    assert build_execution_graph(tmp_path)["nodes"] == []
    (tmp_path / "usage_session.json").write_text(
        json.dumps(
            {
                "executions": [
                    {"execution_id": CHILD, "cost_usd": 1},
                    {"execution_id": CHILD, "cost_usd": 2},
                ]
            }
        )
    )
    graph = build_execution_graph(tmp_path)
    assert graph["nodes"][0]["cost_usd"] is None
    assert graph["coverage"]["usage_conflicts"] == 1
    assert graph["coverage"]["unlinked_trajectories"] == 1
