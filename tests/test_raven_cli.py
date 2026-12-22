import json

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.kosmos_logs import CAPTURE_SCHEMA
from kestrel.trajectory import raven
from kestrel.trajectory.atif import ATIF_VERSION

runner = CliRunner()


def invoke(*args):
    output = runner.invoke(app, ["raven", *map(str, args), "--json"])
    assert output.stdout, output.exception
    return output, json.loads(output.stdout)


def write(path, contents):
    path.write_text(json.dumps(contents), encoding="utf-8")
    return path


@pytest.fixture
def kosmos_export(tmp_path):
    capture = tmp_path / "capture"
    capture.mkdir()
    write(
        capture / "manifest.json",
        {
            "capture_schema": CAPTURE_SCHEMA,
            "session_id": "parent-01",
            "linked_child_session_ids": ["child-01", "missing-02"],
        },
    )
    write(
        capture / "conversation.json",
        {
            "session_id": "parent-01",
            "messages": [
                {"role": "user", "content": "Compare field notes."},
                {
                    "role": "assistant",
                    "content": "Checking.",
                    "tool_calls": [
                        {
                            "id": "k1",
                            "name": "table",
                            "arguments": {"filters": [{"site": "📄 Delta"}]},
                        },
                    ],
                },
                {"role": "tool", "tool_call_id": "k1", "content": "Site count: 12"},
                {"role": "assistant", "content": "Excluded from selection."},
            ],
        },
    )
    child_dir = capture / "child_sessions"
    child_dir.mkdir()
    write(
        child_dir / "child-01.conversation.json",
        {
            "session_id": "child-01",
            "messages": [{"role": "assistant", "content": "Child text."}],
        },
    )
    artifact = tmp_path / "public.txt"
    artifact.write_text("✕Sample evidence✕", encoding="utf-8")
    selection = write(
        tmp_path / "selection.json",
        {
            "messages": [0, 1, 2],
            "excerpts": [{"file": artifact.name, "start": 1, "end": 16}],
        },
    )
    out = tmp_path / "export"
    response, doc = invoke("export", capture, selection, out, "--kosmos")
    assert response.exit_code == 0
    assert doc["omitted_child_session_ids"] == ["child-01", "missing-02"]
    return capture, artifact, out


@pytest.fixture
def plan(tmp_path, kosmos_export):
    _, _, export = kosmos_export
    questions = write(
        tmp_path / "questions.json",
        [
            {
                "id": "q",
                "instructions": "Was there direct source evidence?",
                "type": "noul",
                "version": 3,
            },
        ],
    )
    directory = tmp_path / "plan"
    response, status = invoke(
        "prepare",
        export / "atif.json",
        questions,
        directory,
        "--source-map",
        export / "source-map.json",
    )
    assert response.exit_code == 0
    response, preview = invoke("preview", directory)
    assert response.exit_code == 0
    assert preview["request_json"].encode() == (directory / "request.json").read_bytes()
    assert preview["request_sha256"] == status["request_sha256"]
    assert preview["scope_sha256"] == status["scope_sha256"]
    assert "parent-01" not in preview["request_json"]
    assert "public.txt" not in preview["request_json"]
    assert "Excluded" not in preview["request_json"]
    return directory, preview


def approve(directory, preview):
    return invoke(
        "approve",
        directory,
        "--request-sha256",
        preview["request_sha256"],
        "--scope-sha256",
        preview["scope_sha256"],
        "--consent-ref",
        "test-consent",
    )


def test_reviewed_kosmos_round_trip(plan, kosmos_export, monkeypatch):
    directory, preview = plan
    capture, artifact, _ = kosmos_export
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-process-key")
    submissions = []

    def provider(payload, key, timeout):
        assert key == "fake-process-key"
        submissions.append(payload)
        paths = [
            {"path": ["steps", 0, "message"]},
            {
                "path": ["steps", 1, "tool_calls", 0, "arguments", "filters", 0, "site"],
                "start": 2,
                "end": 7,
            },
            {"path": ["steps", 1, "observation", "results", 0, "content"]},
            {"path": ["steps", 2, "message"], "start": 7, "end": 15},
        ]
        return {
            "answers": {"q": {"type": "noul", "noul": 0.92, "evidence": [{"sources": paths}]}},
            "usage": {"input_tokens": 12, "output_tokens": 2, "cost": 0},
        }

    monkeypatch.setattr(raven, "_post", provider)
    assert invoke("run", directory)[1]["status"] == "approval_required"
    assert not submissions
    assert approve(directory, preview)[0].exit_code == 0
    response, doc = invoke("run", directory)
    assert response.exit_code == 0
    assert doc["status"] == "evaluated"
    assert doc["evaluation"]["judgments"][0]["question"]["version"] == 3
    assert doc["evaluation"]["cost"]["amount"] == 0
    assert submissions == [preview["request_json"].encode()]
    assert invoke("run", directory)[1]["status"] == "attempt_exists"

    response, doc = invoke("inspect", directory)
    assert response.exit_code == 0
    assert [item["value"] for item in doc["evidence"]] == [
        "Compare field notes.",
        "Delta",
        "Site count: 12",
        "evidence",
    ]
    assert all(item["status"] == "resolved" for item in doc["evidence"])
    artifact.unlink()
    (capture / "conversation.json").write_text("{}")
    response, doc = invoke("inspect", directory)
    assert response.exit_code == 1
    assert doc["status"] == "unavailable_evidence"
    assert all(item["status"] == "unavailable" for item in doc["evidence"])


