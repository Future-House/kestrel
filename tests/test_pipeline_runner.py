"""Offline tests for pipeline stage runner, Python stages, and Kosmos dev provenance."""

from __future__ import annotations

import hashlib
import json
import signal
import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.text import Text
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.kosmos import ARIES_JOB_NAME, KosmosAgentUnderTest
from kestrel.integrations.kosmos_monitor import MONITOR_SCHEMA, KosmosMonitor, read_monitor_state
from kestrel.models.handoff import load_handoff
from kestrel.pipelines import (
    PIPELINE_RUN_SCHEMA_VERSION,
    STAGE_RUN_SCHEMA_VERSION,
    PipelineError,
    PipelineManifest,
    PythonStageExecutor,
    StageContext,
    build_stage_task,
    import_pipeline,
    run_pipeline,
    run_pipeline_stage,
)
from kestrel.stages.promote import HANDOFF_FILENAME, sha256_file


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _FakeUsageObj:
    def __init__(self, *, session_id: str, cost_usd: float, inp: int, out: int) -> None:
        self.cost_usd = cost_usd
        self.subagent_cost_usd = 0.0
        self.input_token_count = inp
        self.completion_token_count = out
        self.executions = [
            {
                "execution_id": session_id,
                "execution_type": "session",
                "agent": "aries",
                "cost_usd": cost_usd,
                "input_token_count": inp,
                "completion_token_count": out,
            }
        ]


class _FakeKosmosStageClient:
    """Offline fake Edison/Kosmos client that emits declared project entries."""

    def __init__(
        self,
        *,
        entries: dict[str, bytes],
        cost_usd: float | None = 1.25,
        input_tokens: int = 12000,
        output_tokens: int = 900,
        base_url: str = "https://dev.api.platform.edisonscientific.com",
        emit_entries: bool = True,
    ) -> None:
        self.entries = dict(entries)
        self.cost_usd = cost_usd
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.base_url = base_url
        self.emit_entries = emit_entries
        self.uploads: list[dict[str, Any]] = []
        self.messages: list[str] = []
        self.send_kwargs: list[dict[str, Any]] = []
        self.personas: list[dict[str, Any]] = []
        self.session_id = "sess-stage-001"
        self.project_id = "proj-stage-001"

    def list_personas(self) -> list[dict[str, Any]]:
        return list(self.personas)

    def create_persona(self, *, name: str, job_name: str) -> dict[str, Any]:
        row = {"id": f"pers-{len(self.personas) + 1}", "name": name, "job_name": job_name}
        self.personas.append(row)
        return row

    def create_project(self, *, name: str, persona_id: str, description: str, job_name: str) -> str:
        return self.project_id

    def store_file_content(self, *, name: str, file_path: Path, project_id: str) -> dict[str, Any]:
        p = Path(file_path)
        rec = {
            "id": f"ds-{len(self.uploads) + 1}",
            "name": name,
            "path": str(p),
            "bytes": p.stat().st_size,
        }
        self.uploads.append(rec)
        return {"data_storage": rec}

    def send_chat_message(self, **kwargs: Any) -> dict[str, Any]:
        self.send_kwargs.append(kwargs)
        self.messages.append(str(kwargs.get("message") or ""))
        return {"session_id": self.session_id, "status": "running"}

    def get_tasks(self, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    def get_job_event_usage(self, execution_id: Any, execution_type: Any) -> Any:
        if self.cost_usd is None:
            return _FakeUsageObj(session_id=self.session_id, cost_usd=0.0, inp=0, out=0)
        return _FakeUsageObj(
            session_id=self.session_id,
            cost_usd=self.cost_usd,
            inp=self.input_tokens,
            out=self.output_tokens,
        )

    def get_conversation(self, session_id: Any, limit: int = 50) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "messages": [{"role": "assistant", "content": "stage complete"}],
        }

    def search_data_storage(self, **kwargs: Any) -> dict[str, Any]:
        if not self.emit_entries:
            return {"results": []}
        return {
            "results": [
                {"id": f"entry-{i}", "data_storage": {"id": f"entry-{i}", "name": name}}
                for i, name in enumerate(self.entries, 1)
            ]
        }

    def get_data_storage_entry(self, entry_id: Any) -> dict[str, Any]:
        idx = int(str(entry_id).split("-")[-1]) - 1
        name, body = list(self.entries.items())[idx]
        return {
            "id": str(entry_id),
            "data_storage": {
                "id": str(entry_id),
                "name": name,
                "content": body.decode("utf-8"),
            },
        }

    def get_session(self, session_id: Any) -> dict[str, Any]:
        return {"session_id": self.session_id, "project_id": self.project_id}


def _make_package(tmp_path: Path) -> Path:
    src = tmp_path / "src_pipe"
    src.mkdir()
    (src / "s1.md").write_text(
        "Stage 1 for [CASE_ID]. Read schema.json and case_input.json. "
        "Write stage1_out.json and stage_handoff.json.\n",
        encoding="utf-8",
    )
    (src / "s2.md").write_text(
        "Stage 2 for [CASE_ID]. Transform stage1_out.json into "
        "stage2_out.json and stage_handoff.json.\n",
        encoding="utf-8",
    )
    (src / "schema.json").write_text('{"type": "object"}\n', encoding="utf-8")
    mapping = PipelineManifest.model_validate(
        {
            "pipeline_id": "synth-two-stage",
            "title": "Synthetic two-stage pipeline",
            "description": "Standalone synthetic pipeline for stage runner tests.",
            "harness": None,
            "stages": [
                {
                    "stage_id": "extract",
                    "instructions": ["s1.md"],
                    "parameters": [{"name": "CASE_ID", "placeholder": "[CASE_ID]"}],
                    "inputs": [{"name": "schema.json", "path": "schema.json"}],
                    "runtime_inputs": ["case_input.json"],
                    "produces": ["stage_handoff.json", "stage1_out.json"],
                },
                {
                    "stage_id": "transform",
                    "instructions": ["s2.md"],
                    "parameters": [{"name": "CASE_ID", "placeholder": "[CASE_ID]"}],
                    "consumes": [
                        {"stage": "extract", "name": "stage_handoff.json"},
                        {"stage": "extract", "name": "stage1_out.json"},
                    ],
                    "produces": ["stage_handoff.json", "stage2_out.json"],
                },
            ],
        }
    )
    report = import_pipeline(src, mapping, tmp_path / "pkgs")
    return Path(report.pipeline_dir)


def _stage1_entries(
    *, stage_id: str = "extract", pending: list[str] | None = None
) -> dict[str, bytes]:
    out_bytes = json.dumps({"case": "case-01", "items": [1, 2, 3]}, sort_keys=True).encode("utf-8")
    handoff = {
        "schema_version": "synthetic.handoff/v1",
        "producer": "kosmos",
        "stage_id": stage_id,
        "run_id": "r-s1",
        "pending": list(pending or []),
        "completed": [stage_id] if not pending else [],
        "outputs": [{"name": "stage1_out.json", "sha256": _sha256_hex(out_bytes)}],
    }
    return {
        "stage1_out.json": out_bytes,
        "stage_handoff.json": json.dumps(handoff, indent=2).encode("utf-8"),
    }


def _python_transform(ctx: StageContext) -> dict[str, bytes]:
    upstream = json.loads(ctx.inputs["stage1_out.json"].read_text(encoding="utf-8"))
    out_bytes = json.dumps(
        {"case": ctx.params["CASE_ID"], "sum": sum(upstream["items"]), "n": len(upstream["items"])},
        sort_keys=True,
    ).encode("utf-8")
    handoff = {
        "schema_version": "synthetic.handoff/v1",
        "producer": "local_python",
        "stage_id": ctx.stage_id,
        "run_id": ctx.run_id,
        "pending": [],
        "completed": [ctx.stage_id],
        "outputs": [{"name": "stage2_out.json", "sha256": _sha256_hex(out_bytes)}],
    }
    return {
        "stage2_out.json": out_bytes,
        "stage_handoff.json": json.dumps(handoff, indent=2).encode("utf-8"),
    }


# ---------------------------------------------------------------- stage runner + mixed graph


