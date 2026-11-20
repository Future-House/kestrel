"""The browser usage endpoints are read-only projections of local records."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from kestrel.api.app import Settings, create_app


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _harvest(path: Path, session: str, *, project: str = "p", **manifest) -> None:
    _write(
        path / "manifest.json",
        {
            "session_id": session,
            "project_id": project,
            "run_id": "same-local-run-id",
            "job_name": "recorded-job",
            "errors": [{"detail": "PRIVATE"}],
            **manifest,
        },
    )


def _client(runs: Path, harvests: Path | None = None) -> TestClient:
    return TestClient(
        create_app(Settings(runs_dir=runs, kosmos_logs_dir=harvests)),
        base_url="http://127.0.0.1",
    )


def test_harvests_union_siblings_and_preserve_execution_models(runs_dir: Path, tmp_path: Path):
    root = tmp_path / "harvests"
    child = {
        "execution_id": "shared",
        "cost_usd": 2,
        "input_token_count": 18,
        "by_model": [
            {"model": "a", "cost_usd": 0, "input_token_count": 3},
            {"model": "b", "cost_usd": 2, "input_token_count": 15, "prompt": "PRIVATE"},
        ],
    }
    for i in (1, 2):
        dest = root / "nested" / f"run-{i}"
        session = f"s{i}"
        _harvest(dest, session, foreign_execution_ids=["foreign"],
                 project_task_ids=["missing", "shared"])
        _write(
            dest / "usage_session.json",
            {
                "execution_id": session,
                "cost_usd": i,
                "subagent_cost_usd": 999,
                "executions": [
                    child, child, {"execution_id": "foreign", "cost_usd": 100},
                    {"execution_id": "unlinked", "cost_usd": 100},
                    {"execution_id": f"s{3 - i}", "execution_type": "session", "cost_usd": 100},
                ],
            },
        )
        _write(dest / "session.json", [{"id": session, "created_at": "2026-01-01T00:00:00Z"}])
        _write(
            dest / "trajectories/shared.json",
            {
                "started_at": "2026-01-01T00:00:01Z",
                "parent_trajectory_id": "parent",
                "agent_state": "PRIVATE",
                "query": "PRIVATE",
            },
        )
        _write(dest / "conversation.json", {"messages": [{"content": "PRIVATE"}]})
    api = _client(runs_dir, root)
    response = api.get("/api/usage")
    assert response.status_code == 200
    assert "PRIVATE" not in response.text
    index = response.json()
    assert [r["key"] for r in index["harvests"]] == ["nested/run-1", "nested/run-2"]
    assert index["projects"][0]["coverage"] == {
        "known_usd": 5,
        "with_cost": 3,
        "executions": 4,
        "conflicting_costs": 0,
    }
    response = api.get("/api/usage/harvest", params={"key": "nested/run-1"})
    assert "PRIVATE" not in response.text
    detail = response.json()
    assert detail["pipeline"] == "recorded-job"
    assert detail["usage_status"] == "completeness unknown"
    assert detail["coverage"]["known_usd"] == 3
    assert detail["remainder"]["usd"] == 999  # displayed separately, never added
    assert detail["foreign_excluded"] == 1
    rows = {e["execution_id"]: e for e in detail["executions"]}
    assert rows["s1"]["association"] == "requested session"
    assert rows["s1"]["created_at"] == "2026-01-01T00:00:00+00:00"
    assert rows["missing"]["usd"] is None
    assert rows["missing"]["association"] == "project task only"
    assert rows["shared"]["shared"] is True
    assert rows["shared"]["association"] == "usage membership"
    assert rows["shared"]["parent_assertions"] == [
        {"field": "parent_trajectory_id", "id": "parent"}
    ]
    assert rows["shared"]["started_at"] == "2026-01-01T00:00:01+00:00"
    assert rows["shared"]["by_model"] == [
        {"model": "a", "usd": 0, "input": 3, "output": None},
        {"model": "b", "usd": 2, "input": 15, "output": None},
    ]


def test_conflicting_and_cross_project_ids_are_omitted(runs_dir: Path, tmp_path: Path):
    for i, project in enumerate(("p1", "p1", "p2")):
        path = tmp_path / str(i)
        related = "conflict" if project == "p1" else "other"
        _harvest(path, f"session-{i}", project=project,
                 project_task_ids=[related, "cross-project"])
        _write(
            path / "usage_session.json",
            {
                "executions": [
                    {"execution_id": "conflict" if project == "p1" else "other", "cost_usd": i},
                    {"execution_id": "cross-project", "cost_usd": 100},
                ]
            },
        )
    projects = _client(runs_dir, tmp_path).get("/api/usage").json()["projects"]
    assert [p["cross_project_excluded"] for p in projects] == [1, 1]
    assert projects[0]["coverage"]["known_usd"] is None
    assert projects[0]["coverage"]["conflicting_costs"] == 1
    assert projects[1]["coverage"]["known_usd"] == 2


def test_denied_missing_and_unposted_usage_are_distinct(runs_dir: Path, tmp_path: Path):
    root = tmp_path / "harvests"
    _harvest(root / "denied", "s", stop_reason="timeout", status_codes={"usage_session": 403})
    # A stale usage file must not override the most recent collection error.
    _write(root / "denied/usage_session.json", {"execution_id": "s", "cost_usd": 1})
    _write(root / "bad/manifest.json", {"run_id": "bad"})
    _write(root / "bad/usage_session.json", None)
    _harvest(root / "unposted", "s3")
    _write(root / "unposted/usage_session.json", {"execution_id": "s3", "cost_usd": 0})
    api = _client(runs_dir, root)
    denied = api.get("/api/usage/harvest", params={"key": "denied"}).json()
    assert (denied["status"], denied["usage_status"], denied["usage_http"]) == (
        "incomplete",
        "unavailable",
        403,
    )
    assert denied["executions"][0]["usd"] is None
    bad = api.get("/api/usage/harvest", params={"key": "bad"}).json()
    assert (bad["status"], bad["executions"], bad["coverage"]["known_usd"]) == (
        "unavailable",
        [],
        None,
    )
    unposted = api.get("/api/usage/harvest", params={"key": "unposted"}).json()
    assert (unposted["usage_status"], unposted["coverage"]["known_usd"]) == (
        "may not have posted",
        0,
    )
    assert api.get("/api/usage/harvest", params={"key": "../secret.json"}).status_code == 404
    assert _client(runs_dir).get("/api/usage").json()["harvest_scope"] == "available"
    assert (
        _client(runs_dir, root / "absent").get("/api/usage").json()["harvest_scope"]
        == "unavailable"
    )


def test_usage_discovers_harvests_in_runs_by_default(runs_dir: Path):
    _harvest(runs_dir / "batches" / "example" / "harvest", "session-1")
    index = _client(runs_dir).get("/api/usage").json()
    assert [h["key"] for h in index["harvests"]] == ["batches/example/harvest"]


def test_bench_usage_keeps_snapshot_scopes_and_redacts_payloads(runs_dir: Path):
    result = runs_dir / "run-a/agent_runs/case-a/des-a/reference.json"
    raw = json.loads(result.read_text())
    raw["status"] = "incomplete"
    raw["incomplete_reason"] = "PRIVATE"
    raw["results"][0]["response"] = {"answer": "PRIVATE", "trace": {"source": "PRIVATE"}}
    raw["usage"] = {
        "source": "provider_estimate",
        "completeness": "partial",
        "elapsed_seconds": 2.5,
        "cost": {"amount": 0.125, "currency": "USD", "kind": "estimate"},
        "notes": "PRIVATE",
        "extra": {"query": "PRIVATE"},
        "query": {"execution_id": "e1"},
        "by_model": [{"model": "test-model", "tokens": {"input": 1}}],
    }
    _write(result, raw)
    api = _client(runs_dir)
    response = api.get("/api/usage/bench/run-a")
    assert response.status_code == 200
    assert "PRIVATE" not in response.text
    reference, variant = response.json()["groups"][0]["results"]
    assert reference["status"] == "incomplete"
    assert reference["usage"]["elapsed_seconds"] == 2.5
    assert reference["usage"]["cost"]["kind"] == "estimate"
    assert reference["usage"]["by_model"][0]["tokens"]["input"] == 1
    assert reference["tasks"][0]["usage"] is None
    assert variant["usage"] is None
    result.unlink()
    assert api.get("/api/usage/bench/run-a").json()["groups"][0]["unavailable"] is True
    assert api.get("/api/usage/bench/absent").status_code == 404
