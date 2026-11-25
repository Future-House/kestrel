"""Write plumbing: read-only default, CSRF/Origin/JSON, sha256 409, validation 422, actor,
agent-session refusal, audit, history. All offline."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from kestrel.api.app import Settings, create_app
from kestrel.api.files import sha256_file

from .conftest import ACTOR

LOCAL = "http://127.0.0.1"
TOKEN = "t" * 40


def make_client(
    ws: Path, *, writes: bool = True, actor: str | None = ACTOR, origins: tuple[str, ...] = ()
) -> TestClient:
    app = create_app(
        Settings(
            workspace=ws, allow_writes=writes, actor=actor, csrf_token=TOKEN, dev_origins=origins
        )
    )
    return TestClient(app, base_url=LOCAL, headers={"X-Kestrel-Token": TOKEN})


@pytest.fixture
def client(workspace_dir: Path) -> TestClient:
    return make_client(workspace_dir)


def view(client: TestClient, rel: str) -> dict:
    r = client.get("/api/workspace/variants", params={"path": rel})
    assert r.status_code == 200, r.text
    return r.json()


def post(client: TestClient, path: str, body: dict, **kw):
    return client.post(path, json=body, **kw)


def some_proposed_id(client: TestClient, rel: str) -> tuple[str, dict]:
    v = view(client, rel)
    # the fixture's variants are all approved; reject one first to get a non-approved target
    return v["variant_set"]["variants"][0]["id"], v


# ---------------------------------------------------------------- read-only default / CSRF


def test_read_only_default_refuses_writes(workspace_dir: Path, variants_rel: str) -> None:
    c = make_client(workspace_dir, writes=False)
    sha = view(c, variants_rel)["sha256"]
    r = post(
        c,
        "/api/workspace/variants/approve",
        {"path": variants_rel, "expected_sha256": sha, "ids": ["x"]},
    )
    assert r.status_code == 405 and r.json()["error"] == "writes_disabled"
    assert c.get("/api/health").json()["read_only"] is True


def test_validate_is_allowed_without_write_mode(workspace_dir: Path) -> None:
    c = make_client(workspace_dir, writes=False)
    r = post(c, "/api/workspace/validate", {"kind": "agent_spec", "text": "name: x\nbogus: 1\n"})
    assert r.status_code == 200 and r.json()["ok"] is False
    assert any("bogus" in e for e in r.json()["errors"])


def test_token_required(client: TestClient, variants_rel: str) -> None:
    body = {"path": variants_rel, "expected_sha256": "sha256:0", "ids": ["x"]}
    for headers in ({"X-Kestrel-Token": ""}, {"X-Kestrel-Token": "wrong"}):
        r = post(client, "/api/workspace/variants/approve", body, headers=headers)
        assert r.status_code == 403 and r.json()["error"] == "bad_token"
    bare = TestClient(client.app, base_url=LOCAL)
    assert post(bare, "/api/workspace/variants/approve", body).status_code == 403


def test_origin_checked(client: TestClient, workspace_dir: Path, variants_rel: str) -> None:
    body = {"path": variants_rel, "expected_sha256": "sha256:0", "ids": ["x"]}
    path = "/api/workspace/variants/approve"
    origin = "http://localhost:5173"
    for rejected in ("http://evil.example", origin):
        r = post(client, path, body, headers={"Origin": rejected})
        assert r.status_code == 403 and r.json()["error"] == "bad_origin"
    same = post(client, path, body, headers={"Origin": LOCAL})
    assert same.status_code == 409  # same-origin passes the guard, then stale sha fails
    configured = make_client(workspace_dir, origins=(origin,))
    allowed = post(configured, path, body, headers={"Origin": origin})
    assert allowed.status_code == 409


def test_json_only(client: TestClient, variants_rel: str) -> None:
    r = client.post(
        "/api/workspace/variants/approve",
        content="path=x",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 415
    r = client.post(
        "/api/workspace/variants/approve", content="{}", headers={"Content-Type": "text/plain"}
    )
    assert r.status_code == 415


def test_session_endpoint_exposes_token_and_actor(client: TestClient) -> None:
    j = client.get("/api/session").json()
    assert j["csrf_token"] == TOKEN and j["actor"] == ACTOR and j["writes_allowed"] is True
    unset = make_client(client.app.state.workspace.root, actor=None)
    j = unset.get("/api/session").json()
    assert j["actor"] is None and "kestrel config set actor" in j["actor_help"]


def test_other_methods_rejected(client: TestClient) -> None:
    assert client.put("/api/workspace/variants/approve", json={}).status_code == 405
    assert client.delete("/api/workspace/variants/approve").status_code == 405


def test_unknown_body_fields_rejected_with_all_errors(client: TestClient) -> None:
    r = post(client, "/api/workspace/variants/approve", {"path": 1, "bogus": True})
    assert r.status_code == 422 and len(r.json()["errors"]) >= 3


# ---------------------------------------------------------------- traversal / reads


@pytest.mark.parametrize(
    "path",
    [
        "../secret.yaml",
        "suites/../workspace.yaml",
        ".kestrel/audit.jsonl",
        "/etc/passwd",
        "runs/x/run.json",
        "suites/bench/%2e%2e/suite.yaml",
        "suites/nope/suite.yaml",
    ],
)
def test_traversal_is_404(client: TestClient, path: str) -> None:
    for ep in ("/api/workspace/doc", "/api/workspace/variants", "/api/workspace/history"):
        assert client.get(ep, params={"path": path}).status_code == 404


def test_doc_kinds_and_validation(client: TestClient) -> None:
    d = client.get(
        "/api/workspace/doc", params={"path": "suites/bench/agents/toy-science-agent.yaml"}
    ).json()
    assert d["kind"] == "agent_spec" and d["validation"]["ok"] and d["sha256"].startswith("sha256:")
    d = client.get(
        "/api/workspace/doc", params={"path": "suites/bench/cases/dev-lit-evidence.yaml"}
    ).json()
    assert d["kind"] == "request" and d["validation"]["ok"]


def test_workspace_overview(client: TestClient) -> None:
    j = client.get("/api/workspace").json()
    assert j["suites"][0]["provenance"] == "synthetic_fixture"
    assert j["runs"] == 0


# ---------------------------------------------------------------- variant workflow


def test_reject_then_approve_stamps_actor_and_logs(
    client: TestClient, variants_rel: str, workspace_dir: Path
) -> None:
    v = view(client, variants_rel)
    vid = v["variant_set"]["variants"][0]["id"]
    assert v["actor"] == ACTOR
    r = post(
        client,
        "/api/workspace/variants/reject",
        {"path": variants_rel, "expected_sha256": v["sha256"], "ids": [vid]},
    )
    assert r.status_code == 200, r.text
    v2 = r.json()
    assert v2["sha256"] != v["sha256"]
    got = {x["id"]: x for x in v2["variant_set"]["variants"]}[vid]
    assert got["status"] == "rejected" and got["approved_by"] is None
    last = v2["log"][-1]
    assert (last["actor"], last["action"], last["target"]) == (ACTOR, "reject_variant", vid)
    r = post(
        client,
        "/api/workspace/variants/approve",
        {"path": variants_rel, "expected_sha256": v2["sha256"], "ids": [vid]},
    )
    assert r.status_code == 200
    got = {x["id"]: x for x in r.json()["variant_set"]["variants"]}[vid]
    assert got["status"] == "approved" and got["approved_by"] == ACTOR
    assert r.json()["log"][-1]["actor"] == ACTOR
    audit = [
        json.loads(x) for x in (workspace_dir / ".kestrel/audit.jsonl").read_text().splitlines()
    ]
    assert [a["action"] for a in audit] == ["variants.reject", "variants.approve"]
    assert all(a["outcome"] == "ok" and a["actor"] == ACTOR for a in audit)


def test_approval_cannot_target_nothing(client: TestClient, variants_rel: str) -> None:
    sha = view(client, variants_rel)["sha256"]
    r = post(
        client,
        "/api/workspace/variants/approve",
        {"path": variants_rel, "expected_sha256": sha, "ids": []},
    )
    assert r.status_code == 422 and "no implicit 'all'" in r.json()["errors"][0]


def test_unknown_variant_id_is_422(client: TestClient, variants_rel: str) -> None:
    sha = view(client, variants_rel)["sha256"]
    r = post(
        client,
        "/api/workspace/variants/approve",
        {"path": variants_rel, "expected_sha256": sha, "ids": ["nope"]},
    )
    assert r.status_code == 422


def test_stale_sha_is_409_and_does_not_write(
    client: TestClient, variants_rel: str, workspace_dir: Path
) -> None:
    v = view(client, variants_rel)
    vid = v["variant_set"]["variants"][0]["id"]
    p = workspace_dir / variants_rel
    p.write_text(p.read_text() + "# edited elsewhere\n")  # an editor/agent touched the file
    before = sha256_file(p)
    r = post(
        client,
        "/api/workspace/variants/reject",
        {"path": variants_rel, "expected_sha256": v["sha256"], "ids": [vid]},
    )
    assert r.status_code == 409
    j = r.json()
    assert (
        j["error"] == "conflict"
        and j["current_sha256"] == before
        and j["expected_sha256"] == v["sha256"]
    )
    assert sha256_file(p) == before  # untouched
    # the version the user saw is still in history, so the UI can diff stale vs current
    h = client.get(
        "/api/workspace/history/object", params={"path": variants_rel, "sha256": v["sha256"]}
    )
    assert h.status_code == 200 and "edited elsewhere" not in h.json()["text"]


def test_edit_validates_every_issue_422(client: TestClient, variants_rel: str) -> None:
    v = view(client, variants_rel)
    target = next(x for x in v["variant_set"]["variants"] if x["kind"] == "mutated")
    r = post(
        client,
        "/api/workspace/variants/edit",
        {
            "path": variants_rel,
            "expected_sha256": v["sha256"],
            "id": target["id"],
            "changes": {
                "split": "weird",
                "expected_effect": {"capability": "c", "direction": "improve"},
            },
        },
    )
    assert r.status_code == 422
    errs = r.json()["errors"]
    assert len(errs) >= 2  # split value AND direction not allowed for 'mutated'
    assert any("split" in e for e in errs) and any("cannot expect direction" in e for e in errs)
    assert view(client, variants_rel)["sha256"] == v["sha256"]  # nothing written


def test_edit_invalidates_approval_and_logs(client: TestClient, variants_rel: str) -> None:
    v = view(client, variants_rel)
    target = next(
        x for x in v["variant_set"]["variants"] if x["status"] == "approved" and x["split"] == "dev"
    )
    r = post(
        client,
        "/api/workspace/variants/edit",
        {
            "path": variants_rel,
            "expected_sha256": v["sha256"],
            "id": target["id"],
            "changes": {"split": "heldout"},
        },
    )
    assert r.status_code == 200, r.text
    got = {x["id"]: x for x in r.json()["variant_set"]["variants"]}[target["id"]]
    assert got["split"] == "heldout" and got["status"] == "proposed" and got["approved_by"] is None
    assert (r.json()["log"][-1]["action"], r.json()["log"][-1]["actor"]) == ("edit_variant", ACTOR)
    bad = post(
        client,
        "/api/workspace/variants/edit",
        {
            "path": variants_rel,
            "expected_sha256": r.json()["sha256"],
            "id": target["id"],
            "changes": {"kind": "neutral"},  # not an editable field
        },
    )
    assert bad.status_code == 422


def test_no_actor_refuses_scientific_writes_with_instructions(
    workspace_dir: Path, variants_rel: str
) -> None:
    c = make_client(workspace_dir, actor=None)
    v = view(c, variants_rel)
    r = post(
        c,
        "/api/workspace/variants/reject",
        {
            "path": variants_rel,
            "expected_sha256": v["sha256"],
            "ids": [v["variant_set"]["variants"][0]["id"]],
        },
    )
    assert r.status_code == 403 and r.json()["error"] == "actor_not_configured"
    assert "kestrel config set actor" in r.json()["detail"]
    assert view(c, variants_rel)["sha256"] == v["sha256"]


def test_unlogged_hand_edits_must_be_reviewed_before_approval(
    client: TestClient, variants_rel: str, workspace_dir: Path
) -> None:
    """An agent/editor change is never silently stamped with the scientist's identity."""
    p = workspace_dir / variants_rel
    p.write_text(p.read_text().replace("split: dev", "split: heldout", 1))
    v = view(client, variants_rel)
    assert v["pending_unlogged"]
    other = next(
        x["id"] for x in v["variant_set"]["variants"] if x["id"] not in v["pending_unlogged"]
    )
    r = post(
        client,
        "/api/workspace/variants/reject",
        {"path": variants_rel, "expected_sha256": v["sha256"], "ids": [other]},
    )
    assert r.status_code == 409 and r.json()["error"] == "unreviewed_changes"
    r = post(
        client,
        "/api/workspace/variants/review",
        {"path": variants_rel, "expected_sha256": v["sha256"]},
    )
    assert r.status_code == 200 and r.json()["pending_unlogged"] == []
    assert r.json()["log"][-1]["actor"] == ACTOR