@pytest.mark.parametrize("change", ["scope", "trajectory", "question"])
def test_edits_invalidate_approval(plan, monkeypatch, change):
    directory, preview = plan
    assert approve(directory, preview)[0].exit_code == 0
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake")
    monkeypatch.setattr(raven, "_post", lambda *_: pytest.fail("unapproved request"))
    request_path = directory / "request.json"
    if change == "scope":
        scope_path = directory / "scope.json"
        doc = json.loads(scope_path.read_bytes())
        doc["scope"]["selection"]["messages"] = [0]
        write(scope_path, doc)
    else:
        doc = json.loads(request_path.read_bytes())
        if change == "trajectory":
            doc["state"]["steps"][0]["message"] = "Changed"
        else:
            doc["questions"]["q"]["instructions"] = "Changed"
        request_path.write_text(
            json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        )
    assert invoke("run", directory)[1]["status"] == "stale_approval"
    assert not (directory / "attempt.json").exists()


@pytest.mark.parametrize(
    "case", ["refusal", "failure", "bad_citation", "no_citation", "bad_answer"]
)
def test_provider_outcomes_and_dotenv_recovery(plan, tmp_path, monkeypatch, case):
    directory, preview = plan
    assert approve(directory, preview)[0].exit_code == 0
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    scientist = tmp_path / "scientist"
    scientist.mkdir()
    monkeypatch.chdir(scientist)
    monkeypatch.setenv("KESTREL_SKIP_DOTENV", "1")
    assert invoke("run", directory)[1]["status"] == "missing_credentials"
    assert not (directory / "attempt.json").exists()

    monkeypatch.delenv("KESTREL_SKIP_DOTENV")
    monkeypatch.setenv("KESTREL_DOTENV", str(tmp_path / ".env" if case == "failure" else ""))
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=mock-dotenv\n")
    (scientist / ".env").write_text("OPENROUTER_API_KEY=mock-scientist\n")
    if case == "refusal":
        monkeypatch.setenv("OPENROUTER_API_KEY", "mock-override")
    expected_key = {"failure": "mock-dotenv", "refusal": "mock-override"}
    calls = []

    def provider(body, key, timeout):
        calls.append(body)
        assert key == expected_key.get(case, "mock-scientist")
        if case == "failure":
            raise raven.RavenError("Raven HTTP 429")
        answer = {"type": "noul", "noul": 0.5}
        if case == "refusal":
            answer = {"type": "refusal"}
        elif case == "bad_citation":
            answer["evidence"] = [{"sources": [{"path": ["steps", 99, "message"]}]}]
        elif case == "bad_answer":
            answer["noul"] = 10
        return {"answers": {"q": answer}}

    monkeypatch.setattr(raven, "_post", provider)
    expected_status = {
        "refusal": "provider_refusal",
        "failure": "provider_failure",
        "bad_citation": "unresolved_citations",
        "no_citation": "no_citations",
        "bad_answer": "partial_response",
    }
    output, doc = invoke("run", directory)
    assert doc["status"] == expected_status[case]
    assert output.exit_code == (0 if case == "no_citation" else 1)
    assert len(calls) == 1
    if case == "failure":
        assert invoke("inspect", directory)[1]["status"] == "provider_failure"
    assert invoke("run", directory)[1]["status"] == "attempt_exists"
    assert len(calls) == 1
    monkeypatch.delenv("OPENROUTER_API_KEY")


def test_child_is_explicit_and_missing_child_surfaces(kosmos_export, tmp_path):
    capture, _, _ = kosmos_export
    out = tmp_path / "child"
    selection = write(tmp_path / "child.json", {"child_id": "missing-02", "messages": [0]})
    assert invoke("export", capture, selection, out, "--kosmos")[1]["status"] == "invalid_export"
    write(selection, {"child_id": "child-01", "messages": [0]})
    assert invoke("export", capture, selection, out, "--kosmos")[0].exit_code == 0
    scope = json.loads((out / "source-map.json").read_bytes())
    atif = json.loads((out / "atif.json").read_bytes())
    assert scope["session_id"] == "child-01"
    assert scope["parent_session_id"] == "parent-01"
    assert atif["schema_version"] == ATIF_VERSION
    assert [step["message"] for step in atif["steps"]] == ["Child text."]


def test_public_test_route_requires_its_own_approval(plan, tmp_path, monkeypatch):
    strict_dir, strict = plan
    assert approve(strict_dir, strict)[0].exit_code == 0
    public = tmp_path / "public-plan"
    report = tmp_path / "export"
    response, preview = invoke(
        "prepare",
        report / "atif.json",
        tmp_path / "questions.json",
        public,
        "--source-map",
        report / "source-map.json",
        "--public-test",
    )
    assert response.exit_code == 0 and preview["public_test"]
    body = json.loads((public / "request.json").read_bytes())
    assert body["model"] == raven.PUBLIC_TEST_MODEL
    assert body["provider"] == {"zdr": False, "allow_fallbacks": False}
    assert json.loads(strict["request_json"])["provider"]["zdr"] is True
    assert preview["request_sha256"] != strict["request_sha256"]

    monkeypatch.setenv("OPENROUTER_API_KEY", "fake")
    submissions = []

    def provider(payload, *_):
        submissions.append(json.loads(payload))
        return {"answers": {"q": {"type": "noul", "noul": 0.1}}}

    monkeypatch.setattr(raven, "_post", provider)
    assert approve(public, strict)[1]["status"] == "stale_approval"
    assert invoke("run", public)[1]["status"] == "approval_required"
    assert not submissions
    assert approve(public, preview)[0].exit_code == 0
    assert invoke("run", public)[1]["status"] == "no_citations"
    assert submissions == [body]