def test_kosmos_stage_to_python_stage_chain_and_checkpoint_replay(tmp_path: Path) -> None:
    pkg = _make_package(tmp_path)
    case_input = tmp_path / "case_input.json"
    case_input.write_text('{"case_id": "case-01"}\n', encoding="utf-8")

    fake_client = _FakeKosmosStageClient(
        entries=_stage1_entries(), cost_usd=1.75, input_tokens=9500, output_tokens=600
    )

    def make_kosmos(_stage_task, log_dir: Path, handoff_spec):
        return KosmosAgentUnderTest(
            fake_client,
            job_name="job-futurehouse-aries-aai-123",
            deployment_suffix="aai-123",
            api_stage="dev",
            service_uri="https://branch-aai-123.dev.example.org",
            deployment_revision="deadbeef1234",
            branch="feat/cheap-aries",
            resolved_models={"orchestrator": "claude-test-1"},
            complete_log_dir=log_dir,
            required_handoff=handoff_spec,
            upload_addendum=True,
            timeout_s=30,
            poll_interval_s=0,
            usage_post_timeout_s=0,
            sleep=lambda _s: None,
        )

    run_rec = run_pipeline(
        pkg,
        output_dir=tmp_path / "run_e2e",
        executors={
            "extract": make_kosmos,
            "transform": PythonStageExecutor(_python_transform, name="python:synth:transform"),
        },
        params={"CASE_ID": "case-01"},
        extra_inputs={"case_input.json": case_input},
        handoff_source_name="stage_handoff.json",
        max_batch_usd=5.0,
    )

    assert run_rec.schema_version == PIPELINE_RUN_SCHEMA_VERSION
    assert run_rec.status == "completed"
    assert run_rec.cost_complete is True
    assert run_rec.total_observed_usd == pytest.approx(1.75)
    assert run_rec.total_input_tokens == 9500
    assert run_rec.total_output_tokens == 600
    assert run_rec.total_tokens == 10100
    assert len(run_rec.stages) == 2

    s1, s2 = run_rec.stages
    assert s1.schema_version == STAGE_RUN_SCHEMA_VERSION
    assert s1.stage_kind == "agent"
    assert s1.status == "completed"
    assert s1.cost_usd == pytest.approx(1.75)
    assert s1.input_tokens == 9500
    assert s1.output_tokens == 600
    assert s1.handoff_path and Path(s1.handoff_path).is_file()
    assert s1.provenance["deployment"]["job_name"] == "job-futurehouse-aries-aai-123"
    assert s1.provenance["deployment"]["deployment_revision"] == "deadbeef1234"
    assert s1.provenance["deployment"]["branch"] == "feat/cheap-aries"
    assert s1.provenance["deployment"]["configured_system_arm"] is True
    # Portable instructions did not contain e14c; Kosmos upload_addendum added delivery footer.
    assert "e14c.data_storage.upload" not in (pkg / "files" / "s1.md").read_text(encoding="utf-8")
    assert "e14c.data_storage.upload" in fake_client.messages[0]
    assert [u["name"] for u in fake_client.uploads] == ["schema.json", "case_input.json"]

    # Stage 2 ran deterministically in Python with $0 / 0 tokens and pinned upstream checksums.
    assert s2.stage_kind == "python"
    assert s2.status == "completed"
    assert s2.cost_usd == 0.0
    assert s2.input_tokens == 0 and s2.output_tokens == 0 and s2.total_tokens == 0
    assert s2.upstream_handoffs["extract"] == s1.handoff_sha256
    assert s2.handoff_path and Path(s2.handoff_path).is_file()
    frozen_s2 = load_handoff(Path(s2.handoff_path))
    assert frozen_s2.n_pending == 0
    s2_out = json.loads((Path(s2.freeze_dir) / "stage2_out.json").read_text(encoding="utf-8"))
    assert s2_out == {"case": "case-01", "n": 3, "sum": 6}

    # Checkpoint-replay: run only stage 2 against the frozen stage 1 handoff!
    replay = run_pipeline(
        pkg,
        output_dir=tmp_path / "replay_s2",
        stages=["transform"],
        executors={"transform": PythonStageExecutor(_python_transform)},
        params={"CASE_ID": "case-01"},
        initial_handoffs={"extract": Path(s1.freeze_dir)},
        handoff_source_name="stage_handoff.json",
    )
    assert replay.status == "completed"
    assert replay.total_observed_usd == 0.0
    assert len(replay.stages) == 1
    assert (
        replay.stages[0].output_checksums["stage2_out.json"]
        == s2.output_checksums["stage2_out.json"]
    )


def test_python_handoff_isolated_from_source_replacement(tmp_path: Path) -> None:
    pkg = _make_package(tmp_path)
    extra = tmp_path / "case.json"
    extra.write_text("{}")
    params = {"CASE_ID": "case-01"}
    upstream = run_pipeline_stage(
        pkg, "extract", executor=PythonStageExecutor(lambda _: _stage1_entries()),
        output_dir=tmp_path / "upstream", params=params, extra_inputs={"case_input.json": extra},
    )
    frozen = Path(upstream.freeze_dir)
    source = frozen / "stage1_out.json"
    a = source.read_bytes()
    staged = []

    def transform(ctx):
        source.write_text('{"items": [9]}')
        staged.append(ctx.inputs["stage1_out.json"])
        return _python_transform(ctx)

    downstream = run_pipeline_stage(
        pkg, "transform", executor=PythonStageExecutor(transform),
        output_dir=tmp_path / "downstream", params=params, handoffs={"extract": frozen},
    )
    assert downstream.status == "completed"
    actual = json.loads((Path(downstream.freeze_dir) / "stage2_out.json").read_bytes())
    assert actual == {"case": "case-01", "sum": 6, "n": 3}
    assert not staged[0].exists()
    assert downstream.supplied_handoffs["stage1_out.json"].artifact_path == str(source)

    source.write_bytes(a)
    retry = tmp_path / "retry"

    def interrupted(ctx):
        staged.append(ctx.inputs["stage1_out.json"])
        assert staged[-1].read_bytes() == a
        raise KeyboardInterrupt

    def run(executor):
        return run_pipeline_stage(
            pkg, "transform", executor=executor, output_dir=retry,
            params=params, handoffs={"extract": frozen},
        )

    with pytest.raises(KeyboardInterrupt):
        run(PythonStageExecutor(interrupted))
    assert not staged[-1].exists()
    assert not list(retry.rglob("stage_run.json"))
    assert not (retry / "handoffs").exists()
    assert run(PythonStageExecutor(_python_transform)).status == "completed"
    assert len(list(retry.rglob("stage_run.json"))) == 1
    assert len(list(retry.rglob(HANDOFF_FILENAME))) == 1

    retry = tmp_path / "changed-before-staging"

    def change_during_setup(*_):
        source.write_text('{"items": [9]}')
        return PythonStageExecutor(lambda _: pytest.fail("changed bytes were supplied"))

    rejected = run(change_during_setup)
    assert rejected.status == "failed"
    assert "changed before staging" in rejected.error
    assert rejected.supplied_handoffs == {}
    assert not (retry / "handoffs").exists()


def test_pipeline_recovery_cli_exposes_resume_and_finalize() -> None:
    result = CliRunner().invoke(app, ["pipeline", "run-stage", "--help"])
    assert result.exit_code == 0
    output = Text.from_ansi(result.output).plain
    for option in ("--resume-state", "--continuation", "--ttl-seconds", "--finalize"):
        assert option in output


@pytest.fixture
def recoverable_stage(tmp_path):
    pkg = _make_package(tmp_path)
    case = tmp_path / "case.json"
    case.write_text("{}", encoding="utf-8")
    output = tmp_path / "run"
    common = dict(output_dir=output, params={"CASE_ID": "case-01"},
                  extra_inputs={"case_input.json": case}, handoff_source_name="stage_handoff.json")
    cli = ["pipeline", "run-stage", str(pkg), "extract", "--output-dir", str(output),
           "--param", "CASE_ID=case-01", "--input", f"case_input.json={case}",
           "--handoff-source", "stage_handoff.json"]
    return pkg, common, cli, output / "extract" / "log" / "monitor.json"


@pytest.mark.parametrize("flags,observation_timeout_s,overrides", [
    ([], None, {}),
    (["--observation-timeout-s", "60", "--ttl-seconds", "3600"], 60, {"ttl_seconds": 3600}),
])
def test_fresh_stage_cli_omits_unset_limits(
    recoverable_stage, monkeypatch, flags, observation_timeout_s, overrides,
):
    _, _, cli, state_path = recoverable_stage
    client = _FakeKosmosStageClient(entries=_stage1_entries(), cost_usd=10)
    # Without an observation timeout, the fake handoff arrives after the old local default.
    clock = iter([0.0] * 30 if observation_timeout_s else [0.0] + [1200.0] * 30)
    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", lambda **kw: KosmosAgentUnderTest(
        client, **kw, monotonic=lambda: next(clock), poll_interval_s=0, usage_post_timeout_s=0,
    ))
    args = [*cli, "--executor", "kosmos"]
    assert CliRunner().invoke(app, args).exit_code != 0
    assert CliRunner().invoke(app, [*args, "--allow-paid-api", "--max-usd", "0"]).exit_code != 0
    assert client.send_kwargs == []
    result = CliRunner().invoke(app, [*args, "--allow-paid-api", *flags])
    assert result.exit_code == 0, result.output
    assert len(client.send_kwargs) == 1
    assert {k: v for k, v in client.send_kwargs[0].items()
            if k in {"timeout", "ttl_seconds"}} == overrides
    saved = read_monitor_state(state_path)
    assert saved["observation_timeout_s"] == observation_timeout_s
    assert saved["ttl_seconds"] == overrides.get("ttl_seconds")
    receipt = json.loads(state_path.with_name("stage_run.json").read_text())
    assert receipt["status"] == "completed" and receipt["cost_usd"] == client.cost_usd
    assert Path(receipt["handoff_path"]).is_file()


