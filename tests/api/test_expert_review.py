import json
import signal
import sys
from base64 import b64encode
from datetime import datetime
from io import BytesIO
from pathlib import Path
from shutil import copytree
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic import ValidationError
from typer.testing import CliRunner

from kestrel.api.app import Settings, create_app
from kestrel.api.store import RunStore
from kestrel.cli import app
from kestrel.integrations.kosmos_archive import new_run_dir, publish_run
from kestrel.models import AgentResponse
from kestrel.reviews.evidence import ReviewError
from kestrel.reviews.judge import judge
from kestrel.reviews.models import EvidenceSelection, Rubric
from kestrel.reviews.service import Reviews

from .conftest import make_agent_run, make_artifact, write_run

RUN = "run-a"
LONG_ANSWER = "=1+1\n" + "🧪" * 36_000 + "\nEND OF ANSWER"
RUBRIC = {
    "study_id": "study",
    "version": "v1",
    "status": "approved",
    "approved_by": "Scientist",
    "criteria": [
        {
            "id": "quality",
            "instructions": "=Judge the answer against the task.",
            "scale_type": "ordinal",
            "scale": {"0": "Unsupported", "1": "Supported"},
        },
        {
            "id": "clarity",
            "instructions": "Assess the output's clarity.",
            "scale_type": "nominal",
            "scale": {"clear": "Clear", "unclear": "Unclear"},
            "allow_not_applicable": False,
        },
    ],
}


@pytest.fixture
def evidence(runs_dir):
    root = runs_dir / RUN
    artifact = make_artifact()
    paths = ["input.json", "too-far.json", "hidden-dump.json"]
    artifact.tasks[0].context.update(
        {
            "units": "m",
            "attachments": [
                paths[0],
                paths[1],
                {"path": paths[2], "review_role": "handoff_context"},
                "frozen/legacy-handoff.json",
            ],
        }
    )
    (root / "artifacts/case-a/des-a.json").write_text(artifact.model_dump_json())
    result_path = root / "agent_runs/case-a/des-a/reference.json"
    result = make_agent_run("sensitive-agent-variant", 0.87)
    result.results[0].task_id = artifact.tasks[0].task_id
    result.results[0].detail = "hidden automated judge detail"
    result.results[0].response = AgentResponse(
        answer=LONG_ANSWER,
        metadata={"harness": "sensitive-harness", "model": "sensitive-model"},
        trace={"kind": "test_trace", "raw": "z" * 5000 + "TRACE END"},
    )
    result_path.write_text(result.model_dump_json())
    (runs_dir / paths[0]).write_bytes(b'{"x": 4}')
    (runs_dir / paths[1]).symlink_to(runs_dir.parent / "secret.json")
    (runs_dir / paths[2]).write_text("this context dump must stay out")
    frozen = runs_dir / "frozen"
    frozen.mkdir()
    (frozen / "handoff.json").write_text(
        json.dumps(
            {
                "producer": "fixture",
                "stage_id": "one",
                "run_id": RUN,
                "n_completed": 1,
                "n_pending": 0,
                "outputs": [{"name": "legacy-handoff.json"}],
            }
        )
    )
    (frozen / "legacy-handoff.json").write_text("legacy context dump")
    (runs_dir / "stage.json").write_bytes(b'{"finding": "STAGE END"}')
    return result_path, result


def _selection():
    return EvidenceSelection.model_validate(
        {
            "stage_outputs": [
                {
                    "path": "stage.json",
                    "label": "Stage report",
                    "context": "Stage question",
                    "inputs": [
                        {"path": "input.json", "label": "Source data"},
                        {"path": "no-file.json", "label": "Missing source"},
                    ],
                }
            ]
        }
    )


def _unpack(data):
    with ZipFile(BytesIO(data)) as z:
        return z.read("review.xlsx"), {n: z.read(n) for n in z.namelist() if n != "review.xlsx"}


def _complete(xlsx, reviewer, alias, score, *, edit=None):
    wb = load_workbook(BytesIO(xlsx))
    wb["Package"]["B10"] = reviewer
    wb["Package"]["B11"] = datetime(2026, 3, 1)
    for row in wb["Review"].iter_rows(min_row=2):
        if (row[0].value, row[1].value) == (alias, "quality"):
            row[2].value = score
            row[3].value = "Evidence comment"
    if edit:
        edit(wb)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def _alias(reviews, key):
    return next(
        a
        for a, item in reviews.manifest(key)["items"].items()
        if item["source"].endswith("reference.json#/results/0")
    )


def test_lite_fidelity_blinding_and_relative_artifacts(runs_dir, evidence):
    reviews = Reviews(RunStore(runs_dir))
    key, data = reviews.export(RUN, "lite", Rubric.model_validate(RUBRIC), _selection())
    xlsx, files = _unpack(data)
    alias = _alias(reviews, key)
    full = json.loads(files[f"evidence/{alias}.json"])
    assert full["output"]["answer"] == LONG_ANSWER
    assert full["context"]["prompt"] == "What is 2+2?"
    assert full["context"]["context"] == {"units": "m"}
    contents = b"\n".join(files.values())
    for value in (
        "context dump",
        "do-not-serve",
        "sensitive-model",
        "sensitive-agent-variant",
        "sensitive-harness",
        "hidden automated judge detail",
        "TRACE END",
        "0.87",
    ):
        assert value.encode() not in contents
    assert b'{"finding": "STAGE END"}' in files.values()
    assert b'{"x": 4}' in files.values()
    assert all(n.startswith("evidence/I") and ".." not in n for n in files)
    wb = load_workbook(BytesIO(xlsx))
    assert wb["Rubric"]["B2"].data_type == "s"  # Instructions beginning with '=' are literal.
    for row in wb["Evidence"].iter_rows(min_row=2):
        if row[2].hyperlink:
            assert row[2].hyperlink.target in files
    assert any(row[-1].value == "Unavailable" for row in wb["Evidence"].iter_rows(min_row=2))
    assert reviews.manifest(key)["schema_version"] == "kestrel.review_export/v1"
    assert reviews.manifest(key)["exported_at"].endswith("+00:00")


