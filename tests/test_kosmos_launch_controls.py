"""Focused CLI regressions for Kosmos launch controls, explicit stop reporting, and reattachment.

All tests use fake Edison clients only (no network, no edison_client, no paid calls).
"""

from __future__ import annotations

import json
import signal
import sys
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from rich.text import Text
from typer.testing import CliRunner

from kestrel.cli import app
from kestrel.execution.attachments import upload_attachments
from kestrel.execution.runner import AgentIncomplete
from kestrel.integrations.kosmos import KosmosAgentUnderTest
from kestrel.integrations.kosmos_monitor import MONITOR_STATE_NAME, KosmosMonitor
from kestrel.models import TaskInput
from tests.test_kosmos_logs import CHILD, EXTRA, PROJECT, SESSION, DumpNS, FakeKosmos
from tests.test_pipeline_runner import _FakeKosmosStageClient, _make_package, _stage1_entries


class _Clock:
    def __init__(self, start: datetime | None = None):
        self.t = start or datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t = self.t + timedelta(seconds=float(seconds or 0) or 1.0)


def _write_probe_artifact(tmp_path: Path, *, handoff: bool = False) -> Path:
    fixture = Path(__file__).parent / "fixtures" / "kosmos_probe" / "artifact.json"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    if handoff:
        data.setdefault("extra", {}).update(
            {
                "handoff_file": "stage_handoff.json",
                "freeze_files": ["stage_handoff.json", "stage1_out.json"],
                "stage_id": "extract",
            }
        )
    art = tmp_path / "artifact.json"
    art.write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "probe.json").write_bytes(fixture.with_name("probe.json").read_bytes())
    return art


def test_pipeline_launch_requires_paid_auth_not_unverified_caps(tmp_path, monkeypatch):
    pkg = _make_package(tmp_path)
    case_in = tmp_path / "case_input.json"
    case_in.write_text('{"case_id": "c1"}\n', encoding="utf-8")
    runner = CliRunner()
    base = [
        "pipeline", "run-stage", str(pkg), "extract",
        "--output-dir", str(tmp_path / "out"),
        "--executor", "kosmos",
        "--param", "CASE_ID=c1",
        "--input", f"case_input.json={case_in}",
        "--handoff-source", "stage_handoff.json",
    ]

    # 1. Missing --allow-paid-api fails closed before constructing any client.
    monkeypatch.setattr(
        KosmosAgentUnderTest, "from_env",
        lambda **kw: pytest.fail("unauthorized launch constructed an Edison client"),
    )
    denied = runner.invoke(app, base)
    assert denied.exit_code == 1
    assert "--allow-paid-api" in denied.output

    # 2. Removed misleading flags (--max-usd, --max-wall-s) are rejected before connecting.
    for removed in (["--max-usd", "5"], ["--max-wall-s", "60"]):
        rejected = runner.invoke(app, [*base, "--allow-paid-api", *removed])
        assert rejected.exit_code == 2

    # 3. --allow-paid-api alone (without --max-usd / --max-wall-s) launches and validates handoff.
    fake = _FakeKosmosStageClient(entries=_stage1_entries(), cost_usd=0.25)
    monkeypatch.setattr(
        KosmosAgentUnderTest, "from_env",
        lambda **kw: KosmosAgentUnderTest(fake, poll_interval_s=0, usage_post_timeout_s=0, **kw),
    )
    ok = runner.invoke(app, [*base, "--allow-paid-api", "--observation-timeout-s", "30"])
    assert ok.exit_code == 0, ok.output
    assert len(fake.send_kwargs) == 1
    # Local observation timeout must not be forwarded as an Edison runtime limit.
    assert "timeout" not in fake.send_kwargs[0]
    receipt = json.loads((tmp_path / "out" / "extract" / "log" / MONITOR_STATE_NAME).read_text())
    assert receipt["observation_timeout_s"] == 30.0
    assert "max_usd" not in receipt and "max_wall_s" not in receipt