def test_observation_without_caps_detaches_without_steering(recoverable_stage, monkeypatch):
    _, _, cli, state_path = recoverable_stage
    client = _FakeKosmosStageClient(entries={}, emit_entries=False)

    def wait_at_gate(*args, **kwargs):
        return {"messages": [
            {"role": "assistant", "content": "", "tool_calls": [{
                "name": "send_message",
                "arguments": {"channel": "app", "wait": True, "display_text": "Approve?"},
            }]},
            {"role": "tool", "name": "send_message", "content": "Message sent."},
        ]}

    def detach(_seconds):
        raise KeyboardInterrupt

    interrupts = []
    monkeypatch.setattr(client, "get_conversation", wait_at_gate)
    monkeypatch.setattr(client, "interrupt_chat_session", interrupts.append, raising=False)
    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", lambda **kw: KosmosAgentUnderTest(
        client, **kw, sleep=detach, usage_post_timeout_s=0,
    ))
    result = CliRunner().invoke(app, [*cli, "--executor", "kosmos", "--allow-paid-api"])
    assert result.exit_code != 0
    assert len(client.send_kwargs) == 1 and interrupts == []
    saved = read_monitor_state(state_path)
    assert saved["final"] and not saved["stop_requested"] and not saved["kosmos_complete"]
    receipt = json.loads(state_path.with_name("stage_run.json").read_text())
    assert receipt["status"] == "incomplete" and receipt["handoff_path"] is None
    assert saved["observation_exit_reason"] == "local_detach"


@pytest.mark.parametrize("nudges", [[], ["--handoff-nudge", "retry", "--max-handoff-nudges", "1"]])
def test_single_turn_pipeline_recovers_late_handoff(tmp_path, monkeypatch, nudges):
    pkg = _make_package(tmp_path)
    case = tmp_path / "case_input.json"
    case.write_text("{}")
    out = tmp_path / "run"
    log = out / "extract" / "log"
    client = _FakeKosmosStageClient(entries=_stage1_entries())
    client.entries["stage1_out.json"] = b"wrong checksum"
    monkeypatch.setattr(client, "get_conversation", lambda *a, **kw: {"messages": [
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "gate-1", "name": "send_message",
            "arguments": {"channel": "app", "wait": True},
        }]},
        {"role": "tool", "name": "send_message", "tool_call_id": "gate-1",
         "content": "Message sent."},
    ]})

    def detach(_seconds):
        raise KeyboardInterrupt

    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected remote mutation or replay")

    monkeypatch.setattr(client, "interrupt_chat_session", unexpected, raising=False)
    monkeypatch.setattr(client, "cancel_task", unexpected, raising=False)
    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", lambda **kw: KosmosAgentUnderTest(
        client, **kw, sleep=detach, usage_post_timeout_s=0, idle_handoff_settle_s=30,
    ))
    cli = CliRunner()
    result = cli.invoke(app, [
        "pipeline", "run", str(pkg), "--output-dir", str(out), "--stage", "extract",
        "--default-executor", "kosmos", "--allow-paid-api", "--observation-timeout-s", "60",
        "--handoff-source", "stage_handoff.json", "--harvest-mode", "slim", "--no-follow-up",
        "--param", "CASE_ID=p1", "--input", f"case_input.json={case}", *nudges,
    ])
    assert len(client.send_kwargs) == 1, result.output
    assert result.exit_code != 0
    assert read_monitor_state(log / "monitor.json")["observation_exit_reason"] == "local_detach"
    original = {p.relative_to(log): p.read_bytes() for p in log.rglob("*") if p.is_file()}
    monkeypatch.setattr(client, "send_chat_message", unexpected)

    monkeypatch.setattr(
        KosmosMonitor, "from_env", lambda **kw: types.SimpleNamespace(client=client),
    )
    dest = tmp_path / "collected"
    args = ["kosmos", "collect", "--state", str(log / "monitor.json"),
            "--dest", str(dest), "--allow-paid-api"]
    result = cli.invoke(app, args)
    assert result.exit_code == 1, result.output
    assert json.loads(result.output)["handoff_status"] == "incomplete"
    assert not dest.exists()

    client.entries = _stage1_entries()
    client.cost_usd = 2.5
    result = cli.invoke(app, args)
    assert result.exit_code == 0, (result.output, result.exception)
    recovered = json.loads(result.output)
    assert recovered["observer_exit_reason"] == "local_detach"
    assert recovered["provider_completion"] == "unknown"
    assert recovered["handoff_status"] == "verified"
    assert recovered["cost_usd"]["session_and_this_project"] == 2.5
    frozen = dest / "handoff"
    handoff = json.loads((frozen / "handoff.json").read_text())
    for item in handoff["outputs"]:
        assert sha256_file(frozen / item["name"]) == item["sha256"]
    assert {p.relative_to(log): p.read_bytes() for p in log.rglob("*") if p.is_file()} == original

    monkeypatch.setattr(KosmosMonitor, "from_env", unexpected)
    # A launch receipt from the same opening can identify the already collected result.
    args[3] = str(log / "launch.json")
    result = cli.invoke(app, args)
    assert result.exit_code == 0 and json.loads(result.output) == recovered
    (frozen / "stage1_out.json").write_text("corrupt")
    result = cli.invoke(app, args)
    assert result.exit_code == 1 and "checksum" in result.output


@pytest.fixture(params=["inline", "signed"])
def competing_handoffs(tmp_path, monkeypatch, request):
    from kestrel.integrations import kosmos_logs

    entry_names = ("stage1_out.json", "stage_handoff.json", "second-version")
    class VersionedClient(_FakeKosmosStageClient):
        def search_data_storage(self, **kwargs):
            result = super().search_data_storage(**kwargs)
            for row in result["results"]:
                if row["data_storage"]["name"] == "second-version":
                    row["data_storage"]["name"] = "stage_handoff.json"
            return result

        def get_data_storage_entry(self, entry_id):
            result = super().get_data_storage_entry(entry_id)
            storage = result["data_storage"]
            if storage["name"] == "second-version":
                storage["name"] = "stage_handoff.json"
            if request.param == "signed":
                storage.pop("content")
                result["storage_locations"] = [{"storage_config": {
                    "storage_type": "gcs", "signed_url": f"https://storage.example/{entry_id}",
                }}]
                storage["version"] = int(str(entry_id).rsplit("-", 1)[1])
            return result

    client = VersionedClient(entries=_stage1_entries())
    handoff = json.loads(client.entries["stage_handoff.json"])
    handoff.update(session_id=client.session_id, project_id=client.project_id)
    handoff["counts"] = {"coverage_gene_keys": 10}
    client.entries["stage_handoff.json"] = json.dumps(handoff).encode()
    handoff["counts"]["coverage_gene_keys"] = 11
    client.entries["second-version"] = json.dumps(handoff).encode()

    def download(url, path, **kwargs):
        index = int(url.rsplit("-", 1)[1]) - 1
        body = client.entries[entry_names[index]]
        path.write_bytes(body)
        return 200, len(body), None, None

    monkeypatch.setattr(kosmos_logs, "_download_signed_url", download)
    original = tmp_path / "original"
    original.mkdir()
    state = original / "monitor.json"
    deployment = {"api_stage": "dev", "api_base_url": client.base_url}
    binding = {"stage_id": "extract", "handoff_source_name": "stage_handoff.json",
               "required_outputs": ["stage1_out.json"]}
    state.write_text(json.dumps({
        "schema_version": MONITOR_SCHEMA, "session_id": client.session_id,
        "project_id": client.project_id, "deployment_provenance": deployment,
        "stage_binding": binding,
    }))

    def connect(**kwargs):
        assert kwargs["session_id"] == client.session_id
        assert kwargs["project_id"] == client.project_id
        assert kwargs["deployment_provenance"] == deployment
        return types.SimpleNamespace(client=client)

    monkeypatch.setattr(KosmosMonitor, "from_env", connect)
    return client, state, tmp_path / "collected"


def test_collect_rejects_competing_handoffs(competing_handoffs):
    client, state, dest = competing_handoffs
    result = CliRunner().invoke(app, [
        "kosmos", "collect", "--state", str(state), "--dest", str(dest), "--allow-paid-api",
    ])
    assert result.exit_code == 1, (result.output, result.exception)
    assert json.loads(result.output)["handoff_status"] == "ambiguous"
    assert [v["storage_entry_id"] for v in json.loads(result.output)["competing_handoffs"]] == [
        "entry-2", "entry-3",
    ]
    assert not dest.exists()
    assert client.send_kwargs == []