def test_preview_errors_revisions_and_agreement(runs_dir, evidence):
    reviews = Reviews(RunStore(runs_dir))
    rubric = Rubric.model_validate(RUBRIC)
    key, data = reviews.export(RUN, "lite", rubric, _selection())
    xlsx, _ = _unpack(data)
    alias = _alias(reviews, key)

    def partial(wb):
        wb["Review"].delete_rows(wb["Review"].max_row)
        target = next(
            r
            for r in wb["Review"].iter_rows(min_row=2)
            if r[0].value == alias and r[1].value == "quality"
        )
        target[3].value = '=HYPERLINK("bad")'

    def submit(xlsx):
        preview = reviews.preview(xlsx)
        assert not preview["errors"]
        return reviews.confirm(xlsx, preview["confirmation"])

    one = _complete(xlsx, "Dr. One", alias, 1, edit=partial)
    preview = reviews.preview(one)
    assert preview["counts"]["error"] == 1
    assert preview["counts"]["row_missing"] == 1
    assert preview["counts"]["unanswered"] > 0
    assert reviews.summary("study", "v1")["history"] == []
    record = submit(one)
    assert record["kind"] == "human" and record["imported_at"].endswith("+00:00")
    assert reviews.preview(one)["errors"] == ["This reviewer submission is already stored."]
    with pytest.raises(ReviewError, match="already stored"):
        reviews.confirm(one, preview["confirmation"])

    # Match by stable item ID across separate blinded exports, not by workbook alias.
    other_key, other_data = reviews.export(RUN, "lite", rubric, _selection())
    other_xlsx, _ = _unpack(other_data)
    second_alias = _alias(reviews, other_key)
    submit(_complete(other_xlsx, "dr. one", second_alias, 0))
    submit(_complete(xlsx, "Dr. Two", alias, "0"))
    summary = reviews.summary("study", "v1")
    assert len(summary["history"]) == 3
    group = next(
        g
        for g in summary["groups"]
        if g["criterion"] == "quality" and g["item"]["source"].endswith("reference.json#/results/0")
    )
    assert group["human"]["score_distribution"] == {"0": 2, "1": 0}
    assert group["human"]["responses"] == 2
    assert group["human"]["agreement"] == {"exact_pairs": 1, "scored_pairs": 1, "fraction": 1}
    assert group["llm"]["responses"] == 0
    assert reviews.submission(record["submission_id"])["counts"]["error"] == 1


def test_import_rejects_tampering_and_rechecks_source(runs_dir, evidence):
    reviews = Reviews(RunStore(runs_dir))
    rubric = Rubric.model_validate(RUBRIC)
    key, data = reviews.export(RUN, "lite", rubric, _selection())
    xlsx, _ = _unpack(data)
    alias = _alias(reviews, key)

    def replace(sheet, cell, value):
        def edit(wb):
            wb[sheet][cell] = value

        return edit

    for sheet, cell, value, error in [
        ("Package", "B4", "v20", "identifiers"),
        ("Rubric", "E2", "different meaning", "rubric sheet"),
        ("Evidence", "D2", "edited evidence", "evidence sheet"),
        ("Review", "A2", "unmatched", "unknown item"),
    ]:
        bad = _complete(xlsx, "Dr. One", alias, "1", edit=replace(sheet, cell, value))
        with pytest.raises(ReviewError, match=error):
            reviews.preview(bad)

    def duplicate(wb):
        sheet = wb["Review"]
        sheet.append([sheet["A2"].value, sheet["B2"].value, "1", None])

    with pytest.raises(ReviewError, match="duplicate item"):
        reviews.preview(_complete(xlsx, "Dr. One", alias, "1", edit=duplicate))
    with pytest.raises(ReviewError, match="version already exists"):
        reviews.export(
            RUN, "lite", rubric.model_copy(update={"approved_by": "Different"}), _selection()
        )
    malformed = BytesIO()
    with ZipFile(malformed, "w") as z:
        z.writestr("../outside", b"escape")
    with pytest.raises(ReviewError, match="unsafe"):
        reviews.preview(malformed.getvalue())
    with pytest.raises(ReviewError, match="enclosing ZIP"):
        reviews.preview(data)

    filled = _complete(xlsx, "Dr. One", alias, "1")
    preview = reviews.preview(filled)
    altered = _complete(xlsx, "Dr. One", alias, "0")
    with pytest.raises(ReviewError, match="does not match"):
        reviews.confirm(altered, preview["confirmation"])
    # Automated score changes are outside the exported evidence.
    path, result = evidence
    result.results[0].score = 0.1
    path.write_text(result.model_dump_json())
    assert reviews.preview(filled)["confirmation"] == preview["confirmation"]
    (runs_dir / "stage.json").write_text("CHANGED")
    assert reviews.preview(filled)["changed_items"]
    with pytest.raises(ReviewError, match="Source evidence changed"):
        reviews.confirm(filled, preview["confirmation"])
    assert reviews.summary("study", "v1")["history"] == []
    with pytest.raises(ValidationError, match="relative evidence path segment"):
        EvidenceSelection.model_validate({"task_artifact": "../secret.json"})