def test_propose_from_agent_spec_never_overwrites(
    client: TestClient, workspace_dir: Path, variants_rel: str
) -> None:
    r = post(client, "/api/workspace/variants/propose", {"suite": "bench"})
    assert r.status_code == 409  # fixture suite already has an approved set
    (workspace_dir / variants_rel).unlink()
    (workspace_dir / (variants_rel + ".log.jsonl")).unlink()
    r = post(client, "/api/workspace/variants/propose", {"suite": "bench"})
    assert r.status_code == 200, r.text
    vs = r.json()["variant_set"]
    assert vs["proposed_by"].startswith("kestrel-variant-proposer")
    assert all(x["status"] == "proposed" and x["approved_by"] is None for x in vs["variants"])
    assert post(client, "/api/workspace/variants/propose", {"suite": "../x"}).status_code == 404


def test_design_view_hides_heldout(client: TestClient, variants_rel: str) -> None:
    full = view(client, variants_rel)
    assert any(x["split"] == "heldout" for x in full["variant_set"]["variants"])
    d = client.get(
        "/api/workspace/variants", params={"path": variants_rel, "view": "design"}
    ).json()
    assert d["view"] == "design"
    assert all(x["split"] == "dev" for x in d["variant_set"]["variants"])
    held_ids = {x["id"] for x in full["variant_set"]["variants"] if x["split"] == "heldout"}
    assert held_ids and not held_ids & {x["id"] for x in d["variant_set"]["variants"]}
    assert d["n_heldout"] == 0 and "held-out variants are withheld" in d["variant_set"]["notes"]