def test_collect_explicitly_recovers_the_pinned_version(competing_handoffs, monkeypatch):
    client, state, dest = competing_handoffs
    original = state.read_bytes()
    chosen = client.entries["stage_handoff.json"]
    digest = _sha256_hex(chosen)
    args = [
        "kosmos", "collect", "--state", str(state), "--dest", str(dest), "--allow-paid-api",
        "--storage-entry-id", "entry-2", "--expected-sha256", digest,
    ]
    cli = CliRunner()
    result = cli.invoke(app, args)
    assert result.exit_code == 0, (result.output, result.exception)
    receipt = json.loads((dest / "collection.json").read_bytes())
    assert receipt["selected_handoff"] == {
        "storage_entry_id": "entry-2", "sha256": f"sha256:{digest}",
    }
    assert receipt["competing_handoffs"] == [{
        "storage_entry_id": "entry-3",
        "sha256": "sha256:" + _sha256_hex(client.entries["second-version"]),
    }]
    for key in ("deployment_provenance", "project_id", "session_id", "stage_binding"):
        assert receipt[key] == json.loads(original)[key]
    frozen = dest / "handoff"
    assert (frozen / "stage_handoff.json").read_bytes() == chosen
    for item in load_handoff(frozen / "handoff.json").outputs:
        assert sha256_file(frozen / item.name) == item.sha256
    assert state.read_bytes() == original
    assert client.send_kwargs == []

    def unexpected(**kwargs):
        pytest.fail("Retry must not contact Edison")

    monkeypatch.setattr(KosmosMonitor, "from_env", unexpected)
    assert cli.invoke(app, args).exit_code == 0
    assert cli.invoke(app, args[:-4]).exit_code == 1
    assert cli.invoke(app, [*args[:-1], "0" * 64]).exit_code == 1
    (frozen / "stage_handoff.json").write_text("corrupt")
    assert cli.invoke(app, args).exit_code == 1


@pytest.mark.parametrize("failure", [
    "unknown_id", "companion_id", "digest", "companion", "stage", "session", "project", "route",
    "missing_session",
])
def test_failed_handoff_selection_publishes_nothing(competing_handoffs, monkeypatch, failure):
    client, state, dest = competing_handoffs
    original = state.read_bytes()
    entry_id = "entry-2"
    if failure in {"stage", "session", "project", "companion", "missing_session"}:
        handoff = json.loads(client.entries["stage_handoff.json"])
        if failure == "companion":
            handoff["outputs"][0]["sha256"] = "0" * 64
        elif failure == "missing_session":
            handoff.pop("session_id")
        else:
            handoff[f"{failure}_id"] = "foreign"
        client.entries["stage_handoff.json"] = json.dumps(handoff).encode()
    digest = _sha256_hex(client.entries["stage_handoff.json"])
    if failure == "unknown_id":
        entry_id = "entry-99"
    if failure == "companion_id":
        entry_id = "entry-1"  # Exists, but is a companion, not a handoff.
    if failure == "digest":
        digest = _sha256_hex(client.entries["second-version"])
    if failure == "route":
        monkeypatch.setattr(client, "get_session", lambda *a: {"project_id": "foreign"})
    result = CliRunner().invoke(app, [
        "kosmos", "collect", "--state", str(state), "--dest", str(dest), "--allow-paid-api",
        "--storage-entry-id", entry_id, "--expected-sha256", digest,
    ])
    assert result.exit_code == 1, (result.output, result.exception)
    expected = {
        "unknown_id": "unavailable", "companion_id": "unavailable",
        "digest": "checksum", "route": "recorded project",
    }.get(failure, '"handoff_status": "incomplete"')
    assert expected in result.output
    assert not dest.exists()
    assert not list(dest.parent.glob(".kestrel-collect-*"))
    assert state.read_bytes() == original
    assert client.send_kwargs == []


def test_fresh_stage_cli_does_not_replay_ambiguous_dispatch(recoverable_stage, monkeypatch):
    _, _, cli, state_path = recoverable_stage
    client = _FakeKosmosStageClient(entries=_stage1_entries())

    def dispatch(**kwargs):
        client.send_kwargs.append(kwargs)
        raise TimeoutError("response lost")

    monkeypatch.setattr(client, "send_chat_message", dispatch)
    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", lambda **kw: KosmosAgentUnderTest(
        client, **kw, poll_interval_s=0, usage_post_timeout_s=0,
    ))
    args = [*cli, "--executor", "kosmos", "--allow-paid-api"]
    assert CliRunner().invoke(app, args).exit_code != 0
    launch = state_path.with_name("launch.json")
    journal = json.loads(launch.read_bytes())
    assert journal["dispatch_attempted"] is True and journal["project_id"] == client.project_id
    receipt = state_path.with_name("stage_run.json")
    before = receipt.read_bytes()
    retry = CliRunner().invoke(app, args)
    assert retry.exit_code != 0 and "launch receipt" in retry.output
    assert len(client.send_kwargs) == 1 and len(client.personas) == 1
    assert receipt.read_bytes() == before and not state_path.exists()


def test_pipeline_resume_cli_preserves_session_and_segment_telemetry(
    recoverable_stage, monkeypatch,
):
    pkg, common, cli, state_path = recoverable_stage
    client = _FakeKosmosStageClient(entries=_stage1_entries(), emit_entries=False)
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    first = run_pipeline_stage(pkg, "extract", **common, executor=KosmosAgentUnderTest(
        client, timeout_s=2, ttl_seconds=3_600, monotonic=lambda: now, sleep=sleep,
        usage_post_timeout_s=0,
    ))
    assert first.status == "incomplete"
    assert client.send_kwargs[0]["ttl_seconds"] == 3_600
    before = read_monitor_state(state_path)
    assert before["segments"][0]["elapsed_s"] == 2
    assert before["segments"][0]["ending_posted_usd"] == 1.25
    client.emit_entries = True
    client.cost_usd = 2.0
    initial_uploads = list(client.uploads)
    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", lambda **kw: KosmosAgentUnderTest(
        client, **kw, poll_interval_s=0, usage_post_timeout_s=0,
    ))
    args = [*cli, "--executor", "kosmos", "--allow-paid-api", "--observation-timeout-s", "60",
            "--ttl-seconds", "7200", "--resume-state",
            str(state_path), "--continuation", "Continue writing the remaining output."]
    for required in ("--allow-paid-api", "--continuation"):
        i = args.index(required)
        width = 1 if required == "--allow-paid-api" else 2
        assert CliRunner().invoke(app, args[:i] + args[i + width:]).exit_code != 0
    assert len(client.send_kwargs) == 1
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert len(client.send_kwargs) == 2
    assert len(client.personas) == 1 and client.uploads == initial_uploads
    assert client.send_kwargs[-1] == {
        "session_id": client.session_id, "project_id": client.project_id,
        "message": "Continue writing the remaining output.",
        "ttl_seconds": 7200, "job_name": ARIES_JOB_NAME,
    }
    after = read_monitor_state(state_path)
    receipt = json.loads(state_path.with_name("stage_run.json").read_text())
    assert receipt["run_id"] == first.run_id
    assert receipt["cost_usd"] == 2.0  # Cumulative, not 1.25 + 2.0.
    assert receipt["segmented_run"] is after["segmented_run"] is True
    assert receipt["resume_of"] == after["resume_of"] == before["segments"][0]["segment_id"]
    assert receipt["segments"] == after["segments"]
    assert after["segments"][0] == before["segments"][0]
    assert after["segments"][1]["posted_usd_delta"] == 0.75
    assert after["segments"][1]["observation_timeout_s"] == 60
    assert sha256_file(Path(receipt["handoff_path"])) == receipt["handoff_sha256"]
    assert CliRunner().invoke(app, args).exit_code != 0
    assert len(client.send_kwargs) == 2