def test_provider_verbose_keeps_full_history_and_explicit_unavailable_output(runs_dir):
    provider = new_run_dir(runs_dir, session_id="session", project_id="p", persona_id=None)
    capture = provider / "provider"
    trajectory = capture / "trajectories"
    trajectory.mkdir(parents=True)
    (capture / "manifest.json").write_text(
        json.dumps(
            {
                "session_id": "session",
                "project_id": "p",
                "foreign_execution_ids": ["foreign"],
                "status_codes": {"trajectories": {"missing": 404}},
                "history_sample_ids": ["child", "missing", "foreign"],
            }
        )
    )
    (capture / "conversation.json").write_text(
        json.dumps(
            {
                "messages": [{"role": "assistant", "content": LONG_ANSWER}],
                "has_more": True,
            }
        )
    )
    history = json.dumps({"agent_state": ["full history " + "x" * 50_000]}).encode()
    (trajectory / "child.history.json").write_bytes(history)
    (trajectory / "foreign.history.json").write_bytes(b'"foreign evidence"')
    publish_run(runs_dir, capture, mode="posthoc")
    run_id = f"kosmos:{provider.name}"
    reviews = Reviews(RunStore(runs_dir))
    rubric = Rubric.model_validate(RUBRIC)
    key, data = reviews.export(run_id, "verbose", rubric, EvidenceSelection())
    xlsx, files = _unpack(data)
    assert history in files.values()
    assert any(b"END OF ANSWER" in file for file in files.values())
    assert all(b"foreign evidence" not in f for f in files.values())
    assert any(b"more messages are available" in f for f in files.values())
    items = reviews.manifest(key)["items"]
    missing = [
        i for i in items.values() if i["source"].endswith(("missing.json", "missing.history.json"))
    ]
    assert len(missing) == 2 and all(i["files"][0]["sha256"] is None for i in missing)
    alias = next(a for a, i in items.items() if i["source"].endswith("child.history.json"))
    filled = _complete(xlsx, "Engineer", alias, "0")
    p = reviews.preview(filled)
    assert reviews.confirm(filled, p["confirmation"])["kind"] == "human"
    _, lite = reviews.export(run_id, "lite", rubric, EvidenceSelection())
    _, files = _unpack(lite)
    assert any(b"not a verified final output" in f for f in files.values())
    assert all(b"END OF ANSWER" not in f and f != history for f in files.values())

    opened = reviews.open_review(run_id, "verbose", EvidenceSelection(), None)
    recorded = next(
        i for i in opened["items"]
        if i["kind"] == "Trajectory history" and i["artifacts"][0]["available"]
    )
    artifact_id = recorded["artifacts"][0]["id"]
    assert reviews.evidence(run_id, opened["review_id"], recorded["id"], artifact_id)[0] == history
    assert any(
        i["kind"] == "Trajectory history" and not i["artifacts"][0]["available"]
        for i in opened["items"]
    )


def test_model_results_use_same_rubric_and_keep_failures_separate(runs_dir, evidence):
    reviews = Reviews(RunStore(runs_dir))
    rubric = Rubric.model_validate(RUBRIC)
    path, result = evidence
    result.results[0].response.answer = "END OF ANSWER"
    path.write_text(result.model_dump_json())
    key, _ = reviews.export(RUN, "lite", rubric, _selection())

    class MockClient:
        model = "fixture-model"
        sampling = {"temperature": 0}

        def complete(self, prompt):
            assert '"study_id": "study"' in prompt
            if "END OF ANSWER" in prompt:
                return json.dumps(
                    [
                        {
                            "criterion": "quality",
                            "score": "1",
                            "comment": "Matched",
                            "evidence": ["END OF ANSWER"],
                        },
                        {
                            "criterion": "clarity",
                            "score": "clear",
                            "comment": "No source",
                            "evidence": ["made up"],
                        },
                    ]
                )
            raise RuntimeError("do not store provider exception body")

    record = judge(reviews, key, MockClient())
    assert record["judge"] == {
        "model": "fixture-model",
        "sampling": {"temperature": 0},
        "prompt_id": "kestrel.rubric_judge/v1",
    }
    assert record["counts"]["scored"] == 1
    assert record["counts"]["error"] > 0
    assert "do not store" not in json.dumps(record)
    assert all(a["prompt_sha256"] and a["input"]["evidence_sha256"] for a in record["attempts"])
    summary = reviews.summary("study", "v1")
    assert all(g["human"]["responses"] == 0 for g in summary["groups"])
    assert any(g["llm"]["score_distribution"].get("1") == 1 for g in summary["groups"])
    draft = rubric.model_copy(update={"version": "draft", "status": "draft", "approved_by": None})
    with pytest.raises(ReviewError, match="testing opt-in"):
        reviews.export(RUN, "lite", draft, _selection())
    draft_key, _ = reviews.export(RUN, "lite", draft, _selection(), allow_draft=True)
    with pytest.raises(ReviewError, match="requires an approved rubric"):
        judge(reviews, draft_key, MockClient())