def test_local_observation_timeout_detaches_without_stopping_edison(tmp_path, monkeypatch):
    pkg = _make_package(tmp_path)
    case_in = tmp_path / "case_input.json"
    case_in.write_text('{"case_id": "c1"}\n', encoding="utf-8")
    class RecordingStageClient(_FakeKosmosStageClient):
        def __init__(self, **kw):
            super().__init__(**kw)
            self.interrupts: list[str] = []
            self.cancels: list[str] = []

        def interrupt_chat_session(self, session_id=None):
            self.interrupts.append(str(session_id))
            return {"status": "interrupted"}

        def cancel_task(self, task_id=None):
            self.cancels.append(str(task_id))
            return True

    fake = RecordingStageClient(entries={}, cost_usd=9.50, emit_entries=False)
    now = 0.0

    def advance(seconds: float) -> None:
        nonlocal now
        now += seconds or 1.0

    monkeypatch.setattr(
        KosmosAgentUnderTest, "from_env",
        lambda **kw: KosmosAgentUnderTest(
            fake, monotonic=lambda: now, sleep=advance, usage_post_timeout_s=0, **kw,
        ),
    )
    res = CliRunner().invoke(app, [
        "pipeline", "run-stage", str(pkg), "extract",
        "--output-dir", str(tmp_path / "timeout_run"),
        "--executor", "kosmos", "--allow-paid-api",
        "--observation-timeout-s", "2",
        "--param", "CASE_ID=c1",
        "--input", f"case_input.json={case_in}",
        "--handoff-source", "stage_handoff.json",
    ])
    assert res.exit_code == 1
    assert fake.interrupts == []
    assert fake.cancels == []
    state = json.loads(
        (tmp_path / "timeout_run" / "extract" / "log" / MONITOR_STATE_NAME).read_text()
    )
    assert state["final"] is True
    assert state["monitor_status"] == "incomplete"
    assert state["observation_exit_reason"] == "observation_timeout"
    assert state["stop_requested"] is False
    assert state["stop_confirmed"] is False


@pytest.mark.parametrize("case", ["denied", "passive", "cancel", "permission", "gate", "launch"])
def test_pipeline_probe(tmp_path, monkeypatch, case):
    class ProbeClient(FakeKosmos):
        def send_chat_message(self, *args, **kwargs):
            sent = super().send_chat_message(*args, **kwargs)
            if case == "launch":
                raise PermissionError("cannot dispatch")
            return sent

        def get_conversation(self, session_id, limit=50):
            if case not in {"passive", "gate"}:
                return super().get_conversation(session_id, limit)
            text = "PermissionError: cannot create worker" if case == "gate" else "Waiting"
            return {"messages": [
                {"role": "assistant", "tool_calls": [{
                    "id": "gate", "name": "send_message",
                    "arguments": {"channel": "app", "wait": True, "display_text": text},
                }]},
                {"role": "tool", "tool_call_id": "gate", "content": "Message sent."},
            ]}

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            return [] if offset else [{"id": CHILD, "status": "in progress"}]

        def cancel_task(self, task_id=None):
            self.cancels.append(str(task_id))
            if case == "permission":
                raise PermissionError("cannot cancel")
            self._task_status = ["cancelled"]
            return True

    fake = ProbeClient()

    def make_agent(**kwargs):
        assert case != "denied", "constructed an unauthorized client"
        assert kwargs["api_stage"] == "dev"
        assert kwargs["job_name"] == "fake-job"
        return KosmosAgentUnderTest(
            fake, monotonic=count(step=0.1).__next__, poll_interval_s=0, **kwargs,
        )

    monkeypatch.setattr(KosmosAgentUnderTest, "from_env", make_agent)
    prompt = tmp_path / "probe.txt"
    prompt.write_text("Start a toy worker.", encoding="utf-8")
    log = tmp_path / "probe"
    args = [
        "pipeline", "probe", str(prompt), "--api-stage", "dev", "--job-name", "fake-job",
        "--complete-log-dir", str(log), "--observation-timeout-s", "1",
    ]
    if case != "denied":
        args.append("--allow-paid-api")
    if case != "passive":
        args.append("--cancel-on-first-child")
    runner = CliRunner()
    result = runner.invoke(app, args)
    assert result.exit_code == (0 if case == "cancel" else 1), result.output
    if case == "denied":
        assert fake.sends == 0 and not log.exists()
        return
    assert fake.sends == 1 and fake.last_message.startswith("Start a toy worker.")
    cancelled = case in {"cancel", "permission"}
    assert fake.interrupts == ([SESSION] if cancelled else [])
    assert fake.cancels == ([CHILD] if cancelled else [])
    receipt = json.loads(result.stdout.splitlines()[-1])
    assert receipt["outcome"] == {
        "passive": "observation_timeout",
        "cancel": "max_children",
        "permission": "permission_error",
        "gate": "permission_error",
        "launch": "permission_error",
    }[case]
    if case == "launch":
        assert receipt["posted_usd"] is None and receipt["monitor_path"] is None
        assert json.loads((log / "launch.json").read_text())["dispatch_attempted"] is True
    else:
        state = json.loads((log / MONITOR_STATE_NAME).read_text())
        assert state["final"] is True
        assert receipt["posted_usd"] == pytest.approx(0.3)
        assert receipt["posted_usd"] == state["spend"]["posted_total_usd"]
        assert receipt["stop_requested"] is cancelled and receipt["stop_confirmed"] is False
    assert runner.invoke(app, args).exit_code == 1
    assert fake.sends == 1 and len(fake.cancels) == int(cancelled)