@pytest.mark.parametrize("invalid", [
    "session_id", "project_id", "persona_id", "stage", "deployment", "dispatch_unknown",
])
def test_pipeline_resume_fails_closed(recoverable_stage, monkeypatch, invalid):
    pkg, common, _, state_path = recoverable_stage
    client = _FakeKosmosStageClient(entries={}, cost_usd=2.0)
    ticks = iter(range(100))
    first = run_pipeline_stage(pkg, "extract", **common, executor=KosmosAgentUnderTest(
        client, timeout_s=10, monotonic=lambda: next(ticks), usage_post_timeout_s=0,
        poll_interval_s=0,
    ))
    assert first.status == "incomplete"
    prior = read_monitor_state(state_path)
    if invalid in {"session_id", "project_id", "persona_id"}:
        prior[invalid] = "wrong-id"
        state_path.write_text(json.dumps(prior))
    if invalid == "stage":
        common["params"] = {"CASE_ID": "different-case"}
    agent = KosmosAgentUnderTest(
        client, timeout_s=60, api_stage="staging" if invalid == "deployment" else None,
    )
    resume = dict(**common, resume_state=state_path, continuation="Continue.")
    if invalid in {"session_id", "project_id", "persona_id", "stage"}:
        with pytest.raises(PipelineError, match=r"do not match|differs from"):
            run_pipeline_stage(pkg, "extract", **resume, executor=agent)
    elif invalid == "deployment":
        failure = run_pipeline_stage(pkg, "extract", **resume, executor=agent)
        assert failure.status == "failed"
        assert "eligible receipt" in failure.error
    else:
        send = client.send_chat_message

        def accepted_but_reply_lost(**kwargs):
            send(**kwargs)
            raise TimeoutError("provider dispatch accepted, reply lost")

        monkeypatch.setattr(client, "send_chat_message", accepted_but_reply_lost)
        failure = run_pipeline_stage(pkg, "extract", **resume, executor=agent)
        assert failure.status == "failed" and "outcome unknown" in failure.error
        pending = read_monitor_state(state_path)
        assert pending["continuation_dispatch"] == "pending"
        # A later monitor exit does not turn an ambiguous dispatch into a safe retry.
        pending["final"] = True
        state_path.write_text(json.dumps(pending))
        retry = run_pipeline_stage(pkg, "extract", **resume, executor=KosmosAgentUnderTest(
            client, timeout_s=60,
        ))
        assert retry.status == "failed"
    assert len(client.messages) == (2 if invalid == "dispatch_unknown" else 1)


@pytest.mark.parametrize("valid", [True, False])
def test_pipeline_finalize_cli_after_detached_monitor(recoverable_stage, monkeypatch, valid):
    pkg, common, cli, state_path = recoverable_stage
    entries = _stage1_entries()
    if not valid:
        entries["stage1_out.json"] = b"{}"
    client = _FakeKosmosStageClient(entries=entries)

    def exit_on_first_poll(**_kwargs):
        raise SystemExit(1)

    original = client.get_tasks
    monkeypatch.setattr(client, "get_tasks", exit_on_first_poll)
    with pytest.raises(SystemExit):
        run_pipeline_stage(pkg, "extract", **common, executor=KosmosAgentUnderTest(client))
    assert not state_path.with_name("stage_run.json").exists()
    pending = CliRunner().invoke(app, [*cli, "--finalize", str(state_path)])
    assert pending.exit_code != 0
    monkeypatch.setattr(client, "get_tasks", original)
    now = datetime.now(UTC)

    def sleep(seconds):
        nonlocal now
        now += timedelta(seconds=seconds)

    saved = read_monitor_state(state_path)
    monitor = KosmosMonitor(
        client, session_id=saved["session_id"], project_id=saved["project_id"],
        dest=state_path.parent, observation_timeout_s=1, now=lambda: now, sleep=sleep,
    )
    state = monitor.run()
    assert state["final"] and not state["kosmos_complete"]
    assert state["stage_binding"] == saved["stage_binding"]

    def no_client(**_kwargs):
        pytest.fail("Offline finalization must not construct a client")

    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", no_client)
    result = CliRunner().invoke(app, [*cli, "--finalize", str(state_path)])
    receipt = json.loads(state_path.with_name("stage_run.json").read_text())
    assert receipt["provenance"]["finalized_from_monitor"] is True
    assert receipt["cost_usd"] == client.cost_usd
    assert receipt["segments"] == state["segments"]
    assert len(client.messages) == 1
    if valid:
        assert result.exit_code == 0, result.output
        frozen_path = Path(receipt["handoff_path"])
        assert receipt["handoff_sha256"] == sha256_file(frozen_path)
        finalized = read_monitor_state(state_path)
        assert finalized["frozen_handoff"]["handoff_sha256"] == receipt["handoff_sha256"]
        for item in load_handoff(frozen_path).outputs:
            assert item.sha256 == sha256_file(frozen_path.parent / item.name)
        assert run_pipeline_stage(pkg, "extract", **common, finalize_state=state_path).status == (
            "completed"
        )
        (frozen_path.parent / "stage1_out.json").write_bytes(b"{}")
        with pytest.raises(PipelineError, match="SHA-256 verification"):
            run_pipeline_stage(pkg, "extract", **common, finalize_state=state_path)
    else:
        assert result.exit_code == 1
        assert receipt["status"] == "failed" and receipt["handoff_path"] is None
        assert not (common["output_dir"] / "handoffs" / "extract" / HANDOFF_FILENAME).exists()
        assert not read_monitor_state(state_path).get("frozen_handoff", {}).get("frozen")
        # Failed validation must not shadow a later harvested output with stale local bytes.
        assert not state_path.with_name("stage1_out.json").exists()


def test_runtime_inputs_validation_and_collision(tmp_path: Path) -> None:
    pkg = _make_package(tmp_path)
    with pytest.raises(PipelineError, match="runtime inputs: missing"):
        build_stage_task(pkg, "extract", params={"CASE_ID": "c1"})
    case_in = tmp_path / "case_input.json"
    case_in.write_text("{}", encoding="utf-8")
    st = build_stage_task(
        pkg, "extract", params={"CASE_ID": "c1"}, extra_inputs={"case_input.json": case_in}
    )
    assert st.input_checksums["case_input.json"] == sha256_file(case_in)


# ---------------------------------------------------------------- Kosmos from_env provenance


def test_kosmos_from_env_dev_branch_provenance_and_secret_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, Any]] = []

    class _FakeEdisonClient:
        def __init__(self, **kw: Any) -> None:
            captured.append(kw)
            self.base_url = kw.get("service_uri") or "https://dev.api.platform.edisonscientific.com"

    fake_mod = types.ModuleType("edison_client")
    fake_mod.EdisonClient = _FakeEdisonClient  # type: ignore[attr-defined]
    fake_models = types.ModuleType("edison_client.models")

    class _ExecType:
        SESSION = "session"

    fake_models.ExecutionType = _ExecType  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "edison_client", fake_mod)
    monkeypatch.setitem(sys.modules, "edison_client.models", fake_models)

    monkeypatch.setenv("EDISON_PLATFORM_API_KEY", "super-secret-token-xyz")
    monkeypatch.setenv("EDISON_DEV_API_KEY", "private-dev-token")
    monkeypatch.setenv("KESTREL_KOSMOS_DEPLOYMENT_SUFFIX", "aai-42")
    monkeypatch.setenv("KESTREL_EDISON_STAGE", "dev")
    monkeypatch.setenv("KESTREL_EDISON_SERVICE_URI", "https://dev-aai-42.example.org/")
    monkeypatch.setenv("KESTREL_KOSMOS_DEPLOYMENT_REVISION", "abc1234")
    monkeypatch.setenv("KESTREL_KOSMOS_BRANCH", "feat/fast-splices")
    monkeypatch.delenv("KESTREL_KOSMOS_JOB_NAME", raising=False)
    monkeypatch.delenv("KESTREL_KOSMOS_PERSONA_ID", raising=False)

    aut = KosmosAgentUnderTest.from_env(timeout_s=60.0)
    assert aut.job_name == "job-futurehouse-aries-aai-42"
    assert aut.persona_name == "kestrel-kosmos-aai-42"
    assert aut.api_stage == "dev"
    assert aut.service_uri == "https://dev-aai-42.example.org"
    assert aut.deployment_revision == "abc1234"
    assert aut.branch == "feat/fast-splices"
    assert captured == [{
        "stage": "DEV", "service_uri": "https://dev-aai-42.example.org",
        "api_key": "private-dev-token",
    }]

    prov = aut.deployment_provenance()
    assert prov["job_name"] == "job-futurehouse-aries-aai-42"
    assert prov["deployment_suffix"] == "aai-42"
    assert prov["deployment_revision"] == "abc1234"
    assert prov["branch"] == "feat/fast-splices"
    assert prov["configured_system_arm"] is True
    assert prov["api_key_env"] == "EDISON_DEV_API_KEY"
    assert "super-secret-token-xyz" not in json.dumps(prov)
    assert "private-dev-token" not in json.dumps(prov)

    monitor_kw = dict(session_id="s", project_id="p", dest="log", observation_timeout_s=60)
    KosmosMonitor.from_env(deployment_provenance=prov, **monitor_kw)
    assert captured[-1] == captured[0]
    monkeypatch.setenv("EDISON_DEV_API_KEY", "")
    monkeypatch.setenv("EDISON_API_KEY", "legacy-token")
    for construct in (
        lambda: KosmosAgentUnderTest.from_env(timeout_s=60.0),
        lambda: KosmosMonitor.from_env(deployment_provenance=prov, **monitor_kw),
    ):
        with pytest.raises(ValueError, match="EDISON_DEV_API_KEY") as error:
            construct()
        assert "super-secret-token-xyz" not in str(error.value)
        assert "legacy-token" not in str(error.value)
    assert len(captured) == 2
    monkeypatch.setenv("EDISON_DEV_API_KEY", "private-dev-token")
    platform = KosmosAgentUnderTest.from_env(api_stage="prod")
    assert captured[-1]["api_key"] == "super-secret-token-xyz"
    assert platform.deployment_provenance()["api_key_env"] == "EDISON_PLATFORM_API_KEY"
    with pytest.raises(ValueError, match="endpoint differs"):
        KosmosMonitor.from_env(
            deployment_provenance={**prov, "api_base_url": "https://other.example.org"},
            **monitor_kw,
        )

    # Rejects credential-bearing URLs or query strings and bad suffixes
    with pytest.raises(ValueError, match="credentials"):
        KosmosAgentUnderTest.from_env(service_uri="https://user:secret@dev.example.org")
    with pytest.raises(ValueError, match="query"):
        KosmosAgentUnderTest.from_env(service_uri="https://dev.example.org?api_key=leak")
    with pytest.raises(ValueError, match="deployment_suffix"):
        KosmosAgentUnderTest.from_env(deployment_suffix="BAD_SUFFIX!")