@pytest.mark.parametrize(
    ("provider", "model", "api_base"),
    [
        ("openai", "gpt-4.1-mini-2025-04-14", "https://api.openai.com/v1"),
        ("anthropic", "claude-haiku-4-5-20251001", "https://api.anthropic.com/v1/messages"),
    ],
)
def test_live_judge_cli_requires_caps_and_retains_pending_rows(
    runs_dir, evidence, monkeypatch, provider, model, api_base
):
    path, run = evidence
    run.results[0].response.answer = "END OF ANSWER"
    path.write_text(run.model_dump_json())
    reviews = Reviews(RunStore(runs_dir))
    rubric = Rubric.model_validate(RUBRIC)
    rubric.criteria[0].require_comment = True
    export_id, data = reviews.export(RUN, "lite", rubric, _selection())

    # A blank rationale is invalid for an otherwise scored human response.
    xlsx, _ = _unpack(data)
    completed = _complete(
        xlsx,
        "Fixture reviewer",
        _alias(reviews, export_id),
        "1",
        edit=lambda wb: [setattr(cell, "value", None) for cell in wb["Review"]["D"][1:]],
    )
    assert reviews.preview(completed)["counts"]["error"] == 1

    runner = CliRunner()
    args = [export_id, "--runs-dir", str(runs_dir)]
    prompts = json.loads(runner.invoke(app, ["review", "judge-prompts", *args]).stdout)
    assert len(prompts) > 1
    calls = []

    def complete(**kwargs):
        calls.append(kwargs)
        response = json.dumps(
            [
                {"criterion": "quality", "score": "1", "comment": " ", "evidence": ["fixture"]},
                {"criterion": "clarity", "score": "missing", "comment": "", "evidence": []},
            ]
        )
        if provider == "anthropic":
            response = f"```json\n{response}\n```"
        return SimpleNamespace(
            model=model,
            usage=None,
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=response)),
            ],
        )

    monkeypatch.setitem(
        sys.modules,
        "litellm",
        SimpleNamespace(
            completion=complete,
            get_model_info=lambda _: {"input_cost_per_token": 1e-6, "output_cost_per_token": 1e-6},
        ),
    )
    live = ["review", "judge", *args, "--model", model, "--allow-paid-api", "--max-wall-s", "5"]
    assert runner.invoke(app, live).exit_code == 1
    assert runner.invoke(app, [*live, "--max-usd", "nan"]).exit_code == 1
    assert calls == []
    # Reserve enough for either first prompt, but not for both when usage is unavailable.
    cap = (max(len(p["prompt"].encode()) for p in prompts) + 256 + 768 + 1) * 1e-6
    result = runner.invoke(app, [*live, "--max-usd", str(cap)])
    assert result.exit_code == 0, result.output
    saved = json.loads(result.stdout)
    assert saved == reviews.submission(saved["submission_id"])
    assert saved["judge"]["mode"] == "live"
    assert saved["judge"]["provider"] == provider
    assert len(calls) == saved["usage"]["calls_without_usage"] == 1
    assert calls[0]["model"] == f"{provider}/{model}"
    assert calls[0]["api_base"] == api_base
    assert calls[0]["num_retries"] == calls[0]["max_retries"] == 0
    assert "response_format" not in calls[0]
    assert saved["usage"]["calls"][0]["returned_model"] == model
    assert saved["counts"] == {"error": 1, "missing": 1, "pending": 2 * (len(prompts) - 1)}
    assert saved["rows"][0]["errors"] == ["scored result needs a rationale"]
    assert saved["attempts"][0]["response"]
    assert all("pending_reason" in attempt for attempt in saved["attempts"][1:])

    def interrupted(**kwargs):
        calls.append(kwargs)
        signal.raise_signal(signal.SIGALRM)

    monkeypatch.setattr(sys.modules["litellm"], "completion", interrupted)
    result = runner.invoke(app, [*live, "--max-usd", "1"])
    assert result.exit_code == 0, result.output
    timed_out = json.loads(result.stdout)
    assert len(calls) == 2  # A single dispatch from each invocation.
    assert "timed out" in timed_out["attempts"][0]["errors"][0]
    assert timed_out["counts"] == {"error": 2, "pending": 2 * (len(prompts) - 1)}