# ---------------------------------------------------------------- agent session


def test_api_refuses_scientific_actions_in_agent_session(
    client: TestClient, variants_rel: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    v = view(client, variants_rel)
    vid = v["variant_set"]["variants"][0]["id"]
    monkeypatch.setenv("KESTREL_AGENT_SESSION", "1")
    for ep, body in [
        ("approve", {"ids": [vid]}),
        ("reject", {"ids": [vid]}),
        ("review", {}),
    ]:
        r = post(
            client,
            f"/api/workspace/variants/{ep}",
            {"path": variants_rel, "expected_sha256": v["sha256"], **body},
        )
        assert r.status_code == 403 and r.json()["error"] == "agent_session_refused", ep
    r = post(
        client,
        "/api/workspace/variants/edit",
        {
            "path": variants_rel,
            "expected_sha256": v["sha256"],
            "id": vid,
            "changes": {"split": "dev"},
        },
    )
    assert r.status_code == 403
    monkeypatch.delenv("KESTREL_AGENT_SESSION")
    assert view(client, variants_rel)["sha256"] == v["sha256"]


# ---------------------------------------------------------------- history / seen / approved


def test_history_baselines_seen_and_approved(
    client: TestClient, variants_rel: str, workspace_dir: Path
) -> None:
    v = view(client, variants_rel)
    assert (
        client.get(
            "/api/workspace/history/baseline", params={"path": variants_rel, "label": "approved"}
        ).json()["snapshot"]
        is None
    )
    seen = post(
        client, "/api/workspace/history/seen", {"path": variants_rel, "sha256": v["sha256"]}
    )
    assert seen.status_code == 200
    vid = v["variant_set"]["variants"][0]["id"]
    r = post(
        client,
        "/api/workspace/variants/reject",
        {"path": variants_rel, "expected_sha256": v["sha256"], "ids": [vid]},
    )
    new_sha = r.json()["sha256"]
    b = client.get(
        "/api/workspace/history/baseline", params={"path": variants_rel, "label": "approved"}
    ).json()
    assert (
        b["snapshot"]["sha256"] == new_sha
        and b["snapshot"]["by"] == ACTOR
        and b["snapshot"]["label"] == "approved"
    )
    s = client.get(
        "/api/workspace/history/baseline", params={"path": variants_rel, "label": "seen"}
    ).json()
    assert s["snapshot"]["sha256"] == v["sha256"] and "status: approved" in s["text"]
    assert (
        client.get(
            "/api/workspace/history/baseline", params={"path": variants_rel, "label": "x"}
        ).status_code
        == 422
    )
    stale = post(
        client, "/api/workspace/history/seen", {"path": variants_rel, "sha256": v["sha256"]}
    )
    assert stale.status_code == 409


def test_atomic_write_leaves_no_temp_files(
    client: TestClient, variants_rel: str, workspace_dir: Path
) -> None:
    v = view(client, variants_rel)
    post(
        client,
        "/api/workspace/variants/reject",
        {
            "path": variants_rel,
            "expected_sha256": v["sha256"],
            "ids": [v["variant_set"]["variants"][0]["id"]],
        },
    )
    assert not list(workspace_dir.rglob("*.tmp"))


def test_concurrent_writers_one_wins_one_409(client: TestClient, variants_rel: str) -> None:
    v = view(client, variants_rel)
    ids = [x["id"] for x in v["variant_set"]["variants"][:2]]
    out: list[int] = []

    def go(i: str) -> None:
        r = post(
            client,
            "/api/workspace/variants/reject",
            {"path": variants_rel, "expected_sha256": v["sha256"], "ids": [i]},
        )
        out.append(r.status_code)

    ts = [threading.Thread(target=go, args=(i,)) for i in ids]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(out) == [200, 409]