def test_find_persona_respects_job_name() -> None:
    from kestrel.integrations.kosmos import find_persona

    class _Client:
        def list_personas(self) -> list[dict[str, Any]]:
            return [
                {"id": "p-prod", "name": "shared", "job_name": ARIES_JOB_NAME},
                {"id": "p-dev", "name": "shared", "job_name": "job-futurehouse-aries-dev1"},
            ]

    assert find_persona(_Client(), name="shared", job_name="job-futurehouse-aries-dev1") == "p-dev"
    assert find_persona(_Client(), name="shared", job_name="job-futurehouse-aries-other") is None


# ---------------------------------------------------------------- failure modes


def test_failure_modes_missing_output_pending_tamper_budget_and_incomplete(tmp_path: Path) -> None:
    pkg = _make_package(tmp_path)
    case_in = tmp_path / "case_input.json"
    case_in.write_text('{"case_id": "c1"}\n', encoding="utf-8")

    # 1. Missing declared output file -> failed, no handoff, stage 2 not_run
    run_missing = run_pipeline(
        pkg,
        output_dir=tmp_path / "r_missing",
        executors={
            "extract": PythonStageExecutor(lambda _ctx: {"stage1_out.json": "{}"}),
            "transform": PythonStageExecutor(_python_transform),
        },
        params={"CASE_ID": "c1"},
        extra_inputs={"case_input.json": case_in},
    )
    assert run_missing.status == "failed"
    assert run_missing.stages[0].status == "failed"
    assert run_missing.stages[0].handoff_path is None
    assert run_missing.stages[1].status == "not_run"

    # 2. Pending handoff items -> failed, no handoff
    pending_entries = _stage1_entries(pending=["pass_2"])
    rec_pending = run_pipeline_stage(
        pkg,
        "extract",
        executor=PythonStageExecutor(lambda _ctx: pending_entries),
        output_dir=tmp_path / "r_pending",
        params={"CASE_ID": "c1"},
        extra_inputs={"case_input.json": case_in},
        handoff_source_name="stage_handoff.json",
    )
    assert rec_pending.status == "failed"
    assert rec_pending.handoff_path is None

    # 3. Kosmos AgentIncomplete (local observation timeout) -> incomplete, downstream not_run
    fake_over = _FakeKosmosStageClient(entries=_stage1_entries(), cost_usd=9.50, emit_entries=False)
    over_ticks = iter(range(100))
    run_over = run_pipeline(
        pkg,
        output_dir=tmp_path / "r_over",
        executors={
            "extract": lambda _st, log_dir, hspec: KosmosAgentUnderTest(
                fake_over,
                complete_log_dir=log_dir,
                required_handoff=hspec,
                timeout_s=5.0,
                poll_interval_s=0,
                usage_post_timeout_s=0,
                monotonic=lambda: float(next(over_ticks)),
                sleep=lambda _s: None,
            ),
            "transform": PythonStageExecutor(_python_transform),
        },
        params={"CASE_ID": "c1"},
        extra_inputs={"case_input.json": case_in},
        handoff_source_name="stage_handoff.json",
    )
    assert run_over.status == "incomplete"
    assert run_over.stages[0].status == "incomplete"
    assert run_over.stages[0].cost_usd == pytest.approx(9.50)
    assert run_over.stages[0].handoff_path is None
    assert run_over.stages[1].status == "not_run"

    # 4. Tampered upstream handoff fails before launching stage 2
    good_s1 = run_pipeline_stage(
        pkg,
        "extract",
        executor=PythonStageExecutor(lambda _ctx: _stage1_entries()),
        output_dir=tmp_path / "r_good_s1",
        params={"CASE_ID": "c1"},
        extra_inputs={"case_input.json": case_in},
        handoff_source_name="stage_handoff.json",
    )
    assert good_s1.status == "completed" and good_s1.freeze_dir is not None
    (Path(good_s1.freeze_dir) / "stage1_out.json").write_text(
        '{"tampered": true}', encoding="utf-8"
    )
    with pytest.raises(PipelineError, match="does not match its handoff sha256"):
        run_pipeline_stage(
            pkg,
            "transform",
            executor=PythonStageExecutor(_python_transform),
            output_dir=tmp_path / "r_tampered_s2",
            params={"CASE_ID": "c1"},
            handoffs={"extract": Path(good_s1.freeze_dir)},
            handoff_source_name="stage_handoff.json",
        )

    # 5. max_batch_usd halts next LLM stage when cap reached
    fake_s1 = _FakeKosmosStageClient(entries=_stage1_entries(), cost_usd=2.50)
    fake_s2 = _FakeKosmosStageClient(entries={}, cost_usd=1.00)
    run_capped = run_pipeline(
        pkg,
        output_dir=tmp_path / "r_capped",
        executors={
            "extract": lambda _st, log_dir, hspec: KosmosAgentUnderTest(
                fake_s1,
                complete_log_dir=log_dir,
                required_handoff=hspec,
                timeout_s=30.0,
                poll_interval_s=0,
                usage_post_timeout_s=0,
                sleep=lambda _s: None,
            ),
            "transform": lambda _st, log_dir, hspec: KosmosAgentUnderTest(
                fake_s2,
                complete_log_dir=log_dir,
                required_handoff=hspec,
                timeout_s=30.0,
                poll_interval_s=0,
                usage_post_timeout_s=0,
                sleep=lambda _s: None,
            ),
        },
        params={"CASE_ID": "c1"},
        extra_inputs={"case_input.json": case_in},
        handoff_source_name="stage_handoff.json",
        max_batch_usd=2.0,
    )
    assert run_capped.stages[0].status == "completed"
    assert run_capped.stages[1].status == "not_run"
    assert "max_batch_usd" in (run_capped.stages[1].error or "")
    assert fake_s2.messages == []


# ---------------------------------------------------------------- CLI


def test_cli_pipeline_run_python_and_paid_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg = _make_package(tmp_path)
    case_in = tmp_path / "case_input.json"
    case_in.write_text('{"case_id": "cli-01"}\n', encoding="utf-8")

    # Dynamically expose a tiny helper module for python: executor spec
    helper = tmp_path / "synth_exec.py"
    helper.write_text(
        "import json\n"
        "def run_s1(ctx):\n"
        "    out = json.dumps({'items': [4, 5]})\n"
        "    return {'stage1_out.json': out, 'stage_handoff.json': '{}'}\n"
        "def run_s2(ctx):\n"
        "    data = json.loads(ctx.inputs['stage1_out.json'].read_text())\n"
        "    out = json.dumps({'sum': sum(data['items'])})\n"
        "    return {'stage2_out.json': out, 'stage_handoff.json': '{}'}\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "pipeline",
            "run",
            str(pkg),
            "--output-dir",
            str(tmp_path / "cli_out"),
            "--stage-executor",
            "extract=python:synth_exec:run_s1",
            "--stage-executor",
            "transform=python:synth_exec:run_s2",
            "--param",
            "CASE_ID=cli-01",
            "--input",
            f"case_input.json={case_in}",
        ],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["status"] == "completed"
    assert payload["total_observed_usd"] == 0.0
    assert (Path(payload["frozen_handoffs"]["transform"]) / HANDOFF_FILENAME).is_file()

    def cannot_connect(**kwargs):
        pytest.fail("ineligible launch tried to construct an Edison client")

    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", cannot_connect)
    stage_args = [
        "pipeline", "run-stage", str(pkg), "extract", "--output-dir", str(tmp_path / "cli_blocked"),
        "--executor", "kosmos", "--param", "CASE_ID=cli-01",
        "--input", f"case_input.json={case_in}",
    ]
    for settings, code, expected in [
        ([], 1, "--allow-paid-api"),
        (
            ["--allow-paid-api", "--observation-timeout-s", "inf"],
            1,
            "finite positive --observation-timeout-s",
        ),
        (
            ["--allow-paid-api", "--observation-timeout-s", "0"],
            1,
            "finite positive --observation-timeout-s",
        ),
        (["--allow-paid-api", "--max-usd", "5"], 2, "--max-usd"),
        (["--allow-paid-api", "--max-wall-s", "1"], 2, "--max-wall-s"),
    ]:
        blocked = runner.invoke(app, [*stage_args, *settings])
        assert blocked.exit_code == code, blocked.output
        assert expected in Text.from_ansi(blocked.output).plain