def test_api_and_cli_share_workbook_confirmation(runs_dir, workspace_dir, tmp_path):
    write_run(workspace_dir / "results", RUN)
    review_path = f"/api/runs/{RUN}/expert-review"
    with TestClient(create_app(Settings(runs_dir=runs_dir)), base_url="http://localhost") as client:
        assert client.post(f"{review_path}/export", json={"rubric": RUBRIC}).status_code == 405
    settings = Settings(workspace=workspace_dir, allow_writes=True, csrf_token="test-token")
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        assert client.post(f"{review_path}/export", json={"rubric": RUBRIC}).status_code == 403
        headers = {"X-Kestrel-Token": "test-token"}
        for options, expected in (
            ({"mode": "lite"}, {"": "lite"}),
            ({"mode": "verbose"}, {"": "verbose"}),
            ({"include_verbose": True}, {"": "lite", "verbose/": "verbose"}),
        ):
            response = client.post(f"{review_path}/export", json=options, headers=headers)
            assert response.status_code == 200
            with ZipFile(BytesIO(response.content)) as bundle:
                assert {n for n in bundle.namelist() if n.endswith(".xlsx")} == {
                    f"{prefix}review.xlsx" for prefix in expected
                }
                for prefix, mode in expected.items():
                    xlsx = bundle.read(f"{prefix}review.xlsx")
                    with BytesIO(xlsx) as stream:
                        wb = load_workbook(stream)
                        assert wb["Package"]["B6"].value == "draft"
                        assert wb["Package"]["B8"].value == mode
                        alias = wb["Review"]["A2"].value
                        links = [
                            r[2].hyperlink.target
                            for r in wb["Evidence"].iter_rows(min_row=2)
                            if r[2].hyperlink
                        ]
                        assert all(f"{prefix}{link}" in bundle.namelist() for link in links)
                    finished = _complete(xlsx, "Draft reviewer", alias, "1")
                    checked = client.post(
                        f"{review_path}/preview",
                        headers=headers,
                        json={"workbook": b64encode(finished).decode()},
                    )
                    assert checked.status_code == 200 and checked.json()["confirmation"]
        response = client.post(f"{review_path}/export", json={"rubric": RUBRIC}, headers=headers)
        assert response.status_code == 200, response.text if response.status_code != 200 else ""
        xlsx, _ = _unpack(response.content)
        wb = load_workbook(BytesIO(xlsx), read_only=True)
        alias = wb["Review"]["A2"].value
        wb.close()
        file = tmp_path / "review.xlsx"
        file.write_bytes(_complete(xlsx, "Shared reviewer", alias, "1"))
        payload = {"workbook": b64encode(file.read_bytes()).decode()}
        assert (
            client.post(
                "/api/runs/other/expert-review/preview", json=payload, headers=headers
            ).status_code
            == 400
        )
        response = client.post(f"{review_path}/preview", json=payload, headers=headers)
        assert response.status_code == 200, response.text
        preview = response.json()
        runner = CliRunner()
        saved = runner.invoke(
            app,
            [
                "review",
                "import",
                str(file),
                "--runs-dir",
                str(workspace_dir / "results"),
                "--confirm",
                preview["confirmation"],
            ],
        )
        assert saved.exit_code == 0, saved.output
        response = client.get(f"{review_path}/summary?study=study&version=v1")
        assert len(response.json()["history"]) == 1
        duplicate = client.post(
            f"{review_path}/confirm",
            headers=headers,
            json={**payload, "confirmation": preview["confirmation"]},
        )
        assert duplicate.status_code == 400
        payload = {"workbook": b64encode(_complete(xlsx, "Second reviewer", alias, "0")).decode()}
        token = client.post(f"{review_path}/preview", json=payload, headers=headers).json()
        saved = client.post(
            f"{review_path}/confirm",
            headers=headers,
            json={**payload, "confirmation": token["confirmation"]},
        )
        assert saved.status_code == 200
        assert saved.json()["imported_at"].endswith("+00:00")


@pytest.fixture
def browser_client(workspace_dir, runs_dir, evidence, monkeypatch, request):
    monkeypatch.setattr("kestrel.api.routes_reviews.getuser", lambda: "machine-reviewer")
    root = workspace_dir / "results"
    copytree(runs_dir, root, dirs_exist_ok=True, symlinks=True)
    settings = Settings(
        workspace=workspace_dir, allow_writes=True, csrf_token="test-token",
        actor=getattr(request, "param", None),
    )
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        yield client, root


EXPERT = f"/api/runs/{RUN}/expert-review"
WRITE = {"X-Kestrel-Token": "test-token"}


def test_browser_evidence_matches_workbook_and_blinds_lite(browser_client):
    client, root = browser_client
    selection = _selection().model_dump(mode="json")
    (root / "active.html").write_text("<script>unsafe()</script>")
    selection["final_outputs"] = [
        {"path": "active.html", "label": "HTML report", "context": "Report"},
    ]
    denied = client.post(f"{EXPERT}/native/open", json={"selection": selection})
    assert denied.status_code == 403
    opened = client.post(f"{EXPERT}/native/open", headers=WRITE, json={"selection": selection})
    assert opened.status_code == 200, opened.text[:200]
    data = opened.json()
    assert data["rubric"]["status"] == "draft"
    assert "default_reviewer" not in data
    base = f"{EXPERT}/native/{data['review_id']}/evidence"
    files = []
    for item in data["items"]:
        url = f"{base}/{item['id']}"
        body = client.get(url)
        assert body.status_code == 200
        files.append(body.content)
        for artifact in item["artifacts"]:
            response = client.get(url, params={"artifact": artifact["id"]})
            if artifact["available"]:
                assert response.status_code == 200
                assert response.headers["content-type"] == "application/octet-stream"
                assert response.headers["content-disposition"].startswith("attachment;")
                if artifact["label"] == "HTML report":
                    assert response.headers["content-disposition"].endswith('.bin"')
                files.append(response.content)
            else:
                assert response.status_code == 404
    assert any(i["truncated"] for i in data["items"])
    assert all("source" not in i for i in data["items"])
    assert {i["kind"] for i in data["items"]} == {
        "Final output", "Stage-final output", "Final output artifact",
    }
    export = client.post(f"{EXPERT}/export", headers=WRITE, json={"selection": selection})
    assert export.status_code == 200
    _, workbook_files = _unpack(export.content)
    assert sorted(files) == sorted(workbook_files.values())
    assert any(json.loads(f).get("output", {}).get("answer") == LONG_ANSWER for f in files
               if f.startswith(b'{"context":') and b'"answer"' in f)
    payload = opened.content + b"\n".join(files)
    for marker in (
        b"sensitive-agent-variant", b"sensitive-harness", b"sensitive-model", b"TRACE END",
        b"hidden automated judge detail", b"0.87", b"context dump", b"reference.json",
        b"input.json",
    ):
        assert marker not in payload
    assert client.get(f"{base}/I0000").status_code == 404
    assert client.get(f"{base}/I0001?artifact=0").status_code == 404
    assert client.get(f"{base}/I0001?artifact=stage.json").status_code == 422
    assert client.get(f"{base.replace('/run-a/', '/other/')}/I0001").status_code == 400

    verbose = client.post(f"{EXPERT}/native/open", headers=WRITE, json={"mode": "verbose"}).json()
    base = f"{EXPERT}/native/{verbose['review_id']}/evidence"
    assert any(
        i["source"] == f"{RUN}/agent_runs/case-a/des-a/reference.json#/results/0/response"
        and b"TRACE END" in client.get(f"{base}/{i['id']}").content
        for i in verbose["items"] if i["kind"] == "Task trace"
    )