def test_standalone_receipt_updates_when_children_and_spend_change(tmp_path, monkeypatch):
    from kestrel.integrations import kosmos

    clock = _Clock()
    receipt = tmp_path / MONITOR_STATE_NAME
    observed = []

    class FakeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.now()

    class GrowingClient(FakeKosmos):
        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset:
                return []
            rows = [{"id": CHILD, "status": "in progress"}]
            if observed:
                rows.append({"id": EXTRA, "status": "in progress"})
            return rows

        def get_job_event_usage(self, execution_id, execution_type):
            usage = super().get_job_event_usage(execution_id, execution_type)
            usage.cost_usd = 0.1 + 0.1 * len(observed)
            usage.executions[0].cost_usd = usage.cost_usd
            return usage

    def on_sleep(seconds):
        observed.append(json.loads(receipt.read_text()))
        clock.sleep(seconds)

    monkeypatch.setattr(kosmos, "datetime", FakeDateTime)
    start = clock.now()
    aut = KosmosAgentUnderTest(
        GrowingClient(), complete_log_dir=tmp_path, timeout_s=2, poll_interval_s=1,
        sleep=on_sleep, monotonic=lambda: (clock.now() - start).total_seconds(),
        usage_post_timeout_s=0,
    )
    with pytest.raises(AgentIncomplete, match="remote turn not stopped"):
        aut.run(TaskInput(task_id="progress", prompt="Check progress."))
    before, after = observed
    assert len(before["project_child_ids"]) < len(after["project_child_ids"])
    assert before["spend"]["posted_total_usd"] < after["spend"]["posted_total_usd"]
    assert before["updated_utc"] < after["updated_utc"]
    assert json.loads(receipt.read_text())["final"] is True


def test_upload_progress_respects_stderr_and_restores_sdk_after_error(
    tmp_path, monkeypatch, capsys,
):
    sdk = ModuleType("edison_client.clients.data_storage_methods")
    monkeypatch.setitem(sys.modules, sdk.__name__, sdk)

    def progress(*, disable=False):
        if disable is not True:
            print("Uploading", file=sys.stderr)

    def store_file_content(*, name, file_path, project_id):
        sdk.tqdm()
        print("upload diagnostic", file=sys.stderr)
        if name == "fail":
            raise PermissionError("upload denied")
        return {"id": "storage-id"}

    sdk.tqdm = progress
    store_file_content.__module__ = sdk.__name__
    client = SimpleNamespace(store_file_content=store_file_content)
    path = tmp_path / "input.txt"
    path.write_text("input", encoding="utf-8")
    monkeypatch.setattr(sys.stderr, "isatty", lambda: False)
    with pytest.raises(PermissionError, match="upload denied"):
        upload_attachments(client, PROJECT, [("fail", path)])
    assert capsys.readouterr().err == "upload diagnostic\n"
    assert sdk.tqdm is progress
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    assert upload_attachments(client, PROJECT, [("input", path)]) == [
        {"name": "input", "bytes": 5, "data_storage_id": "storage-id"},
    ]
    assert capsys.readouterr().err == "Uploading\nupload diagnostic\n"