@pytest.mark.parametrize("legacy_receipt", [False, True])
def test_pipeline_resume_allows_unrelated_downstream_prompt_edit(
    recoverable_stage, legacy_receipt: bool
) -> None:
    from kestrel.pipelines.package import FILES_DIR, MANIFEST_NAME, META_DIR, pin_package

    pkg, common, _, state_path = recoverable_stage
    client = _FakeKosmosStageClient(entries={}, cost_usd=1.0)
    ticks = iter(range(100))
    first = run_pipeline_stage(
        pkg,
        "extract",
        **common,
        executor=KosmosAgentUnderTest(
            client,
            timeout_s=10,
            monotonic=lambda: next(ticks),
            usage_post_timeout_s=0,
            poll_interval_s=0,
        ),
    )
    assert first.status == "incomplete"
    before_manifest_sha = sha256_file(pkg / META_DIR / MANIFEST_NAME)
    saved = read_monitor_state(state_path)
    assert "stage_prompt_sha256" in saved["stage_binding"]
    if legacy_receipt:
        saved["stage_binding"].pop("stage_prompt_sha256")
        state_path.write_text(json.dumps(saved), encoding="utf-8")

    # Edit unrelated downstream stage (transform -> s2.md) and re-pin package.
    (pkg / FILES_DIR / "s2.md").write_text(
        "Transform [CASE_ID] with updated downstream guidance.\n", encoding="utf-8"
    )
    pin_package(pkg)
    assert sha256_file(pkg / META_DIR / MANIFEST_NAME) != before_manifest_sha

    client.entries = _stage1_entries()
    resumed = run_pipeline_stage(
        pkg,
        "extract",
        **common,
        resume_state=state_path,
        continuation="Continue extract.",
        executor=KosmosAgentUnderTest(
            client, timeout_s=60, usage_post_timeout_s=0, poll_interval_s=0
        ),
    )
    assert resumed.status == "completed"
    assert len(client.messages) == 2


def test_pipeline_resume_rejects_target_stage_prompt_edit(recoverable_stage) -> None:
    from kestrel.pipelines.package import FILES_DIR, pin_package

    pkg, common, _, state_path = recoverable_stage
    client = _FakeKosmosStageClient(entries={}, cost_usd=1.0)
    ticks = iter(range(100))
    first = run_pipeline_stage(
        pkg,
        "extract",
        **common,
        executor=KosmosAgentUnderTest(
            client,
            timeout_s=10,
            monotonic=lambda: next(ticks),
            usage_post_timeout_s=0,
            poll_interval_s=0,
        ),
    )
    assert first.status == "incomplete"

    # Edit target stage (extract -> s1.md) and re-pin package.
    (pkg / FILES_DIR / "s1.md").write_text(
        "Extract [CASE_ID] with changed target instructions.\n", encoding="utf-8"
    )
    pin_package(pkg)

    with pytest.raises(PipelineError, match="differs from"):
        run_pipeline_stage(
            pkg,
            "extract",
            **common,
            resume_state=state_path,
            continuation="Continue extract.",
            executor=KosmosAgentUnderTest(client, timeout_s=60),
        )
    assert len(client.messages) == 1


@pytest.mark.parametrize("error_kind", ["auth", "dns", "connect"])
def test_pipeline_resume_restores_state_on_confirmed_pre_dispatch_error(
    recoverable_stage, monkeypatch: pytest.MonkeyPatch, error_kind: str
) -> None:
    import socket

    pkg, common, _, state_path = recoverable_stage
    client = _FakeKosmosStageClient(entries={}, cost_usd=1.0)
    ticks = iter(range(100))
    first = run_pipeline_stage(
        pkg,
        "extract",
        **common,
        executor=KosmosAgentUnderTest(
            client,
            timeout_s=10,
            monotonic=lambda: next(ticks),
            usage_post_timeout_s=0,
            poll_interval_s=0,
        ),
    )
    assert first.status == "incomplete"
    prior_state = read_monitor_state(state_path)
    original_send = client.send_chat_message

    class _ChatError(Exception):
        pass

    class ConnectError(Exception):
        pass

    def fail_before_send(**_kwargs):
        if error_kind == "auth":
            raise _ChatError("An unexpected error occurred: Exception('Failed to authenticate')")
        if error_kind == "dns":
            raise socket.gaierror(8, "nodename nor servname provided, or not known")
        raise ConnectError("All connection attempts failed")

    monkeypatch.setattr(client, "send_chat_message", fail_before_send)
    failed = run_pipeline_stage(
        pkg,
        "extract",
        **common,
        resume_state=state_path,
        continuation="Continue after offline error.",
        executor=KosmosAgentUnderTest(client, timeout_s=60),
    )
    assert failed.status == "failed"
    assert "failed before send" in (failed.error or "")
    restored = read_monitor_state(state_path)
    assert restored["updated_utc"] > prior_state["updated_utc"]
    assert restored == {**prior_state, "updated_utc": restored["updated_utc"]}
    assert restored.get("continuation_dispatch") != "pending"
    assert restored["final"] is True
    assert len(restored["segments"]) == 1

    # Once network/auth recovers, --resume-state succeeds cleanly.
    monkeypatch.setattr(client, "send_chat_message", original_send)
    client.entries = _stage1_entries()
    resumed = run_pipeline_stage(
        pkg,
        "extract",
        **common,
        resume_state=state_path,
        continuation="Continue after recovery.",
        executor=KosmosAgentUnderTest(
            client, timeout_s=60, usage_post_timeout_s=0, poll_interval_s=0
        ),
    )
    assert resumed.status == "completed"
    assert len(client.messages) == 2


def test_kosmos_persona_name_env_fallback_and_cli_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakeEdisonClient:
        def __init__(self, **_kw: Any) -> None:
            self.base_url = "https://api.platform.edisonscientific.com"

    fake_mod = types.ModuleType("edison_client")
    fake_mod.EdisonClient = _FakeEdisonClient  # type: ignore[attr-defined]
    fake_models = types.ModuleType("edison_client.models")

    class _ExecType:
        SESSION = "session"

    fake_models.ExecutionType = _ExecType  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "edison_client", fake_mod)
    monkeypatch.setitem(sys.modules, "edison_client.models", fake_models)

    monkeypatch.delenv("KESTREL_KOSMOS_DEPLOYMENT_SUFFIX", raising=False)
    monkeypatch.delenv("KESTREL_KOSMOS_JOB_NAME", raising=False)
    monkeypatch.delenv("KESTREL_KOSMOS_PERSONA_ID", raising=False)
    monkeypatch.setenv("KESTREL_KOSMOS_PERSONA_NAME", "ferroptosis-env-persona")

    from_env = KosmosAgentUnderTest.from_env(timeout_s=60.0)
    assert from_env.persona_name == "ferroptosis-env-persona"

    explicit = KosmosAgentUnderTest.from_env(timeout_s=60.0, persona_name="ferroptosis-cli-persona")
    assert explicit.persona_name == "ferroptosis-cli-persona"

    # CLI wiring for both `pipeline run-stage` and `pipeline run`
    pkg = _make_package(tmp_path)
    case_in = tmp_path / "case_input.json"
    case_in.write_text('{"case_id": "p1"}\n', encoding="utf-8")
    seen_kwargs: list[dict[str, Any]] = []

    def fake_from_env(**kw: Any) -> KosmosAgentUnderTest:
        seen_kwargs.append(dict(kw))
        return KosmosAgentUnderTest(
            _FakeKosmosStageClient(entries=_stage1_entries()),
            timeout_s=60.0,
            persona_name=kw.get("persona_name"),
            complete_log_dir=kw.get("complete_log_dir"),
            required_handoff=kw.get("required_handoff"),
            usage_post_timeout_s=0,
            poll_interval_s=0,
        )

    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", staticmethod(fake_from_env))
    runner = CliRunner()
    res_stage = runner.invoke(
        app,
        [
            "pipeline",
            "run-stage",
            str(pkg),
            "extract",
            "--output-dir",
            str(tmp_path / "stage_out"),
            "--executor",
            "kosmos",
            "--allow-paid-api",
            "--observation-timeout-s",
            "60",
            "--handoff-source",
            "stage_handoff.json",
            "--persona-name",
            "study-ferroptosis-stage",
            "--param",
            "CASE_ID=p1",
            "--input",
            f"case_input.json={case_in}",
        ],
    )
    assert res_stage.exit_code == 0, res_stage.output
    assert seen_kwargs[-1]["persona_name"] == "study-ferroptosis-stage"

    res_run = runner.invoke(
        app,
        [
            "pipeline",
            "run",
            str(pkg),
            "--output-dir",
            str(tmp_path / "pipe_out"),
            "--stage",
            "extract",
            "--default-executor",
            "kosmos",
            "--allow-paid-api",
            "--observation-timeout-s",
            "60",
            "--handoff-source",
            "stage_handoff.json",
            "--persona-name",
            "study-ferroptosis-run",
            "--param",
            "CASE_ID=p1",
            "--input",
            f"case_input.json={case_in}",
        ],
    )
    assert res_run.exit_code == 0, res_run.output
    assert seen_kwargs[-1]["persona_name"] == "study-ferroptosis-run"

    # --finalize rejects --persona-name as an executor option
    res_fin = runner.invoke(
        app,
        [
            "pipeline",
            "run-stage",
            str(pkg),
            "extract",
            "--output-dir",
            str(tmp_path / "stage_out"),
            "--finalize",
            str(tmp_path / "stage_out" / "extract" / "log" / "monitor.json"),
            "--persona-name",
            "study-ferroptosis-stage",
        ],
    )
    assert res_fin.exit_code != 0
    assert "--finalize is offline" in Text.from_ansi(res_fin.output).plain


