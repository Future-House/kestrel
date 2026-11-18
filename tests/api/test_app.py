"""HTTP behaviour of the local API (needs the `api` extra)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from kestrel.api.app import Settings, create_app

LOCAL = "http://127.0.0.1"


@pytest.fixture
def client(runs_dir: Path) -> TestClient:
    return TestClient(create_app(Settings(runs_dir=runs_dir)), base_url=LOCAL)


def test_health(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["read_only"] is True
    assert body["supported_schemas"]["run"] == ["kestrel.bench_run/v3", "kestrel.bench_run/v2"]
    assert body["supported_schemas"]["agent_runs_manifest"] == ["kestrel.agent_runs_manifest/v1"]


def test_list_and_get(client: TestClient) -> None:
    runs = client.get("/api/runs").json()["runs"]
    assert [r["run_id"] for r in runs] == ["run-a"]
    r = client.get("/api/runs/run-a")
    assert r.status_code == 200
    assert r.json()["run"]["run_id"] == "run-a"
    assert r.json()["path"] == "run-a/run.json"
    a = client.get("/api/runs/run-a/artifacts/case-a/des-a")
    assert a.status_code == 200
    assert a.json()["artifact"]["case_id"] == "case-a"
    rep = client.get("/api/runs/run-a/report")
    assert rep.status_code == 200
    assert rep.headers["content-type"].startswith("text/markdown")


@pytest.mark.parametrize(
    "path",
    [
        "/api/runs/missing",
        "/api/runs/missing/report",
        "/api/runs/run-a/artifacts/case-a/missing",
        "/api/runs/run-a/artifacts/missing/des-a",
        "/api/runs/run-a/agent_runs/case-a/missing",
        "/api/runs/run-a/agent_runs/missing/des-a",
        "/api/runs/missing/agent_runs/case-a/des-a",
        "/api/unknown",
    ],
)
def test_404(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code == 404
    assert r.json()["error"] == "not_found"


@pytest.mark.parametrize(
    "path",
    [
        "/api/runs/..%2Fsecret.json",
        "/api/runs/%2E%2E/report",
        "/api/runs/run-a/artifacts/..%2F..%2F..%2Fsecret/x",
        "/api/runs/run-a/artifacts/case-a/..%2F..%2Frun",
        "/api/runs/run-a/artifacts/%2E%2E/%2E%2E",
        "/api/runs/..%5C..%5Csecret.json",
        "/api/runs/run-a/../../secret.json",
        "/api/runs/%252E%252E/report",
        "/api/runs/run-a/agent_runs/..%2F..%2F..%2Fsecret/x",
        "/api/runs/run-a/agent_runs/case-a/..%2F..%2F..%2F..%2Fsecret.json",
        "/api/runs/run-a/agent_runs/%2E%2E/%2E%2E",
    ],
)
def test_traversal_attempts(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code in (400, 404)
    assert "do-not-serve" not in r.text


def test_schema_drift_is_422(client: TestClient, runs_dir: Path) -> None:
    (runs_dir / "run-a" / "run.json").write_text('{"schema_version": "kestrel.bench_run/v1"}')
    r = client.get("/api/runs/run-a")
    assert r.status_code == 422
    body = r.json()
    assert body["error"] == "schema_validation_failed"
    assert body["schema_version"] == "kestrel.bench_run/v1"
    assert body["errors"]


def test_agent_runs(client: TestClient) -> None:
    r = client.get("/api/runs/run-a/agent_runs/case-a/des-a")
    assert r.status_code == 200
    body = r.json()
    assert body["path"] == "run-a/agent_runs/case-a/des-a/manifest.json"
    assert body["manifest"]["variants"] == {"drop:x": "variant__drop_x.json"}
    assert body["reference"]["results"][0]["score"] == 1.0
    assert body["variants"]["drop:x"]["results"][0]["score"] == 0.0


def test_agent_runs_unsafe_manifest_is_422(client: TestClient, runs_dir: Path) -> None:
    mp = runs_dir / "run-a" / "agent_runs" / "case-a" / "des-a" / "manifest.json"
    m = json.loads(mp.read_text())
    m["reference"] = "../../../../secret.json"
    mp.write_text(json.dumps(m))
    r = client.get("/api/runs/run-a/agent_runs/case-a/des-a")
    assert r.status_code == 422
    assert "do-not-serve" not in r.text


def test_v2_run_served_as_v3(client: TestClient, runs_dir: Path) -> None:
    from tests.api.conftest import make_v2_run_dict

    (runs_dir / "run-a" / "run.json").write_text(json.dumps(make_v2_run_dict("run-a")))
    run = client.get("/api/runs/run-a").json()["run"]
    assert run["schema_version"] == "kestrel.bench_run/v3"
    assert run["migrated_from"] == "kestrel.bench_run/v2"
    assert run["environment"]["git_commit"] is None


def test_read_only(client: TestClient) -> None:
    for method in ("post", "put", "delete", "patch"):
        r = getattr(client, method)("/api/runs/run-a")
        assert r.status_code == 405, method


def test_rejects_non_loopback_host(runs_dir: Path) -> None:
    c = TestClient(create_app(Settings(runs_dir=runs_dir)), base_url="http://evil.example")
    assert c.get("/api/runs").status_code == 400


def test_cors_only_dev_origin(client: TestClient) -> None:
    ok = client.get("/api/runs", headers={"Origin": "http://127.0.0.1:5173"})
    assert ok.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"
    bad = client.get("/api/runs", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in bad.headers
    pre = client.options(
        "/api/runs",
        headers={"Origin": "http://127.0.0.1:5173", "Access-Control-Request-Method": "POST"},
    )
    assert pre.status_code == 400


def test_security_headers_and_no_cdn_docs(client: TestClient) -> None:
    r = client.get("/api/runs")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"
    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    assert client.get("/api/openapi.json").status_code == 200


def test_serves_built_ui(runs_dir: Path, tmp_path: Path) -> None:
    ui = tmp_path / "dist"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("<!doctype html><title>kestrel</title>")
    (ui / "assets" / "app.js").write_text("console.log(1)")
    c = TestClient(create_app(Settings(runs_dir=runs_dir, ui_dir=ui)), base_url=LOCAL)
    assert "kestrel" in c.get("/").text
    assert c.get("/assets/app.js").status_code == 200
    assert c.get("/assets/../../secret.json").status_code == 404
    assert c.get("/api/runs").status_code == 200  # API routes win over the static mount


def test_no_ui_message(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "No built UI" in r.text