def test_explicit_sigterm_stop_separates_parent_interrupt_from_worker_cancellation(
    tmp_path, monkeypatch,
):
    class TwoWorkers(FakeKosmos):
        def __init__(self):
            super().__init__()
            self.worker_statuses = {CHILD: "in progress", EXTRA: "in progress"}
            self.signalled = False

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset:
                return []
            if not self.signalled:
                self.signalled = True
                signal.raise_signal(signal.SIGTERM)
            return [{"id": tid, "status": st} for tid, st in self.worker_statuses.items()]

        def cancel_task(self, task_id=None):
            tid = str(task_id)
            self.cancels.append(tid)
            # One worker transitions to cancelled; the other stays in progress.
            if tid == CHILD:
                self.worker_statuses[tid] = "cancelled"
            return True

        def get_task(self, task_id=None, **kwargs):
            tid = str(task_id)
            if tid in self.worker_statuses:
                return DumpNS(
                    status=self.worker_statuses[tid],
                    task_id=tid,
                    project_id=PROJECT,
                    agent_state=[],
                )
            return super().get_task(task_id=task_id, **kwargs)

    fake = TwoWorkers()
    monkeypatch.setattr(
        KosmosAgentUnderTest, "from_env",
        lambda **kw: KosmosAgentUnderTest(fake, usage_post_timeout_s=0, **kw),
    )
    art = _write_probe_artifact(tmp_path)
    dest = tmp_path / "log"
    res = CliRunner().invoke(app, [
        "run-agent", "--agent", "kosmos", "--allow-paid-api",
        "--observation-timeout-s", "5",
        "--artifact", str(art),
        "--complete-log-dir", str(dest),
        "--out", str(tmp_path / "result.json"),
    ])
    assert res.exit_code == 130
    assert fake.interrupts == [SESSION]
    assert set(fake.cancels) == {CHILD, EXTRA}

    state = json.loads((dest / MONITOR_STATE_NAME).read_text())
    assert state["stop_requested"] is True
    assert state["stop_confirmed"] is False
    outcomes = state["stop_outcomes"]
    assert outcomes["parent_interrupt"]["requested"] is True
    assert outcomes["parent_interrupt"]["response_status"] == "interrupted"
    assert outcomes["parent_interrupt"]["termination_verified"] is False
    assert set(outcomes["worker_cancellations"]["requested_ids"]) == {CHILD, EXTRA}
    assert outcomes["worker_cancellations"]["observed_terminal_ids"] == [CHILD]
    assert outcomes["worker_cancellations"]["unconfirmed_ids"] == [EXTRA]
    assert outcomes["worker_cancellations"]["outcomes"] == {
        CHILD: "cancelled", EXTRA: "in progress",
    }

    manifest = json.loads((dest / "manifest.json").read_text())
    assert manifest["stop_confirmed"] is False
    assert manifest["cancel"]["parent_interrupt"]["termination_verified"] is False
    assert manifest["cancel"]["worker_cancellations"]["observed_terminal_ids"] == [CHILD]
    assert manifest["cancel"]["worker_cancellations"]["unconfirmed_ids"] == [EXTRA]