def test_browser_submissions_share_validation_and_workbook_revisions(browser_client):
    client, root = browser_client
    reviews = Reviews(RunStore(root))
    key, bundle = reviews.export(RUN, "lite", Rubric.model_validate(RUBRIC), _selection())
    xlsx, _ = _unpack(bundle)
    reviewer = "Local scientist"
    workbook = _complete(xlsx, reviewer, _alias(reviews, key), "0")
    upload = {"workbook": b64encode(workbook).decode()}
    imported = client.post(f"{EXPERT}/preview", headers=WRITE, json=upload).json()
    first = client.post(f"{EXPERT}/confirm", headers=WRITE, json={
        **upload, "confirmation": imported["confirmation"],
    }).json()
    assert client.get(f"{EXPERT}/native/rubrics").json() == [{"study_id": "study", "version": "v1"}]
    opened = client.post(f"{EXPERT}/native/open", headers=WRITE, json={
        "rubric": ["study", "v1"], "selection": _selection().model_dump(mode="json"),
    }).json()
    assert opened["rubric"]["status"] == "approved"
    reference = _alias(reviews, opened["review_id"])
    stage = next(i["id"] for i in opened["items"] if i["kind"] == "Stage-final output")
    others = [stage, *(i["id"] for i in opened["items"] if i["id"] not in {stage, reference})]
    submission = {
        "review_id": opened["review_id"], "review_date": "2026-03-02",
        "item_comments": {reference: "Overall evidence comment", stage: "Stage evidence comment"},
        "rows": [
            {"item": reference, "criterion": "quality", "score": "1", "comment": "New score"},
            {"item": reference, "criterion": "clarity", "score": "invalid"},
            {"item": others[0], "criterion": "quality", "score": "not_applicable"},
            {"item": others[0], "criterion": "clarity", "score": "missing"},
            {"item": others[1], "criterion": "quality", "score": None},
        ],
    }
    preview = client.post(f"{EXPERT}/native/preview", headers=WRITE, json=submission).json()
    assert preview["item_comments"] == submission["item_comments"]
    single_card = client.post(f"{EXPERT}/native/preview", headers=WRITE, json={
        **submission, "item_comments": {reference: "Comment"}, "rows": submission["rows"][:1],
    }).json()
    assert {row["item"] for row in single_card["rows"]} == {reference}
    assert single_card["counts"] == {"scored": 1, "row_missing": 1}
    unknown_comment = client.post(f"{EXPERT}/native/preview", headers=WRITE, json={
        **submission, "item_comments": {"I0000": "Unknown evidence"},
    })
    assert unknown_comment.status_code == 400
    assert preview["counts"] == dict(
        scored=1, error=1, not_applicable=1, missing=1, unanswered=1,
        row_missing=1,
    )
    workbook_row = next(r for r in imported["rows"] if r["status"] == "scored")
    native_row = next(r for r in preview["rows"] if r["status"] == "scored")
    for field in ("item_id", "evidence_sha256", "criterion"):
        assert workbook_row[field] == native_row[field]
    assert len(client.get(f"{EXPERT}/native/history").json()) == 1
    confirm = {**submission, "confirmation": preview["confirmation"]}
    stale = client.post(f"{EXPERT}/native/confirm", headers=WRITE, json={
        **confirm, "item_comments": {reference: "Unpreviewed edit"},
    })
    assert stale.status_code == 400 and "preview is stale" in stale.text
    saved = client.post(f"{EXPERT}/native/confirm", headers=WRITE, json=confirm)
    assert saved.status_code == 200, saved.text
    second = saved.json()
    summary = client.get(f"{EXPERT}/summary?study=study&version=v1").json()
    group = next(g for g in summary["groups"] if (
        g["item"]["item_id"], g["item"]["evidence_sha256"], g["criterion"],
    ) == (native_row["item_id"], native_row["evidence_sha256"], native_row["criterion"]))
    assert group["human"]["score_distribution"] == {"0": 1, "1": 1}
    llm = reviews.record("llm", "fixture", {
        "export_id": opened["review_id"], "rows": [native_row],
    }, "fixture-fingerprint")
    assert client.get(f"{EXPERT}/native/history/{llm['submission_id']}").status_code == 400
    history = client.get(f"{EXPERT}/native/history").json()
    assert [r["surface"] for r in history] == ["browser", "workbook"]
    assert [r["submission_id"] for r in history] == [
        second["submission_id"], first["submission_id"],
    ]
    assert client.get(f"{EXPERT}/native/history?mode=verbose").json() == []
    revision = client.get(f"{EXPERT}/native/history/{second['submission_id']}").json()
    assert "reviewer" not in preview and "review_date" not in preview
    assert revision["reviewer"] == "machine-reviewer"
    assert revision["review_date"] == "2026-03-02"
    assert revision["rows"] == preview["rows"]
    assert revision["item_comments"] == submission["item_comments"]
    original = client.get(f"{EXPERT}/native/history/{first['submission_id']}").json()
    assert original["rows"] == imported["rows"]

    def entries(review, item):
        response = client.get(f"{EXPERT}/native/{review['review_id']}/entries/{item}")
        assert response.status_code == 200, response.text
        return response.json()

    reference_entries = entries(opened, reference)
    assert [entry["submission_id"] for entry in reference_entries] == [
        second["submission_id"], first["submission_id"],
    ]
    assert reference_entries[0]["comment"] == "Overall evidence comment"
    assert any(row["raw_score"] == "1" for row in reference_entries[0]["rows"])
    assert all(not {"reviewer", "review_date"}.intersection(entry) for entry in reference_entries)
    stage_entries = entries(opened, stage)
    assert len(stage_entries) == 1 and stage_entries[0]["comment"] == "Stage evidence comment"
    assert {row["status"] for row in stage_entries[0]["rows"]} == {"missing", "not_applicable"}
    assert entries(opened, others[1]) == []  # Blank workbook and browser rows are not entries.

    submission["review_date"] = "2026-03-03"
    preview = client.post(f"{EXPERT}/native/preview", headers=WRITE, json=submission).json()
    (root / "stage.json").write_text("changed evidence")
    stale = client.post(f"{EXPERT}/native/confirm", headers=WRITE, json={
        **submission, "confirmation": preview["confirmation"],
    })
    assert stale.status_code == 400 and "Source evidence changed" in stale.text
    changed = client.post(f"{EXPERT}/native/preview", headers=WRITE, json=submission).json()
    assert changed["changed_items"] and "confirmation" not in changed
    alias = changed["changed_items"][0]
    assert client.get(f"{EXPERT}/native/{opened['review_id']}/evidence/{alias}").status_code == 400
    assert client.get(f"{EXPERT}/native/history").json() == history
    reopened = client.post(f"{EXPERT}/native/open", headers=WRITE, json={
        "rubric": ["study", "v1"], "selection": _selection().model_dump(mode="json"),
    }).json()
    changed_stage = next(i["id"] for i in reopened["items"] if i["kind"] == "Stage-final output")
    assert entries(reopened, changed_stage) == []
    assert entries(opened, stage) == stage_entries
    assert entries(reopened, _alias(reviews, reopened["review_id"])) == reference_entries