@pytest.mark.parametrize(
    "check", ["monitor", "freeze", "models", "settle", "unknown_status", "settle_timeout"],
)
def test_pipeline_run_final_qc_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, check: str,
) -> None:
    pkg = _make_package(tmp_path)
    case_in = tmp_path / "case_input.json"
    case_in.write_text("{}", encoding="utf-8")
    out = tmp_path / "run"
    log = out / "extract" / "log"
    polling = []
    settle_reads = []
    child = "00000000-0000-0000-0000-000000000023"

    class Client(_FakeKosmosStageClient):
        def send_chat_message(self, **kwargs):
            return {**super().send_chat_message(**kwargs), "status": "pending"}

        def get_tasks(self, **kwargs):
            assert str(kwargs["project_id"]) == self.project_id
            return [{"id": "worker", "status": "success", "project_id": self.project_id}]

        def list_sessions(self, **kwargs):
            assert str(kwargs["project_id"]) == self.project_id
            return [{"id": child, "status": "completed", "project_id": self.project_id}]

        def get_session(self, session_id):
            if str(session_id) == child:
                return {"session_id": child, "project_id": self.project_id}
            receipt = log / "monitor.json"
            if receipt.exists():
                state = read_monitor_state(receipt)
                settle = state.get("handoff_settle", {})
                if settle.get("at_validation") and "after_poll" not in settle:
                    settle_reads.append(str(session_id))
                    if check == "settle_timeout":
                        signal.raise_signal(signal.SIGALRM)
                    self.cost_usd = 2.50
            return [{
                **super().get_session(session_id),
                **({"status": "completed"} if check != "unknown_status" else {}),
            }]

        def get_job_event_usage(self, execution_id, execution_type):
            usage = super().get_job_event_usage(execution_id, execution_type)
            if str(execution_id) != self.session_id:
                return None
            usage.executions[0]["by_model"] = [
                {"model": "model-a", "cost_usd": self.cost_usd,
                 "input_token_count": 12, "completion_token_count": 3},
                {"model": "model-b"},
            ]
            return usage

        def search_data_storage(self, **kwargs):
            polling.append(read_monitor_state(log / "monitor.json"))
            return super().search_data_storage(**kwargs)

    client = Client(entries=_stage1_entries())
    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", lambda **kw: KosmosAgentUnderTest(
        client, **{**kw, "poll_interval_s": 0, "usage_post_timeout_s": 0,
                   "idle_handoff_settle_s": 0},
    ))
    result = CliRunner().invoke(app, [
        "pipeline", "run", str(pkg), "--output-dir", str(out), "--stage", "extract",
        "--default-executor", "kosmos", "--allow-paid-api", "--observation-timeout-s", "60",
        "--handoff-source", "stage_handoff.json", "--harvest-mode", "slim",
        "--param", "CASE_ID=p1", "--input", f"case_input.json={case_in}",
    ])
    assert result.exit_code == 0, (result.output, result.exception)
    state = read_monitor_state(log / "monitor.json")
    stage = json.loads((log / "stage_run.json").read_text())
    if check == "monitor":
        for snapshot in (polling[0], state):
            assert snapshot["updated_utc"]
            assert snapshot["elapsed_s"] >= snapshot["monitor_elapsed_s"] >= 0
            assert snapshot["n_messages"] == 1
            assert snapshot["project_task_statuses"] == {"worker": "success"}
            assert snapshot["child_session_statuses"] == {child: "completed"}
        assert polling[0]["finished_at"] is None and not polling[0]["handoff_complete"]
        assert state["finished_at"] and state["handoff_complete"] and state["final"]
    elif check == "freeze":
        pipeline = json.loads((out / "pipeline_run.json").read_text())
        frozen = state["frozen_handoff"]
        assert frozen["frozen"]
        assert frozen["freeze_dir"] == pipeline["frozen_handoffs"]["extract"]
        assert frozen["handoff_sha256"] == sha256_file(Path(frozen["handoff_path"]))
    elif check == "models":
        a, b = stage["usage"]["by_model"]
        assert a["tokens"]["total"] == 15
        assert a["model"] == "model-a" and a["cost"]["amount"] == 2.50
        assert b["model"] == "model-b" and b["cost"]["kind"] == "unknown"
    else:
        settle = state["handoff_settle"]
        assert settle["at_validation"]["spend"]["posted_total_usd"] == 1.25
        expected = "completed" if check == "settle" else None
        assert settle["after_poll"]["edison_status"] == expected
        timed_out = check == "settle_timeout"
        assert settle["after_poll"]["outcome"] == ("timed_out" if timed_out else "polled")
        assert settle["after_poll"]["usage_refreshed"] is not timed_out
        assert settle["after_poll"]["spend"]["posted_total_usd"] == (1.25 if timed_out else 2.50)
        assert settle_reads == [client.session_id]
        assert stage["provenance"]["edison_status_at_exit"] == expected
        assert stage["provenance"]["edison_dispatch_status"] == "pending"
        assert len(client.messages) == 1


def test_handoff_validated_stage_run_status_provenance_and_cli_harvest_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Completed handoff_validated runs report stopped_on_handoff and wire --harvest-mode."""
    pkg = _make_package(tmp_path)
    case_in = tmp_path / "case_input.json"
    case_in.write_text('{"case_id": "p1"}\n', encoding="utf-8")
    seen_kwargs: list[dict[str, Any]] = []

    class _PendingStageClient(_FakeKosmosStageClient):
        def send_chat_message(self, *args: Any, **kwargs: Any) -> Any:
            resp = dict(super().send_chat_message(*args, **kwargs))
            resp["status"] = "pending"
            return resp

    def fake_from_env(**kw: Any) -> KosmosAgentUnderTest:
        seen_kwargs.append(dict(kw))
        return KosmosAgentUnderTest(
            _PendingStageClient(entries=_stage1_entries()),
            timeout_s=60.0,
            harvest_mode=kw.get("harvest_mode") or "full",
            complete_log_dir=kw.get("complete_log_dir"),
            required_handoff=kw.get("required_handoff"),
            usage_post_timeout_s=0,
            poll_interval_s=0,
        )

    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", staticmethod(fake_from_env))
    runner = CliRunner()
    out_dir = tmp_path / "stage_out"
    res = runner.invoke(
        app,
        [
            "pipeline",
            "run-stage",
            str(pkg),
            "extract",
            "--output-dir",
            str(out_dir),
            "--executor",
            "kosmos",
            "--allow-paid-api",
            "--observation-timeout-s",
            "60",
            "--handoff-source",
            "stage_handoff.json",
            "--harvest-mode",
            "slim",
            "--param",
            "CASE_ID=p1",
            "--input",
            f"case_input.json={case_in}",
        ],
    )
    assert res.exit_code == 0, res.output
    assert seen_kwargs[-1]["harvest_mode"] == "slim"

    stage_run_path = out_dir / "extract" / "log" / "stage_run.json"
    stage_run = json.loads(stage_run_path.read_text(encoding="utf-8"))
    assert stage_run["status"] == "completed"
    prov = stage_run["provenance"]
    assert prov["handoff_validated"] is True
    assert prov["edison_status"] == "stopped_on_handoff"
    assert prov["edison_dispatch_status"] == "pending"
    assert prov["edison_status_at_exit"] is None

    res_fin = runner.invoke(
        app,
        [
            "pipeline",
            "run-stage",
            str(pkg),
            "extract",
            "--output-dir",
            str(out_dir),
            "--finalize",
            str(out_dir / "extract" / "log" / "monitor.json"),
            "--harvest-mode",
            "slim",
        ],
    )
    assert res_fin.exit_code != 0
    assert "--finalize is offline" in Text.from_ansi(res_fin.output).plain