def test_run_agent_kosmos_rejects_unverified_flags_and_preserves_batch_gate(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    art = _write_probe_artifact(tmp_path, handoff=True)
    runner = CliRunner()
    monkeypatch.setattr(
        KosmosAgentUnderTest, "from_env",
        lambda **kw: pytest.fail("rejected CLI flags should not construct an Edison client"),
    )

    # Misleading per-session Kosmos flags are rejected before launching.
    for bad in (["--max-usd", "5"], ["--max-wall-s", "60"], ["--stop-if-usage-unposted"]):
        res = runner.invoke(app, [
            "run-agent", "--agent", "kosmos", "--allow-paid-api",
            "--artifact", str(art), *bad,
        ])
        assert res.exit_code == 2, res.output

    # Paid --require-handoff still requires positive --max-batch-usd (additional-launch gate),
    # without requiring --max-usd or --max-wall-s.
    missing_batch = runner.invoke(app, [
        "run-agent", "--agent", "kosmos", "--allow-paid-api",
        "--require-handoff", "--artifact", str(art),
    ])
    assert missing_batch.exit_code == 2
    assert "--max-batch-usd" in Text.from_ansi(missing_batch.output).plain

    # With --max-batch-usd (and no --max-usd / --max-wall-s), batch gate stops replicate 2.
    fake = _FakeKosmosStageClient(entries=_stage1_entries(), cost_usd=1.5)
    monkeypatch.setattr(
        KosmosAgentUnderTest, "from_env",
        lambda **kw: KosmosAgentUnderTest(
            fake, poll_interval_s=0, usage_post_timeout_s=0, timeout_s=5, **kw
        ),
    )
    res = runner.invoke(app, [
        "run-agent", "--agent", "kosmos", "--allow-paid-api",
        "--require-handoff", "--repeats", "2", "--max-batch-usd", "1.0",
        "--out-dir", str(tmp_path / "batch_out"),
        "--artifact", str(art),
    ])
    assert res.exit_code == 1, res.output  # 1/2 validated handoffs because batch gate stopped r02
    assert len(fake.send_kwargs) == 1
    assert "timeout" not in fake.send_kwargs[0]
    batch = json.loads((tmp_path / "batch_out" / "batch.json").read_text())
    assert batch["stopped_reason"] == "max_batch_usd"


def test_kosmos_monitor_is_passive_rejects_removed_flags_and_reads_legacy_receipts(
    tmp_path, monkeypatch,
):
    runner = CliRunner()
    dest = tmp_path / "legacy"
    dest.mkdir()
    state_path = dest / MONITOR_STATE_NAME
    # Legacy receipt carries old max_usd/max_wall_s, stop_confirmed=True, and prior attempts.
    state_path.write_text(json.dumps({
        "schema_version": "kestrel.kosmos_monitor/v1",
        "session_id": SESSION,
        "project_id": PROJECT,
        "persona_id": "persona-1",
        "complete_log_dir": str(dest),
        "max_usd": 0.001,
        "max_wall_s": 1,
        "posted_spend_threshold_usd": 0.001,
        "wall_started_at": (
            datetime(2026, 12, 7, 12, 0, tzinfo=UTC) - timedelta(days=1)
        ).isoformat(),
        "stop_requested": True,
        "stop_confirmed": True,
        "stop_reason": "budget_cap",
        "cancel_attempts": [
            {"id": SESSION, "op": "chat_interrupt", "status": 200, "status_after": "interrupted"},
            {"id": CHILD, "op": "cancel_task", "status_after": "cancelled"},
        ],
    }))

    # Removed misleading flags are rejected before connecting.
    monkeypatch.setattr(
        KosmosMonitor, "from_env",
        lambda **kw: pytest.fail("monitor should reject removed flags before connecting"),
    )
    for removed in (
        ["--max-usd", "5"],
        ["--posted-spend-threshold-usd", "5"],
        ["--max-wall-s", "10"],
    ):
        bad = runner.invoke(app, [
            "kosmos", "monitor", "--allow-paid-api", "--state", str(state_path), *removed,
        ])
        assert bad.exit_code == 2

    # Passive reattachment works without thresholds, ignores legacy caps, never stops Edison,
    # forces stop_confirmed=False, and preserves separated stop_outcomes from historical attempts.
    fake = FakeKosmos()
    clock = _Clock()

    def detach_on_first_sleep(seconds: float) -> None:
        clock.sleep(seconds)
        raise KeyboardInterrupt

    monkeypatch.setattr(
        KosmosMonitor, "from_env",
        lambda **kw: KosmosMonitor(fake, sleep=detach_on_first_sleep, now=clock.now, **kw),
    )
    monkeypatch.chdir(tmp_path)
    ok = runner.invoke(app, [
        "kosmos", "monitor", "--allow-paid-api", "--state", str(state_path),
    ])
    assert ok.exit_code == 0, ok.output
    assert not (fake.interrupts or fake.cancels or fake.sends)
    saved = json.loads(state_path.read_text())
    assert saved["observation_exit_reason"] == "local_detach"
    assert saved["observation_timeout_s"] is None
    assert saved["stop_confirmed"] is False
    assert saved["stop_requested"] is True
    assert saved["stop_outcomes"]["parent_interrupt"]["termination_verified"] is False
    assert saved["stop_outcomes"]["worker_cancellations"]["observed_terminal_ids"] == [CHILD]