@pytest.mark.parametrize(
    ("browser_client", "actor"),
    [(None, "machine-reviewer"), ("Configured actor", "Configured actor")],
    indirect=["browser_client"],
)
def test_verbose_browser_comments_are_unscored_and_capture_metadata(browser_client, actor):
    client, root = browser_client
    reviews = Reviews(RunStore(root))
    opened = client.post(f"{EXPERT}/native/open", headers=WRITE, json={"mode": "verbose"}).json()
    item = next(i["id"] for i in opened["items"] if i["kind"] == "Task trace")
    payload = {"review_id": opened["review_id"], "review_date": "2026-03-02"}
    url = f"{EXPERT}/native/preview"
    assert client.post(url, headers=WRITE, json=payload).status_code == 400
    payload["item_comments"] = {item: "The trace has a missing step."}
    override = client.post(url, headers=WRITE, json={**payload, "reviewer": "Override"})
    assert override.status_code == 400
    rejected = client.post(url, headers=WRITE, json={
        **payload, "rows": [{"item": item, "criterion": "trace", "score": "issue"}],
    })
    assert rejected.status_code == 400 and "comments only" in rejected.text
    preview = client.post(url, headers=WRITE, json=payload).json()
    assert preview["rows"] == [] and preview["counts"] == {}
    assert preview["item_comments"] == payload["item_comments"]
    confirmation = {**payload, "confirmation": preview["confirmation"]}
    assert client.post(f"{EXPERT}/native/confirm", json=confirmation).status_code == 403
    saved = client.post(f"{EXPERT}/native/confirm", headers=WRITE, json=confirmation).json()
    record = reviews.submission(saved["submission_id"])
    assert record["reviewer"] == actor
    assert record["review_date"] == "2026-03-02"
    assert record["rows"] == [] and record["counts"] == {}
    assert client.get(f"{EXPERT}/native/{opened['review_id']}/entries/{item}").json() == [{
        "submission_id": saved["submission_id"],
        "comment": payload["item_comments"][item],
        "rows": [],
    }]
    summary = reviews.summary("kestrel-default-review", "verbose-draft-v1")
    assert all(group["human"]["responses"] == 0 for group in summary["groups"])


