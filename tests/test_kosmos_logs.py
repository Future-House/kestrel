"""Offline Kosmos harvest + chat AUT. Fake client only; no edison_client, no network."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from kestrel.execution.runner import run_artifact
from kestrel.integrations.kosmos import KosmosAgentUnderTest, kosmos_test_artifact
from kestrel.integrations.kosmos_logs import harvest_kosmos_session, usage_has_posted
from kestrel.models import AgentRunStatus, GradeStatus
from kestrel.models.usage import CostAmount, CostKind, UsageSnapshot, UsageSource
from kestrel.mutations import resolve_agent
from kestrel.usage.watch import BudgetThresholds, WatchStatus, evaluate_budget

SESSION = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
CHILD = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
MISSING = "cccccccc-cccc-cccc-cccc-cccccccccccc"
PROJECT = "dddddddd-dddd-dddd-dddd-dddddddddddd"
EXTRA = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
FILE_ID = "ffffffff-ffff-ffff-ffff-ffffffffffff"
FOREIGN = "12121212-1212-1212-1212-121212121212"


class DumpNS(SimpleNamespace):
    def model_dump(self, mode="json"):
        return {k: v for k, v in self.__dict__.items() if not k.startswith("_")}


class Http404(Exception):
    def __init__(self, status_code=404, text="not found"):
        super().__init__(f"Error fetching: {status_code} - {text}")
        self.response = SimpleNamespace(status_code=status_code, text=text)
        self.status_code = status_code


def _usage(*, children=True):
    rows = [
        DumpNS(
            execution_id=SESSION,
            execution_type="session",
            agent="aries",
            cost_usd=0.1,
            input_token_count=10,
            completion_token_count=2,
            by_model=[],
        )
    ]
    if children:
        rows.append(
            DumpNS(
                execution_id=CHILD,
                execution_type="trajectory",
                agent="heron",
                cost_usd=0.2,
                input_token_count=4,
                completion_token_count=1,
                by_model=[],
            )
        )
        rows.append(
            DumpNS(
                execution_id=MISSING,
                execution_type="trajectory",
                agent="heron",
                cost_usd=0.0,
                input_token_count=0,
                completion_token_count=0,
                by_model=[],
            )
        )
    return DumpNS(
        execution_id=SESSION,
        execution_type="session",
        input_token_count=10,
        completion_token_count=2,
        cost_usd=0.1,
        subagent_input_token_count=4,
        subagent_completion_token_count=1,
        subagent_cost_usd=0.2,
        executions=rows,
    )


def _conv():
    return DumpNS(
        session_id=SESSION,
        has_more=False,
        messages=[
            {"role": "user", "content": "17*19", "tool_calls": None},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"name": "run_cell", "arguments": {"code": "print(17*19)"}}],
            },
            {"role": "tool", "name": "run_cell", "content": "323", "tool_calls": None},
            {"role": "assistant", "content": "323", "tool_calls": None},
        ],
    )


class FakeKosmos:
    def __init__(self, *, missing_child=True, extra_task=True):
        self.creates = 0
        self.sends = 0
        self.personas = 0
        self.projects = []
        self.usage_calls = []
        self.task_calls = []
        self.task_kwargs = []
        self.cancels = []
        self.search_calls = []
        self._missing_child = missing_child
        self._extra_task = extra_task
        self._task_status = ["in progress", "success"]

    def check_credentials(self):
        return None

    def create_persona(self, name, job_name):
        self.personas += 1
        return "persona-1"

    def create_project(self, name, persona_id=None, description=None, job_name=None):
        self.projects.append(name)
        return PROJECT

    def send_chat_message(self, project_id, message, **kwargs):
        self.sends += 1
        assert kwargs.get("job_name")
        return DumpNS(session_id=SESSION, status="dispatched")

    def get_session(self, session_id):
        return [
            DumpNS(
                id=SESSION,
                type_id=PROJECT,
                type="project",
                job_name="job-futurehouse-data-analysis-aries",
            )
        ]

    def get_project(self, project_id):
        return {"id": str(project_id), "name": "kestrel-kosmos-watchdog-project"}

    def get_job_event_usage(self, execution_id, execution_type):
        self.usage_calls.append((str(execution_id), str(execution_type)))
        return _usage(children=self._missing_child)

    def get_conversation(self, session_id, limit=50):
        return _conv()

    def get_chat_sandbox_claim(self, session_id):
        return DumpNS(session_id=str(session_id), claim_name="sandbox-1")

    def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
        assert project_id is not None
        if offset:
            return []
        rows = [{"id": CHILD, "status": "success"}]
        if self._extra_task:
            rows.append({"id": EXTRA, "status": "success"})
        return rows[:limit]

    def list_discoveries_for_project(self, project_id):
        return []

    def search_data_storage(self, criteria=None, limit=10, offset=0, **kwargs):
        self.search_calls.append({"criteria": criteria, "offset": offset, "limit": limit})
        if offset:
            return []
        assert criteria and criteria[0]["field"] == "project_id"
        assert criteria[0]["operator"] == "equals"
        return [
            {
                "data_storage": {
                    "id": FILE_ID,
                    "name": "notebook_preview.py",
                    "content": "SECRET_BODY_SHOULD_NOT_BE_IN_INDEX",
                },
                "score": 1.0,
            }
        ]

    def get_data_storage_entry(self, data_storage_id, **kwargs):
        return DumpNS(
            data_storage=DumpNS(id=str(data_storage_id), name="notebook_preview.py"),
            content="print(17*19)",
        )

    def get_task(self, task_id=None, **kwargs):
        self.task_calls.append(str(task_id))
        self.task_kwargs.append(dict(kwargs))
        tid = str(task_id)
        if tid in (SESSION, MISSING):
            raise Http404()
        status = self._task_status.pop(0) if self._task_status else "success"
        history = bool(kwargs.get("history"))
        state = [{"step": 1}, {"step": 2}] if history else [{"step": 1}]
        return DumpNS(
            status=status,
            task_id=tid,
            job_name="job-futurehouse-data-analysis-heron",
            task_summary="323",
            answer=None,
            formatted_answer=None,
            project_id=PROJECT,
            session_id=None,
            agent_state=state,
        )

    def list_files(self, trajectory_id):
        return {"entries": [{"name": "notebook_preview.py", "id": "file-1"}]}

    def cancel_task(self, task_id=None):
        self.cancels.append(str(task_id))
        return True


def _agent(fake, tmp_path: Path, **kw):
    kw.setdefault("timeout_s", 30)
    kw.setdefault("poll_interval_s", 0)
    kw.setdefault("min_runtime_s", 0)
    kw.setdefault("min_stable_polls", 1)
    kw.setdefault("usage_post_timeout_s", 0)
    kw.setdefault("cancel_while_usage_unposted", False)
    return KosmosAgentUnderTest(fake, sleep=lambda _s: None, **kw)


def test_harvest_writes_files_and_records_404(tmp_path):
    dest = tmp_path / "h"
    fake = FakeKosmos()
    man = harvest_kosmos_session(
        fake,
        dest,
        session_id=SESSION,
        project_id=PROJECT,
        job_name="job-futurehouse-data-analysis-aries",
        run_id="run1",
        history_sample_n=1,
    )
    assert (dest / "session.json").is_file()
    assert (dest / "project.json").is_file()
    assert (dest / "usage_session.json").is_file()
    assert (dest / "conversation.json").is_file()
    assert (dest / f"trajectories/{CHILD}.json").is_file()
    assert (dest / f"trajectories/{CHILD}.history.json").is_file()
    assert (dest / f"trajectories/{EXTRA}.json").is_file()
    assert not (dest / f"trajectories/{MISSING}.json").exists()
    assert (dest / f"files/{CHILD}.json").is_file()
    assert (dest / "files/project_search.json").is_file()
    assert (dest / f"files/project_entries/{FILE_ID}.json").is_file()
    index = (dest / "files/project_search.json").read_text()
    assert "SECRET_BODY_SHOULD_NOT_BE_IN_INDEX" not in index
    assert FILE_ID in index
    body = (dest / f"files/project_entries/{FILE_ID}.json").read_text()
    assert "print(17*19)" in body
    assert man["n_messages"] == 4
    assert man["n_executions"] == 3
    assert man["n_trajectories_fetched"] == 2
    assert EXTRA in man["project_task_ids"]
    assert EXTRA in man["union_task_ids"]
    assert EXTRA not in man["child_execution_ids"]
    assert man.get("foreign_execution_ids") == []
    assert man["n_project_search_hits"] == 1
    assert man["n_project_entry_bodies"] == 1
    assert man["n_trajectories_history"] == 1
    assert man["tool_name_counts"]["run_cell"] == 2
    assert "notebook_preview.py" in man["file_name_prefixes"]
    assert man["cost_usd"]["requested"] == 0.1
    assert man["cost_usd"]["subagent"] == 0.2
    assert any(e["id"] == MISSING and e["status"] == 404 for e in man["errors"])
    assert any(e["id"] == SESSION and e["op"] == "get_task" for e in man["errors"])
    last_state = [kw for kw in fake.task_kwargs if kw.get("verbose") and not kw.get("history")]
    assert last_state
    raw = (dest / "conversation.json").read_text()
    assert "print(17*19)" in raw


def test_harvest_skips_foreign_project_usage_children(tmp_path):
    class MixedTree(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            usage = _usage(children=True)
            usage.executions.append(
                DumpNS(
                    execution_id=FOREIGN,
                    execution_type="trajectory",
                    agent="heron",
                    cost_usd=0.01,
                    input_token_count=1,
                    completion_token_count=1,
                    by_model=[],
                )
            )
            return usage

        def get_task(self, task_id=None, **kwargs):
            tid = str(task_id)
            if tid == FOREIGN:
                self.task_calls.append(tid)
                self.task_kwargs.append(dict(kwargs))
                return DumpNS(
                    status="success",
                    task_id=tid,
                    job_name="job-futurehouse-data-analysis-heron",
                    project_id="99999999-9999-9999-9999-999999999999",
                    agent_state=[],
                )
            return super().get_task(task_id=task_id, **kwargs)

    dest = tmp_path / "foreign"
    man = harvest_kosmos_session(
        MixedTree(), dest, session_id=SESSION, project_id=PROJECT, run_id="foreign"
    )
    assert not (dest / f"trajectories/{FOREIGN}.json").exists()
    assert FOREIGN in man["foreign_execution_ids"]
    assert FOREIGN not in man["child_execution_ids"]
    assert FOREIGN not in man["union_task_ids"]
    assert CHILD in man["child_execution_ids"]


def test_get_project_raw_fallback(tmp_path):
    class NoSyncGetProject(FakeKosmos):
        get_project = None

        def get_client(self):
            class Http:
                def get(self, path, params=None):
                    assert str(path).endswith(PROJECT)
                    return DumpNS(
                        status_code=200,
                        json=lambda: {"id": PROJECT, "name": "via-raw"},
                    )

            return Http()

    dest = tmp_path / "p"
    harvest_kosmos_session(
        NoSyncGetProject(), dest, session_id=SESSION, project_id=PROJECT, run_id="p"
    )
    assert (dest / "project.json").is_file()
    assert "via-raw" in (dest / "project.json").read_text()


def test_usage_has_posted_ignores_mid_run_zeros():
    zeros = DumpNS(cost_usd=0.0, subagent_cost_usd=0.0, executions=[])
    assert usage_has_posted(zeros) is False
    posted = _usage(children=False)
    assert usage_has_posted(posted) is True
    kids = DumpNS(cost_usd=0.0, subagent_cost_usd=0.0, executions=[{}, {}])
    assert usage_has_posted(kids) is True


def test_runner_calls_complete_log_and_does_not_sum_children(tmp_path):
    fake = FakeKosmos()
    dest_root = tmp_path / "data" / "kosmos_logs"
    agent = _agent(fake, tmp_path, complete_log_dir=None)
    run = run_artifact(
        kosmos_test_artifact(),
        agent,
        complete_log_root=dest_root,
        run_id="live1",
        budget=BudgetThresholds(max_usd=5.0),
    )
    assert fake.sends == 1
    assert fake.personas == 1
    assert len(fake.projects) == 1
    assert run.status in {AgentRunStatus.COMPLETE, AgentRunStatus.INCOMPLETE}
    log_dir = dest_root / "live1"
    assert (log_dir / "manifest.json").is_file()
    assert (log_dir / "conversation.json").is_file()
    assert run.usage is not None
    assert run.usage.tokens.input == 10
    assert run.usage.child_tokens.input == 4
    assert run.usage.cost.amount == 0.1
    assert run.usage.child_cost.amount == 0.2
    from kestrel.usage import combine_parent_and_child

    assert combine_parent_and_child(run.usage) is None
    assert run.usage.extra.get("kosmos_log_dir") == str(log_dir)
    resp = run.results[0].response
    assert resp is not None
    assert resp.metadata.get("session_id") == SESSION
    assert resp.metadata.get("n_executions") == 3
    assert "agent_state" not in resp.metadata
    assert resp.trace is not None
    assert resp.trace.get("kind") == "kosmos_complete_log_index"
    assert "agent_state" not in (resp.trace or {})
    assert fake.usage_calls[0][0] == SESSION
    UUID(fake.usage_calls[0][0])
    assert fake.cancels == []


def test_echo_complete_log_hook(tmp_path):
    class LoggingEcho:
        name, version = "echo", "0"

        def run(self, task):
            from kestrel.models import AgentResponse

            return AgentResponse(answer="a")

        def complete_log(self, dest: Path) -> None:
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "touched").write_text("1")

    from kestrel.models import EvalTask, EvaluationArtifact, GenerationRecord, GraderSpec

    art = EvaluationArtifact(
        case_id="c",
        tasks=[EvalTask(prompt="Q?", grader=GraderSpec(kind="exact_match"), reference="a")],
        generation=GenerationRecord(designer="b", designer_version="1"),
    )
    run_artifact(art, LoggingEcho(), complete_log_root=tmp_path, run_id="x")
    assert (tmp_path / "x" / "touched").read_text() == "1"


def test_send_message_without_children_does_not_idle_before_timeout(tmp_path):
    class NoChild(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return _usage(children=False)

        def get_conversation(self, session_id, limit=50):
            conv = _conv()
            conv.messages.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"name": "send_message", "arguments": {"text": "confirm"}}],
                }
            )
            return conv

        def get_task(self, task_id=None, **kwargs):
            raise Http404()

    fake = NoChild()
    clock = iter([0.0, 0.0, 2.0])
    agent = _agent(
        fake, tmp_path, timeout_s=1.0, min_runtime_s=0, monotonic=lambda: next(clock, 2.0)
    )
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="s")
    assert fake.sends == 1
    assert run.status == AgentRunStatus.INCOMPLETE


def test_no_silent_resend_on_timeout(tmp_path):
    fake = FakeKosmos()
    clock = iter([0.0, 0.0, 2.0])
    agent = _agent(
        fake, tmp_path, timeout_s=1.0, min_runtime_s=10, monotonic=lambda: next(clock, 2.0)
    )
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="t")
    assert fake.sends == 1
    assert run.status == AgentRunStatus.INCOMPLETE
    assert run.results[0].status == GradeStatus.AGENT_ERROR
    assert (tmp_path / "t" / "manifest.json").is_file()


def test_budget_stops_on_child_usd_without_adding():
    snap = UsageSnapshot(
        source=UsageSource.PROVIDER_OBSERVED,
        cost=CostAmount(amount=0.1, currency="USD", kind=CostKind.PROVIDER_OBSERVED),
        child_cost=CostAmount(amount=6.0, currency="USD", kind=CostKind.PROVIDER_OBSERVED),
    )
    decision = evaluate_budget(snap, BudgetThresholds(max_usd=5.0))
    assert decision.status == WatchStatus.STOP_REQUESTED
    assert any("child_usd" in r for r in decision.reasons)


def test_resolve_agent_kosmos_needs_paid_or_client():
    with pytest.raises(RuntimeError, match="allow-paid-api"):
        resolve_agent("kosmos")
    fake = FakeKosmos()
    agent = resolve_agent("kosmos", client=fake, poll_interval_s=0, min_runtime_s=0)
    assert agent.job_name.endswith("aries")
    assert agent.max_concurrency == 1


def test_cancel_on_cap_once_then_harvest(tmp_path):
    fake = FakeKosmos()
    agent = _agent(fake, tmp_path, usd_cap=0.05, min_runtime_s=0)
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="cap")
    assert fake.sends == 1
    assert CHILD in fake.cancels
    assert SESSION not in fake.cancels
    assert fake.cancels[0] == CHILD
    assert run.results[0].response is not None
    assert run.results[0].response.metadata.get("usd_cap_reached") is True
    man = tmp_path / "cap" / "manifest.json"
    assert man.is_file()
    import json

    payload = json.loads(man.read_text())
    assert payload["cancel"]["n_attempts"] >= 1
    assert payload["cancel"]["attempts"][0]["id"] == CHILD


def test_cancel_uses_get_tasks_when_usage_has_no_children(tmp_path):
    class NoUsageKids(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return _usage(children=False)

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset:
                return []
            return [{"id": EXTRA, "status": "in progress"}]

    fake = NoUsageKids()
    agent = _agent(fake, tmp_path, usd_cap=0.05, min_runtime_s=0)
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="cap2")
    assert fake.sends == 1
    assert fake.cancels == [EXTRA]
    assert SESSION not in fake.cancels


def test_cancel_skips_usage_heron_from_other_project(tmp_path):
    class OtherProjectHeron(FakeKosmos):
        def get_task(self, task_id=None, **kwargs):
            tid = str(task_id)
            if tid == CHILD:
                self.task_calls.append(tid)
                self.task_kwargs.append(dict(kwargs))
                return DumpNS(
                    status="in progress",
                    task_id=tid,
                    job_name="job-futurehouse-data-analysis-heron",
                    project_id="99999999-9999-9999-9999-999999999999",
                    agent_state=[],
                )
            return super().get_task(task_id=task_id, **kwargs)

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset:
                return []
            return [{"id": EXTRA, "status": "in progress"}]

    fake = OtherProjectHeron()
    agent = _agent(fake, tmp_path, usd_cap=0.05, min_runtime_s=0)
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="skip-foreign")
    assert EXTRA in fake.cancels
    assert CHILD not in fake.cancels


def test_cancel_when_child_appears_uses_project_task_id(tmp_path):
    class ChildOnProject(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return _usage(children=False)

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset:
                return []
            return [{"id": EXTRA, "status": "in progress"}]

    fake = ChildOnProject()
    agent = _agent(
        fake,
        tmp_path,
        usd_cap=5.0,
        min_runtime_s=0,
        cancel_when_child_appears=True,
        cancel_while_usage_unposted=False,
    )
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="kid")
    assert fake.sends == 1
    assert EXTRA in fake.cancels
    assert SESSION not in fake.cancels
    assert run.results[0].response.metadata.get("stop_reason") == "child_trajectory"


def test_wait_until_usage_posts(tmp_path):
    class Lagged(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            if len(self.usage_calls) < 3:
                return DumpNS(
                    execution_id=SESSION,
                    execution_type="session",
                    input_token_count=0,
                    completion_token_count=0,
                    cost_usd=0.0,
                    subagent_input_token_count=0,
                    subagent_completion_token_count=0,
                    subagent_cost_usd=0.0,
                    executions=[],
                )
            return _usage(children=self._missing_child)

    fake = Lagged()
    t = {"x": 0.0}

    def mono():
        t["x"] += 0.05
        return t["x"]

    agent = _agent(
        fake,
        tmp_path,
        usage_post_timeout_s=2.0,
        min_runtime_s=0,
        monotonic=mono,
    )
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="lag")
    assert fake.sends == 1
    assert len(fake.usage_calls) >= 3
    assert run.usage is not None
    assert run.usage.cost.amount == 0.1
    assert (tmp_path / "lag" / "usage_session.json").is_file()


def test_kosmos_modules_do_not_import_edison_client():
    sys.modules.pop("edison_client", None)
    import kestrel.integrations.kosmos as kosmos
    import kestrel.integrations.kosmos_logs as logs

    assert "edison_client" not in sys.modules
    assert kosmos.KosmosAgentUnderTest is KosmosAgentUnderTest
    assert logs.harvest_kosmos_session is harvest_kosmos_session
