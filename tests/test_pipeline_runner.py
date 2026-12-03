"""Offline tests for pipeline stage runner, Python stages, and Kosmos dev provenance."""

from __future__ import annotations

import hashlib
import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.integrations.kosmos import ARIES_JOB_NAME, KosmosAgentUnderTest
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
    monkeypatch.setenv("KESTREL_KOSMOS_DEPLOYMENT_SUFFIX", "aai-42")
    monkeypatch.setenv("KESTREL_EDISON_STAGE", "dev")
    monkeypatch.setenv("KESTREL_EDISON_SERVICE_URI", "https://dev-aai-42.example.org/")
    monkeypatch.setenv("KESTREL_KOSMOS_DEPLOYMENT_REVISION", "abc1234")
    monkeypatch.setenv("KESTREL_KOSMOS_BRANCH", "feat/fast-splices")
    monkeypatch.delenv("KESTREL_KOSMOS_JOB_NAME", raising=False)
    monkeypatch.delenv("KESTREL_KOSMOS_PERSONA_ID", raising=False)

    aut = KosmosAgentUnderTest.from_env(usd_cap=2.0, timeout_s=60.0)
    assert aut.job_name == "job-futurehouse-aries-aai-42"
    assert aut.persona_name == "kestrel-kosmos-aai-42"
    assert aut.api_stage == "dev"
    assert aut.service_uri == "https://dev-aai-42.example.org"
    assert aut.deployment_revision == "abc1234"
    assert aut.branch == "feat/fast-splices"
    assert captured == [{"stage": "DEV", "service_uri": "https://dev-aai-42.example.org"}]

    prov = aut.deployment_provenance()
    assert prov["job_name"] == "job-futurehouse-aries-aai-42"
    assert prov["deployment_suffix"] == "aai-42"
    assert prov["deployment_revision"] == "abc1234"
    assert prov["branch"] == "feat/fast-splices"
    assert prov["configured_system_arm"] is True
    assert "super-secret-token-xyz" not in json.dumps(prov)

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

    # 3. Kosmos AgentIncomplete (budget cap tripped) -> incomplete, downstream not_run
    fake_over = _FakeKosmosStageClient(entries=_stage1_entries(), cost_usd=9.50, emit_entries=False)
    run_over = run_pipeline(
        pkg,
        output_dir=tmp_path / "r_over",
        executors={
            "extract": lambda _st, log_dir, hspec: KosmosAgentUnderTest(
                fake_over,
                complete_log_dir=log_dir,
                required_handoff=hspec,
                usd_cap=1.0,
                timeout_s=10.0,
                poll_interval_s=0,
                usage_post_timeout_s=0,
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
                usd_cap=5.0,
                timeout_s=30.0,
                poll_interval_s=0,
                usage_post_timeout_s=0,
                sleep=lambda _s: None,
            ),
            "transform": lambda _st, log_dir, hspec: KosmosAgentUnderTest(
                fake_s2,
                complete_log_dir=log_dir,
                required_handoff=hspec,
                usd_cap=5.0,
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

    # Refuses live Kosmos without --allow-paid-api
    blocked = runner.invoke(
        app,
        [
            "pipeline",
            "run-stage",
            str(pkg),
            "extract",
            "--output-dir",
            str(tmp_path / "cli_blocked"),
            "--executor",
            "kosmos",
            "--param",
            "CASE_ID=cli-01",
            "--input",
            f"case_input.json={case_in}",
        ],
    )
    assert blocked.exit_code == 1
    assert "--allow-paid-api" in blocked.output