def test_cli_exports_and_previews_with_no_api(tmp_path: Path, runs_dir):
    rubric = tmp_path / "rubric.json"
    rubric.write_text(json.dumps(RUBRIC))
    dest = tmp_path / "package.zip"
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "review",
            "export",
            RUN,
            "--rubric",
            str(rubric),
            "--out",
            str(dest),
            "--runs-dir",
            str(runs_dir),
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["path"] == str(dest)
    xlsx, _ = _unpack(dest.read_bytes())
    wb = load_workbook(BytesIO(xlsx), read_only=True)
    alias = wb["Review"]["A2"].value
    wb.close()
    completed = tmp_path / "review.xlsx"
    completed.write_bytes(_complete(xlsx, "Person", alias, "99"))
    result = runner.invoke(app, ["review", "import", str(completed), "--runs-dir", str(runs_dir)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["counts"]["error"] == 1


def test_yaml_preserved_by_default_and_html_requires_opt_in(browser_client, tmp_path: Path):
    client, root = browser_client
    (root / "report.html").write_text("<html><body><h1>Study report</h1></body></html>")
    (root / "summary.htm").write_text("<html><body>Short report</body></html>")
    (root / "bounds.yaml").write_text("study: S1\nseries: [GSE1]\n")
    (root / "reading.yml").write_text("study: S1\nsamples: {}\n")
    selection = {
        "stage_outputs": [
            {
                "path": "report.html",
                "label": "HTML report",
                "context": "Inspect the rendered report and YAML files.",
                "inputs": [
                    {"path": "bounds.yaml", "label": "Bounds YAML"},
                    {"path": "reading.yml", "label": "Reading YML"},
                    {"path": "summary.htm", "label": "Short HTML"},
                ],
            }
        ],
    }

    # Default export preserves .yaml/.yml but keeps .html/.htm as .bin.
    default_export = client.post(f"{EXPERT}/export", headers=WRITE, json={"selection": selection})
    assert default_export.status_code == 200
    _, files_default = _unpack(default_export.content)
    default_names = set(files_default)
    assert any(n.endswith(".yaml") for n in default_names)
    assert any(n.endswith(".yml") for n in default_names)
    assert not any(n.endswith((".html", ".htm")) for n in default_names)
    assert sum(1 for n in default_names if n.endswith(".bin")) == 2

    # API opt-in preserves .html/.htm in both native downloads and workbook exports with links.
    opened = client.post(
        f"{EXPERT}/native/open",
        headers=WRITE,
        json={"selection": selection, "allow_html": True},
    )
    assert opened.status_code == 200, opened.text[:200]
    opened_data = opened.json()
    stage_item = next(i for i in opened_data["items"] if i["kind"] == "Stage-final output")
    base = f"{EXPERT}/native/{opened_data['review_id']}/evidence/{stage_item['id']}"
    dispositions = {}
    for artifact in stage_item["artifacts"]:
        resp = client.get(base, params={"artifact": artifact["id"]})
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/octet-stream"
        assert resp.headers["content-disposition"].startswith("attachment;")
        dispositions[artifact["label"]] = resp.headers["content-disposition"]
    assert dispositions["HTML report"].endswith('.html"')
    assert dispositions["Short HTML"].endswith('.htm"')
    assert dispositions["Bounds YAML"].endswith('.yaml"')
    assert dispositions["Reading YML"].endswith('.yml"')

    api_export = client.post(
        f"{EXPERT}/export",
        headers=WRITE,
        json={"selection": selection, "allow_html": True},
    )
    assert api_export.status_code == 200
    xlsx_html, files_html = _unpack(api_export.content)
    assert any(n.endswith(".html") for n in files_html)
    assert any(n.endswith(".htm") for n in files_html)
    assert any(n.endswith(".yaml") for n in files_html)
    assert any(n.endswith(".yml") for n in files_html)
    wb = load_workbook(BytesIO(xlsx_html))
    evidence_sheet = wb["Evidence"]
    links = {
        row[1].value: (row[2].value, row[2].hyperlink.target if row[2].hyperlink else None)
        for row in evidence_sheet.iter_rows(min_row=2)
    }
    for label, suffix in (
        ("HTML report", ".html"),
        ("Short HTML", ".htm"),
        ("Bounds YAML", ".yaml"),
        ("Reading YML", ".yml"),
    ):
        rel, target = links[label]
        assert rel is not None and rel.endswith(suffix)
        assert target == rel
        assert rel in files_html
    wb.close()

    # CLI --allow-html preserves links and round-trips through review import.
    rubric_path = tmp_path / "rubric.json"
    rubric_path.write_text(json.dumps(RUBRIC))
    evidence_path = tmp_path / "selection.json"
    evidence_path.write_text(json.dumps(selection))
    dest = tmp_path / "html-package.zip"
    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "review",
            "export",
            RUN,
            "--rubric",
            str(rubric_path),
            "--evidence",
            str(evidence_path),
            "--allow-html",
            "--out",
            str(dest),
            "--runs-dir",
            str(root),
        ],
    )
    assert res.exit_code == 0, res.output
    cli_xlsx, cli_files = _unpack(dest.read_bytes())
    assert any(n.endswith(".html") for n in cli_files)
    assert any(n.endswith(".yaml") for n in cli_files)
    wb_cli = load_workbook(BytesIO(cli_xlsx), read_only=True)
    alias = wb_cli["Review"]["A2"].value
    wb_cli.close()
    completed = tmp_path / "completed.xlsx"
    completed.write_bytes(_complete(cli_xlsx, "Reviewer", alias, "1"))
    preview = runner.invoke(app, ["review", "import", str(completed), "--runs-dir", str(root)])
    assert preview.exit_code == 0, preview.output
    token = json.loads(preview.stdout)["confirmation"]
    confirmed = runner.invoke(
        app,
        ["review", "import", str(completed), "--confirm", token, "--runs-dir", str(root)],
    )
    assert confirmed.exit_code == 0, confirmed.output
    assert json.loads(confirmed.stdout)["counts"]["scored"] == 1
