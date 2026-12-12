"""Offline Kosmos harvest + chat AUT. Fake client only; no edison_client, no network."""

from __future__ import annotations

import json
import sys
from hashlib import sha256
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from kestrel.execution.runner import run_artifact
from kestrel.execution.splice_freeze import HandoffSpec
from kestrel.integrations.kosmos import (
    KOSMOS_CONTINUE_ADDENDUM,
    KosmosAgentUnderTest,
    app_channel_waiting,
    kosmos_test_artifact,
)
from kestrel.integrations.kosmos_logs import (
    assistant_turn_stopped,
    harvest_kosmos_session,
    unanswered_child_dispatch,
    usage_has_posted,
)
from kestrel.models import AgentRunStatus, GradeStatus, UsageQuery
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
                agent="fixture-worker",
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
                agent="fixture-worker",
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
        self.interrupts = []
        self.search_calls = []
        self.uploads = []
        self.last_storage_ids = None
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
        self.last_message = message
        self.last_session_kw = kwargs.get("session_id")
        self.last_storage_ids = kwargs.get("data_storage_ids")
        return DumpNS(session_id=SESSION, status="dispatched")

    def store_file_content(self, name, file_path, project_id=None):
        self.uploads.append({"name": name, "path": str(file_path), "project_id": str(project_id)})
        return DumpNS(data_storage=DumpNS(id=f"ds-{len(self.uploads)}"))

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
            job_name="job-fixture-extraction",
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

    def interrupt_chat_session(self, session_id=None):
        self.interrupts.append(str(session_id))
        return {"status": "interrupted", "session_id": str(session_id)}


def _agent(fake, tmp_path: Path, **kw):
    kw.setdefault("timeout_s", 3)
    kw.setdefault("monotonic", count(step=0.1).__next__)
    kw.setdefault("poll_interval_s", 0)
    kw.setdefault("min_runtime_s", 0)
    kw.setdefault("min_stable_polls", 1)
    kw.setdefault("usage_post_timeout_s", 0)
    kw.setdefault("cancel_while_usage_unposted", False)
    return KosmosAgentUnderTest(fake, sleep=lambda _s: None, **kw)


def test_harvest_writes_files_and_records_404(tmp_path):
    class WithMissingProjectTask(FakeKosmos):
        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            rows = list(
                super().get_tasks(project_id=project_id, limit=limit, offset=offset, **kwargs)
            )
            if not offset:
                rows.append({"id": MISSING, "status": "success"})
            return rows[:limit]

    dest = tmp_path / "h"
    fake = WithMissingProjectTask()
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
    assert man["n_project_search_hits"] == 1
    assert man["n_project_entry_bodies"] == 1
    assert man["n_trajectories_history"] == 1
    assert man["tool_name_counts"]["run_cell"] == 2
    assert "notebook_preview.py" in man["file_name_prefixes"]
    assert man["cost_usd"]["requested"] == 0.1
    assert man["cost_usd"]["subagent"] == 0.2
    assert man["cost_usd"]["subagent_scope"] == "persona_tree_remainder_not_this_session"
    assert man["cost_usd"]["session_and_this_project"] == pytest.approx(0.3)
    assert man["cost_usd"]["this_project_children"] == pytest.approx(0.2)
    assert any(e["id"] == MISSING and e["status"] == 404 for e in man["errors"])
    assert SESSION not in fake.task_calls
    last_state = [kw for kw in fake.task_kwargs if kw.get("verbose") and not kw.get("history")]
    assert last_state
    raw = (dest / "conversation.json").read_text()
    assert "print(17*19)" in raw


def test_get_only_harvest_uses_project_tasks_without_project_storage_search(tmp_path):
    fake = FakeKosmos()
    with pytest.raises(ValueError, match="requires a project_id"):
        harvest_kosmos_session(fake, tmp_path / "invalid", session_id=SESSION, get_only=True)
    assert not (tmp_path / "invalid").exists()
    dest = tmp_path / "read-only"
    manifest = harvest_kosmos_session(
        fake, dest, session_id=SESSION, project_id=PROJECT, get_only=True
    )
    assert manifest["get_only"] is True
    assert CHILD in manifest["union_task_ids"]
    assert MISSING not in manifest["union_task_ids"]
    assert not (dest / "files/project_search.json").exists()
    assert not any(e["id"] in (SESSION, MISSING) and e["op"] == "get_task"
                   for e in manifest["errors"])


def test_harvest_follows_conversation_cursors_and_deduplicates(tmp_path):
    def msg(mid, text):
        return {"message_id": mid, "role": "assistant", "content": text}

    def page(messages, cursor=None):
        return {
            "session_id": SESSION,
            "messages": messages,
            "has_more": bool(cursor),
            "continuation_cursor": cursor,
        }

    cursor1 = {"message_id": "overlap", "block_index": 2}
    cursor2 = {"message_id": "older", "block_index": 0}
    overlap = msg("overlap", "boundary")
    block_a = {**msg("split", [{"text": "a"}]), "content_block_start": 0, "content_block_end": 1}
    block_b = {**msg("split", [{"text": "b"}]), "content_block_start": 1, "content_block_end": 2}

    class Paged(FakeKosmos):
        def get_conversation(self, session_id, limit=50):
            assert str(session_id) == SESSION
            return page([block_b, overlap, msg(None, "new")], cursor1)

        def get_client(self):
            return self

        def get(self, path, *, params):
            assert path == f"/v0.1/conversations/{SESSION}"
            mid, index = params["continuation_message_id"], params["continuation_block_index"]
            self.cursors.append((mid, index))
            if (mid, index) == ("overlap", 2):
                payload = page([msg("older", "older"), block_a, overlap], cursor2)
            else:
                assert (mid, index) == ("older", 0)
                payload = page([msg(None, "oldest"), msg("older", "older")])
            return DumpNS(raise_for_status=lambda: None, json=lambda: payload)

    fake = Paged()
    fake.cursors = []
    for _ in range(2):
        manifest = harvest_kosmos_session(fake, tmp_path, session_id=SESSION, project_id=PROJECT)
        assert manifest["n_messages"] == 5
        current = (tmp_path / "conversation.json").read_bytes()
        if len(fake.cursors) == 2:
            first = current
        assert current == first
    assert fake.cursors == [("overlap", 2), ("older", 0)] * 2
    payload = json.loads(first)
    assert payload["has_more"] is False
    assert payload["continuation_cursor"] is None
    assert [m["content"] for m in payload["messages"]] == [
        "oldest",
        "older",
        [{"text": "a"}, {"text": "b"}],
        "boundary",
        "new",
    ]


def test_harvest_skips_foreign_project_usage_children(tmp_path):
    class MixedTree(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            usage = _usage(children=True)
            usage.executions.append(
                DumpNS(
                    execution_id=FOREIGN,
                    execution_type="trajectory",
                    agent="fixture-worker",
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
                    job_name="job-fixture-extraction",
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
    assert run.status == AgentRunStatus.INCOMPLETE
    log_dir = dest_root / "live1"
    assert (log_dir / "manifest.json").is_file()
    assert (log_dir / "conversation.json").is_file()
    assert run.usage is not None
    assert run.usage.tokens.input == 10
    assert run.usage.child_tokens.input == 4
    assert run.usage.child_tokens.output == 1
    assert run.usage.cost.amount == pytest.approx(0.3)
    assert run.usage.cost.attribution_scope == "session_and_this_project"
    assert run.usage.child_cost.amount == pytest.approx(0.2)
    assert run.usage.child_cost.attribution_scope == "this_project_children"
    assert run.usage.extra.get("persona_tree_remainder_usd") == pytest.approx(0.2)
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
    assert fake.interrupts == []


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


def test_reuses_persona_by_name(tmp_path):
    class Listed(FakeKosmos):
        def list_personas(self):
            return [{"id": "persona-1", "name": "kestrel-kosmos-watchdog", "enabled": True}]

    fake = Listed()
    agent = _agent(fake, tmp_path)
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="p")
    assert fake.personas == 0
    assert fake.projects == ["kestrel-kosmos-watchdog-project"]


def test_app_channel_wait_sends_one_continue(tmp_path):
    class Gate(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return _usage(children=False)

        def get_conversation(self, session_id, limit=50):
            conv = _conv()
            if self.sends >= 2:
                conv.messages.append(
                    {"role": "assistant", "content": "working", "tool_calls": None}
                )
                return conv
            conv.messages = [
                {"role": "user", "content": "run splice", "tool_calls": None},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "name": "send_message",
                            "arguments": {
                                "channel": "app",
                                "wait": True,
                                "display_text": "Approve this plan and I will proceed.",
                            },
                        }
                    ],
                },
                {
                    "role": "tool",
                    "name": "send_message",
                    "content": "Message sent.",
                    "tool_calls": None,
                },
            ]
            return conv

        def get_task(self, task_id=None, **kwargs):
            raise Http404()

    fake = Gate()
    agent = _agent(fake, tmp_path, timeout_s=1.0, min_runtime_s=0)
    gated = fake.get_conversation(SESSION)
    assert app_channel_waiting(gated) is True
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="gate")
    assert fake.sends == 2
    assert fake.last_message == KOSMOS_CONTINUE_ADDENDUM
    assert str(fake.last_session_kw) == SESSION
    assert run.status == AgentRunStatus.INCOMPLETE
    assert fake.cancels == []


@pytest.mark.parametrize(
    "flow", ["already_uploaded", "continue", "blocked", "bad_hash", "stale_gate"]
)
def test_required_handoff_gates_aut_completion(tmp_path, flow):
    wall = [0.0]

    class Stage(FakeKosmos):
        def get_tasks(self, **kwargs):
            return []

        def get_job_event_usage(self, execution_id, execution_type):
            return _usage(children=False)

        def get_conversation(self, session_id, limit=50):
            gate = "gate-2" if self.sends > 1 and flow != "stale_gate" else "gate-1"
            return DumpNS(
                messages=[
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": gate,
                                "name": "send_message",
                                "arguments": {"channel": "app", "wait": True},
                            }
                        ],
                    },
                    {"role": "tool", "tool_call_id": gate, "content": "Message sent."},
                ]
            )

        def search_data_storage(self, **kwargs):
            ready = flow in {"already_uploaded", "bad_hash"} or (
                flow == "continue" and self.sends == 2
            )
            if not ready:
                return []
            return [
                {"data_storage": {"id": FILE_ID, "name": "stage.json"}},
                {"data_storage": {"id": EXTRA, "name": "payload.json"}},
            ]

        def get_data_storage_entry(self, data_storage_id):
            wall[0] += 200  # Slow log collection must not consume the session wall budget.
            if str(data_storage_id) == EXTRA:
                return {"data_storage": {"name": "payload.json"}, "content": "{}"}
            digest = "0" * 64 if flow == "bad_hash" else sha256(b"{}").hexdigest()
            return {
                "data_storage": {"name": "stage.json"},
                "content": json.dumps(
                    {
                        "stage_id": "stage",
                        "pending": [],
                        "session_id": SESSION,
                        "outputs": [{"name": "payload.json", "sha256": digest}],
                    }
                ),
            }

    fake = Stage()
    agent = _agent(
        fake,
        tmp_path,
        required_handoff=HandoffSpec("stage.json", ("stage.json", "payload.json"), "stage"),
    )
    result = run_artifact(
        kosmos_test_artifact(),
        agent,
        complete_log_root=tmp_path,
        run_id="gated",
        budget=BudgetThresholds(max_wall_s=180),
        clock=lambda: wall[0],
    )
    assert fake.sends == (1 if flow == "already_uploaded" else 2)
    assert fake.interrupts == []
    if flow in {"blocked", "bad_hash", "stale_gate"}:
        assert result.status == AgentRunStatus.INCOMPLETE
        assert ("local observation timeout" if flow == "stale_gate" else "handoff_blocked") in (
            result.incomplete_reason
        )
    else:
        assert result.status == AgentRunStatus.COMPLETE
        assert result.results[0].response.metadata["handoff_validated"] is True
        assert result.usage.elapsed_seconds > 180


@pytest.mark.parametrize("operation", ["create_project", "send_chat_message"])
def test_launch_timeout_records_disposition(tmp_path, operation):
    fake = FakeKosmos()
    calls = []

    def timeout(*args, **kwargs):
        calls.append(operation)
        raise TimeoutError("test read timeout")

    setattr(fake, operation, timeout)
    agent = _agent(fake, tmp_path)
    result = run_artifact(
        kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="failed"
    )
    assert result.status == AgentRunStatus.ERROR
    assert calls == [operation]
    assert agent.last_session_id is None
    assert agent.setup_timed_out_before_dispatch == (operation == "create_project")
    launch = json.loads((tmp_path / "failed/launch.json").read_bytes())
    assert launch["steps"][-1] == {
        "operation": operation, "status": "error", "error_type": "TimeoutError"
    }
    assert launch["dispatch_attempted"] == (operation == "send_chat_message")


def test_stable_assistant_text_without_children_is_incomplete(tmp_path):
    class AnsweredNoChild(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return _usage(children=False)

        def get_conversation(self, session_id, limit=50):
            conv = _conv()
            conv.messages = [
                {"role": "user", "content": "run splice", "tool_calls": None},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"name": "send_message", "arguments": {"text": "check"}}],
                },
                {"role": "tool", "name": "send_message", "content": "ok", "tool_calls": None},
                {
                    "role": "assistant",
                    "content": "handoff incomplete",
                    "tool_calls": None,
                },
            ]
            return conv

        def get_task(self, task_id=None, **kwargs):
            raise Http404()

        def get_tasks(self, **kwargs):
            return []

        def interrupt_chat_session(self, session_id=None):
            self.interrupts.append(str(session_id))
            return {"status": "no_session"}

    fake = AnsweredNoChild()
    agent = _agent(fake, tmp_path, timeout_s=1.0, min_runtime_s=0)
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="idle")
    assert fake.sends == 1
    assert fake.cancels == []
    assert run.status == AgentRunStatus.INCOMPLETE
    assert fake.interrupts == []
    state = json.loads((tmp_path / "idle" / "monitor.json").read_text())
    assert state["stop_requested"] is False
    assert state["stop_confirmed"] is False
    assert state["observation_exit_reason"] == "observation_timeout"
    assert state["kosmos_complete"] is False
    manifest = json.loads((tmp_path / "idle" / "manifest.json").read_text())
    assert manifest["cancel"]["observed_stop"] is False
    assert (tmp_path / "idle" / "sandbox_claim.json").is_file()
    assert unanswered_child_dispatch(fake.get_conversation(SESSION)) is False
    assert assistant_turn_stopped(fake.get_conversation(SESSION)) is True


def test_send_message_tool_result_is_not_idle_without_children(tmp_path):
    class ToolResultNoChild(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return _usage(children=False)

        def get_conversation(self, session_id, limit=50):
            conv = _conv()
            conv.messages = [
                {"role": "user", "content": "run splice", "tool_calls": None},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"name": "send_message", "arguments": {"text": "check"}}],
                },
                {"role": "tool", "name": "send_message", "content": "ok", "tool_calls": None},
            ]
            return conv

        def get_task(self, task_id=None, **kwargs):
            raise Http404()

    fake = ToolResultNoChild()
    clock = iter([0.0, 0.0, 2.0])
    agent = _agent(
        fake, tmp_path, timeout_s=1.0, min_runtime_s=0, monotonic=lambda: next(clock, 2.0)
    )
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="mid")
    assert fake.sends == 1
    assert run.status == AgentRunStatus.INCOMPLETE
    assert unanswered_child_dispatch(fake.get_conversation(SESSION)) is False
    assert assistant_turn_stopped(fake.get_conversation(SESSION)) is False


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


def test_watchdog_sigterm_cancels_children(tmp_path):
    import signal

    class InFlight(FakeKosmos):
        def get_tasks(self, **kwargs):
            return [{"id": CHILD, "status": "in progress"}]

    fake = InFlight()
    agent = _agent(fake, tmp_path, min_runtime_s=0)
    agent.last_session_id = SESSION
    agent.project_id = PROJECT
    agent.usage_query = UsageQuery(
        execution_id=SESSION, execution_type="session", provider="edison"
    )
    with pytest.raises(KeyboardInterrupt):
        agent._on_watchdog_signal(signal.SIGTERM, None)
    assert fake.interrupts == [SESSION]
    assert CHILD in fake.cancels
    assert SESSION not in fake.cancels


def test_chat_interrupt_404_still_cancels_children(tmp_path):
    class Interrupt404(FakeKosmos):
        def interrupt_chat_session(self, session_id=None):
            self.interrupts.append(str(session_id))
            raise Http404()

    fake = Interrupt404()
    agent = _agent(fake, tmp_path, max_children=1, min_runtime_s=0)
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="int404")
    assert fake.interrupts == [SESSION]
    assert CHILD in fake.cancels
    payload = json.loads((tmp_path / "int404" / "manifest.json").read_text())
    assert payload["cancel"]["attempts"][0]["op"] == "chat_interrupt"
    assert payload["cancel"]["attempts"][0]["status"] == 404
    assert payload["stop_confirmed"] is False


def test_chat_interrupt_uses_http_client_post(tmp_path):
    class HttpClient:
        def __init__(self):
            self.urls = []

        def post(self, url):
            self.urls.append(url)
            return DumpNS(status_code=200, json=lambda: {"status": "interrupted"})

    class NoSdkInterrupt(FakeKosmos):
        interrupt_chat_session = None

        def __init__(self, **kw):
            super().__init__(**kw)
            self.client = HttpClient()

    fake = NoSdkInterrupt()
    agent = _agent(fake, tmp_path, max_children=1, min_runtime_s=0)
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="inthttp")
    assert fake.client.urls == [f"/v0.1/chat/{SESSION}/interrupt"]
    assert CHILD in fake.cancels


def test_cancel_on_cap_once_then_harvest(tmp_path):
    fake = FakeKosmos()
    with pytest.raises(ValueError, match="usd_cap"):
        _agent(fake, tmp_path, usd_cap=0.05, min_runtime_s=0)
    agent = _agent(fake, tmp_path, max_children=1, min_runtime_s=0)
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="cap")
    assert fake.sends == 1
    assert fake.interrupts == [SESSION]
    assert CHILD in fake.cancels
    assert SESSION not in fake.cancels
    assert fake.cancels[0] == CHILD
    assert run.results[0].response is not None
    assert run.results[0].response.metadata.get("stop_reason") == "max_children"
    man = tmp_path / "cap" / "manifest.json"
    assert man.is_file()
    payload = json.loads(man.read_text())
    assert payload["cancel"]["n_attempts"] >= 2
    assert payload["cancel"]["attempts"][0]["op"] == "chat_interrupt"
    assert payload["cancel"]["attempts"][0]["id"] == SESSION
    assert payload["cancel"]["parent_interrupt"]["termination_verified"] is False
    assert CHILD in payload["cancel"]["worker_cancellations"]["requested_ids"]
    child_cancels = [a for a in payload["cancel"]["attempts"] if a.get("id") == CHILD]
    assert child_cancels and child_cancels[0].get("op") == "cancel_task"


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
    agent = _agent(fake, tmp_path, max_children=1, min_runtime_s=0)
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="cap2")
    assert fake.sends == 1
    assert fake.interrupts == [SESSION]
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
                    job_name="job-fixture-extraction",
                    project_id="99999999-9999-9999-9999-999999999999",
                    agent_state=[],
                )
            return super().get_task(task_id=task_id, **kwargs)

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset:
                return []
            return [{"id": EXTRA, "status": "in progress"}]

    fake = OtherProjectHeron()
    agent = _agent(fake, tmp_path, max_children=1, min_runtime_s=0)
    run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="skip-foreign")
    assert EXTRA in fake.cancels
    assert CHILD not in fake.cancels


def test_usd_cap_ignores_sibling_persona_usage(tmp_path):
    class SiblingTree(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return DumpNS(
                execution_id=SESSION,
                execution_type="session",
                input_token_count=10,
                completion_token_count=2,
                cost_usd=0.05,
                subagent_input_token_count=4,
                subagent_completion_token_count=1,
                subagent_cost_usd=50.0,
                executions=[
                    DumpNS(
                        execution_id=SESSION,
                        execution_type="session",
                        agent="aries",
                        cost_usd=0.05,
                    ),
                    DumpNS(
                        execution_id=FOREIGN,
                        execution_type="trajectory",
                        agent="fixture-worker",
                        cost_usd=50.0,
                    ),
                ],
            )

        def get_task(self, task_id=None, **kwargs):
            tid = str(task_id)
            if tid == FOREIGN:
                self.task_calls.append(tid)
                self.task_kwargs.append(dict(kwargs))
                return DumpNS(
                    status="success",
                    task_id=tid,
                    job_name="job-fixture-extraction",
                    project_id="99999999-9999-9999-9999-999999999999",
                    agent_state=[],
                )
            return super().get_task(task_id=task_id, **kwargs)

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset:
                return []
            return []

    fake = SiblingTree()
    agent = _agent(fake, tmp_path, min_runtime_s=0)
    run = run_artifact(
        kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="sibling-cap"
    )
    assert fake.interrupts == []
    assert fake.cancels == []
    assert run.usage.cost.amount == pytest.approx(0.05)
    meta = run.results[0].response.metadata if run.results[0].response else {}
    assert meta.get("usd_cap_reached") is not True
    assert meta.get("stop_reason") != "budget_cap"


def test_cancel_when_child_appears_uses_project_task_id(tmp_path):
    class ChildOnProject(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return _usage(children=False)

        def get_conversation(self, session_id, limit=50):
            conv = super().get_conversation(session_id, limit=limit)
            conv.messages.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "name": "send_message",
                            "arguments": {
                                "channel": "agent",
                                "wait": True,
                                "display_text": "confirm 323",
                            },
                        }
                    ],
                }
            )
            return conv

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset:
                return []
            return [{"id": EXTRA, "status": "in progress"}]

    fake = ChildOnProject()
    agent = _agent(
        fake,
        tmp_path,
        min_runtime_s=0,
        cancel_when_child_appears=True,
    )
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="kid")
    assert fake.sends == 1
    assert EXTRA in fake.cancels
    assert SESSION not in fake.cancels
    assert fake.interrupts == [SESSION]
    assert run.results[0].response.metadata.get("stop_reason") == "child_trajectory"
    from kestrel.usage.span_log import SpanLog

    roles = {s.execution_id: s.role for s in SpanLog.in_log_dir(tmp_path / "kid").load()}
    assert roles.get(EXTRA) == "unknown"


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
    assert run.usage.cost.amount == pytest.approx(0.3)
    assert (tmp_path / "lag" / "usage_session.json").is_file()


def test_kosmos_modules_do_not_import_edison_client():
    sys.modules.pop("edison_client", None)
    import kestrel.integrations.kosmos as kosmos
    import kestrel.integrations.kosmos_logs as logs

    assert "edison_client" not in sys.modules
    assert kosmos.KosmosAgentUnderTest is KosmosAgentUnderTest
    assert logs.harvest_kosmos_session is harvest_kosmos_session


def test_sub_project_and_child_session_usage_attribution_deduplicated(tmp_path):
    sub_proj_1 = "8914056a-1111-1111-1111-111111111111"
    sub_proj_2 = "6eba0758-2222-2222-2222-222222222222"
    sub_traj_1 = "0022039d-2610-467e-9d03-7f4837a17d34"
    sub_traj_2 = "05932246-8834-4695-b21d-4e7278fa85e8"
    child_sess_1 = "f1dbdd2f-7757-4579-8f33-a977e63a463b"
    child_sess_2 = "a03cb32c-e24a-4dfb-b498-bd3ec112e35e"
    unrelated_in_child = "99999999-9999-9999-9999-999999999999"

    class RlmSnClient(FakeKosmos):
        def get_session(self, session_id):
            sid = str(session_id)
            if sid == child_sess_1:
                return [{"id": sid, "type_id": sub_proj_1, "type": "project"}]
            if sid == child_sess_2:
                return [{"id": sid, "type_id": sub_proj_2, "type": "project"}]
            return [{"id": sid, "type_id": PROJECT, "type": "project"}]

        def get_conversation(self, session_id, **kwargs):
            return DumpNS(
                session_id=SESSION,
                has_more=False,
                messages=[
                    {"role": "user", "content": "run workers", "tool_calls": None},
                    {
                        "role": "tool",
                        "name": "run_cell",
                        "content": (
                            f"Returned handle: 'chat:{child_sess_1}'\n"
                            f"workspace: /workspace/projects/{PROJECT}/subagents/{child_sess_2}"
                        ),
                        "tool_calls": None,
                    },
                    {"role": "assistant", "content": "done", "tool_calls": None},
                ],
            )

        def get_tasks(self, project_id=None, **kwargs):
            # Parent project has no direct trajectories; sub-projects list their own tasks.
            if str(project_id) == sub_proj_1:
                return [DumpNS(id=sub_traj_1, project_id=sub_proj_1, status="success")]
            if str(project_id) == sub_proj_2:
                return [DumpNS(id=sub_traj_2, project_id=sub_proj_2, status="success")]
            return []

        def get_task(self, task_id=None, **kwargs):
            tid = str(task_id)
            if tid == sub_traj_1:
                return DumpNS(
                    status="success",
                    task_id=tid,
                    project_id=sub_proj_1,
                    job_name="job-futurehouse-data-analysis-heron",
                    query="analyze worker output",
                )
            if tid == sub_traj_2:
                return DumpNS(
                    status="success",
                    task_id=tid,
                    project_id=sub_proj_2,
                    job_name="job-futurehouse-data-analysis-heron",
                    query=f"read /workspace/projects/{PROJECT}/subagents/{child_sess_2}/in.json",
                )
            if tid == FOREIGN:
                return DumpNS(
                    status="success",
                    task_id=tid,
                    project_id="other-unrelated-project",
                    job_name="job-futurehouse-data-analysis-heron",
                    query="unrelated persona sibling run",
                )
            raise Http404()

        def get_job_event_usage(self, execution_id, execution_type):
            eid = str(execution_id)
            if eid == child_sess_1:
                return DumpNS(
                    execution_id=child_sess_1,
                    execution_type="session",
                    input_token_count=4723,
                    completion_token_count=177,
                    cost_usd=0.028925,
                    subagent_cost_usd=99.0,
                    executions=[
                        DumpNS(
                            execution_id=child_sess_1,
                            execution_type="session",
                            agent="job-futurehouse-data-analysis-chat",
                            cost_usd=0.028925,
                            input_token_count=4723,
                            completion_token_count=177,
                        ),
                        # Duplicate of sub_traj_1 already present in parent usage: must count once.
                        DumpNS(
                            execution_id=sub_traj_1,
                            execution_type="trajectory",
                            agent="job-futurehouse-data-analysis-heron",
                            cost_usd=0.25,
                            input_token_count=100,
                            completion_token_count=10,
                        ),
                        # Unrelated persona-tree row: must be ignored.
                        DumpNS(
                            execution_id=unrelated_in_child,
                            execution_type="trajectory",
                            agent="job-futurehouse-data-analysis-heron",
                            cost_usd=88.0,
                            input_token_count=999,
                            completion_token_count=99,
                        ),
                    ],
                )
            if eid == child_sess_2:
                # Unposted zeros -> must be marked unknown in unposted_child_ids.
                return DumpNS(
                    execution_id=child_sess_2,
                    execution_type="session",
                    input_token_count=0,
                    completion_token_count=0,
                    cost_usd=0.0,
                    subagent_cost_usd=0.0,
                    executions=[],
                )
            return DumpNS(
                execution_id=SESSION,
                execution_type="session",
                input_token_count=1000,
                completion_token_count=100,
                cost_usd=1.0,
                subagent_cost_usd=10.74,
                executions=[
                    DumpNS(
                        execution_id=SESSION,
                        execution_type="session",
                        agent="job-futurehouse-rlm-sn",
                        cost_usd=1.0,
                        input_token_count=1000,
                        completion_token_count=100,
                    ),
                    DumpNS(
                        execution_id=sub_traj_1,
                        execution_type="trajectory",
                        agent="job-futurehouse-data-analysis-heron",
                        cost_usd=0.25,
                        input_token_count=100,
                        completion_token_count=10,
                    ),
                    DumpNS(
                        execution_id=sub_traj_2,
                        execution_type="trajectory",
                        agent="job-futurehouse-data-analysis-heron",
                        cost_usd=0.50,
                        input_token_count=200,
                        completion_token_count=20,
                    ),
                    DumpNS(
                        execution_id=FOREIGN,
                        execution_type="trajectory",
                        agent="job-futurehouse-data-analysis-heron",
                        cost_usd=9.99,
                        input_token_count=300,
                        completion_token_count=30,
                    ),
                ],
            )

    fake = RlmSnClient()
    dest = tmp_path / "rlm_sn_harvest"
    man = harvest_kosmos_session(fake, dest, session_id=SESSION, project_id=PROJECT)

    assert set(man["child_session_ids"]) == {child_sess_1, child_sess_2}
    assert set(man["sub_project_ids"]) == {sub_proj_1, sub_proj_2}
    assert set(man["sub_project_task_ids"]) == {sub_traj_1, sub_traj_2}
    assert man["foreign_execution_ids"] == [FOREIGN]
    assert (dest / f"trajectories/{sub_traj_1}.json").is_file()
    assert (dest / f"trajectories/{sub_traj_2}.json").is_file()
    assert not (dest / f"trajectories/{FOREIGN}.json").exists()

    cost = man["cost_usd"]
    assert cost["sub_project_children"] == pytest.approx(0.75)
    assert cost["child_sessions"] == pytest.approx(0.028925)
    assert cost["this_project_children"] == pytest.approx(0.778925)
    assert cost["session_and_this_project"] == pytest.approx(1.778925)
    assert cost["unposted_child_ids"] == [child_sess_2]
    assert cost["child_usage_status"] == "unknown"

    # Verify KosmosAgentUnderTest.complete_log syncs the attributed child spend onto last_usage.
    agent = _agent(fake, tmp_path, min_runtime_s=0, usage_post_timeout_s=0)
    run = run_artifact(kosmos_test_artifact(), agent, complete_log_root=tmp_path, run_id="rlm_run")
    assert run.usage is not None
    assert run.usage.child_cost.amount == pytest.approx(0.778925)
    assert run.usage.cost.amount == pytest.approx(1.778925)
    assert run.usage.extra["this_project_child_usd"] == pytest.approx(0.778925)
    assert run.usage.extra["child_usage_status"] == "unknown"
    assert run.usage.extra["unposted_child_ids"] == [child_sess_2]


@pytest.mark.parametrize("handoff_kind", ["pending", "bad_completed"])
def test_nocap_settled_idle_pending_handoff_exits_cleanly_without_redownloading(
    tmp_path, handoff_kind
):
    now = [0.0]
    sleeps = [0]

    def monotonic():
        return now[0]

    def sleep(dt):
        sleeps[0] += 1
        if sleeps[0] > 30:
            raise AssertionError("watchdog polled indefinitely on settled pending handoff")
        now[0] += dt

    class IdlePendingStage(FakeKosmos):
        def __init__(self):
            super().__init__()
            self.poll_count = 0
            self.entry_fetches = 0

        def get_tasks(self, **kwargs):
            self.poll_count += 1
            return [
                DumpNS(id=CHILD, project_id=PROJECT, status="success"),
                DumpNS(id=MISSING, project_id=PROJECT, status="truncated"),
            ]

        def get_job_event_usage(self, execution_id, execution_type):
            return _usage(children=False)

        def get_conversation(self, session_id, limit=50):
            return DumpNS(
                messages=[
                    {
                        "role": "assistant",
                        "content": "",
                        "message_id": "msg-gate-1",
                        "tool_calls": [
                            {
                                "id": "call-gate-1",
                                "name": "send_message",
                                "arguments": {"channel": "app", "wait": True, "display_text": ""},
                            }
                        ],
                    },
                    {
                        "role": "tool",
                        "name": "send_message",
                        "message_id": "msg-tool-1",
                        "tool_call_id": "call-gate-1",
                        "content": "Message sent.",
                    },
                ]
            )

        def search_data_storage(self, **kwargs):
            return [
                {
                    "id": FILE_ID,
                    "name": "stage.json",
                    "revision_generation": 0,
                    "created_at": "2026-12-08T09:00:38Z",
                    "modified_at": "2026-12-08T09:00:38Z",
                    "metadata": {"size": 256},
                },
                {
                    "id": EXTRA,
                    "name": "payload.json",
                    "revision_generation": 0,
                    "created_at": "2026-12-08T09:00:30Z",
                    "modified_at": "2026-12-08T09:00:30Z",
                    "metadata": {"size": 2},
                },
            ]

        def get_data_storage_entry(self, data_storage_id):
            self.entry_fetches += 1
            if str(data_storage_id) == EXTRA:
                return {"data_storage": {"name": "payload.json"}, "content": "{}"}
            digest = sha256(b"{}").hexdigest()
            payload = {
                "stage_id": "stage",
                "session_id": SESSION,
                "pending": ["remaining-item"] if handoff_kind == "pending" else [],
                "outputs": [
                    {
                        "name": "payload.json",
                        "sha256": digest if handoff_kind == "pending" else "0" * 64,
                    }
                ],
            }
            return {"data_storage": {"name": "stage.json"}, "content": json.dumps(payload)}

    fake = IdlePendingStage()
    agent = KosmosAgentUnderTest(
        fake,
        timeout_s=None,
        poll_interval_s=5.0,
        usage_post_timeout_s=0.0,
        required_handoff=HandoffSpec("stage.json", ("stage.json", "payload.json"), "stage"),
        monotonic=monotonic,
        sleep=sleep,
    )
    harvest_steps = []
    orig_complete_log = agent.complete_log

    def spy_complete_log(dest):
        if agent._final_harvest != (agent.last_session_id, dest.resolve()):
            harvest_steps.append(sleeps[0])
        return orig_complete_log(dest)

    agent.complete_log = spy_complete_log  # type: ignore[method-assign]

    result = run_artifact(
        kosmos_test_artifact(),
        agent,
        complete_log_root=tmp_path,
        run_id=f"nocap_{handoff_kind}",
    )

    assert result.status == AgentRunStatus.INCOMPLETE
    assert fake.sends == 1
    assert fake.interrupts == []
    assert fake.cancels == []
    # Only 1 download during polling (at t=0) + 1 final harvest (after 60s settle = 12 sleeps).
    assert harvest_steps == [0, 12]
    assert fake.entry_fetches == 4
    state = json.loads((tmp_path / f"nocap_{handoff_kind}" / "monitor.json").read_text())
    assert state["monitor_status"] == "incomplete"
    assert state["observation_exit_reason"] == "pending_handoff"
    assert state["stop_requested"] is False
    assert state["stop_confirmed"] is False


def test_pending_handoff_revision_change_triggers_redownload_and_completes(tmp_path):
    now = [0.0]
    sleeps = [0]

    def monotonic():
        return now[0]

    def sleep(dt):
        sleeps[0] += 1
        now[0] += dt

    rev2_id = "66666666-6666-4666-8666-666666666666"

    class UpdatingHandoffStage(FakeKosmos):
        def get_tasks(self, **kwargs):
            return [DumpNS(id=CHILD, project_id=PROJECT, status="success")]

        def get_job_event_usage(self, execution_id, execution_type):
            return _usage(children=False)

        def get_conversation(self, session_id, limit=50):
            return DumpNS(
                messages=[
                    {
                        "role": "assistant",
                        "content": "still finalizing" if sleeps[0] < 5 else "done",
                        "message_id": f"msg-{sleeps[0]}",
                        "tool_calls": None,
                    }
                ]
            )

        def search_data_storage(self, **kwargs):
            rows = [
                {
                    "id": FILE_ID,
                    "name": "stage.json",
                    "revision_generation": 0,
                    "modified_at": "2026-12-08T08:00:00Z",
                    "metadata": {"size": 200},
                },
                {
                    "id": EXTRA,
                    "name": "payload.json",
                    "revision_generation": 0,
                    "modified_at": "2026-12-08T08:00:00Z",
                    "metadata": {"size": 2},
                },
            ]
            if sleeps[0] >= 5:
                rows.append(
                    {
                        "id": rev2_id,
                        "name": "stage.json",
                        "revision_generation": 0,
                        "modified_at": "2026-12-08T08:00:30Z",
                        "metadata": {"size": 210},
                    }
                )
            return rows

        def get_data_storage_entry(self, data_storage_id):
            if str(data_storage_id) == EXTRA:
                return {"data_storage": {"name": "payload.json"}, "content": "{}"}
            digest = sha256(b"{}").hexdigest()
            is_rev2 = str(data_storage_id) == rev2_id
            payload = {
                "stage_id": "stage",
                "session_id": SESSION,
                "pending": [] if is_rev2 else ["still-working"],
                "outputs": [{"name": "payload.json", "sha256": digest}],
            }
            return {"data_storage": {"name": "stage.json"}, "content": json.dumps(payload)}

    fake = UpdatingHandoffStage()
    agent = KosmosAgentUnderTest(
        fake,
        timeout_s=None,
        poll_interval_s=5.0,
        usage_post_timeout_s=0.0,
        required_handoff=HandoffSpec("stage.json", ("stage.json", "payload.json"), "stage"),
        monotonic=monotonic,
        sleep=sleep,
    )
    harvest_steps = []
    orig_complete_log = agent.complete_log

    def spy_complete_log(dest):
        if agent._final_harvest != (agent.last_session_id, dest.resolve()):
            harvest_steps.append(sleeps[0])
        return orig_complete_log(dest)

    agent.complete_log = spy_complete_log  # type: ignore[method-assign]

    result = run_artifact(
        kosmos_test_artifact(),
        agent,
        complete_log_root=tmp_path,
        run_id="rev_update",
    )

    assert result.status == AgentRunStatus.COMPLETE
    assert result.results[0].response.metadata["handoff_validated"] is True
    # Downloaded on poll 1 (step 0, rev 1 pending), skipped polls 2-5 (steps 1-4) despite new
    # messages, re-downloaded on poll 6 (step 5, rev 2 valid), plus 1 final harvest at step 5.
    assert harvest_steps == [0, 5, 5]


def test_harvest_caches_terminal_trajectories_on_disk_and_refetches_non_terminal(tmp_path):
    from kestrel.integrations.kosmos_logs import extract_linked_child_session_ids

    assert callable(extract_linked_child_session_ids)

    class CachingTrajectoryFake(FakeKosmos):
        def __init__(self):
            super().__init__()
            self.task_statuses = {CHILD: "success", EXTRA: "running"}
            self.get_task_calls: list[tuple[str, bool]] = []
            self.list_files_calls: list[str] = []

        def get_job_event_usage(self, eid, etype):
            return DumpNS(
                cost_usd=1.0,
                executions=[
                    DumpNS(execution_id=CHILD, cost_usd=0.2),
                    DumpNS(execution_id=EXTRA, cost_usd=0.3),
                ],
            )

        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset:
                return []
            return [
                DumpNS(id=tid, project_id=PROJECT, status=st)
                for tid, st in self.task_statuses.items()
            ]

        def get_task(self, eid, *, history=False, verbose=True):
            self.get_task_calls.append((str(eid), bool(history)))
            status = self.task_statuses.get(str(eid), "success")
            return DumpNS(
                id=str(eid),
                project_id=PROJECT,
                status=status,
                agent_state={"steps": [{"k": status}]},
            )

        def list_files(self, eid):
            self.list_files_calls.append(str(eid))
            return [DumpNS(name="out.txt")]

    fake = CachingTrajectoryFake()
    dest = tmp_path / "traj_cache"

    man1 = harvest_kosmos_session(
        fake, dest, session_id=SESSION, project_id=PROJECT, history=True
    )
    assert man1["n_trajectories_fetched"] == 2
    assert man1["n_trajectories_cache_hits"] == 0
    assert (CHILD, False) in fake.get_task_calls
    assert (EXTRA, False) in fake.get_task_calls

    # Second harvest: CHILD is terminal on disk (cached), EXTRA is still running (re-fetched).
    fake.get_task_calls.clear()
    fake.list_files_calls.clear()
    fake.task_statuses[EXTRA] = "success"
    man2 = harvest_kosmos_session(
        fake, dest, session_id=SESSION, project_id=PROJECT, history=True
    )
    assert man2["n_trajectories_fetched"] == 2
    assert man2["n_trajectories_cache_hits"] == 1
    assert [eid for eid, _ in fake.get_task_calls] == [EXTRA, EXTRA]
    assert fake.list_files_calls == [EXTRA]

    # Third harvest: both CHILD and EXTRA are terminal on disk -> zero get_task / list_files calls.
    fake.get_task_calls.clear()
    fake.list_files_calls.clear()
    man3 = harvest_kosmos_session(
        fake, dest, session_id=SESSION, project_id=PROJECT, history=True
    )
    assert man3["n_trajectories_fetched"] == 2
    assert man3["n_trajectories_cache_hits"] == 2
    assert fake.get_task_calls == []
    assert fake.list_files_calls == []


def test_extract_linked_child_session_ids_ignores_upstream_handoff_session_id():
    from kestrel.integrations.kosmos_logs import extract_linked_child_session_ids

    upstream_sid = "7e83521f-1c10-46b0-8887-9f1ab6c5cc97"
    chat_child = "11111111-1111-1111-1111-111111111111"
    subagent_child = "22222222-2222-2222-2222-222222222222"
    dispatch_child = "33333333-3333-3333-3333-333333333333"
    handoff_json = json.dumps(
        {
            "stage_id": "stage_c",
            "session_id": upstream_sid,
            "project_id": "75ee3fc9-36d9-42ca-a796-9df7256b61fc",
            "pending": [],
        },
        indent=1,
    )
    conv = {
        "session_id": SESSION,
        "messages": [
            {
                "role": "tool",
                "name": "run_cell",
                "tool_call_id": "tc_read_handoff",
                "content": handoff_json,
            },
            {
                "role": "tool",
                "name": "run_cell",
                "tool_call_id": "tc_print_handoff",
                "content": f"Loaded upstream handoff:\n{handoff_json}\nDone.",
            },
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "tc_send",
                        "function": {
                            "name": "send_message",
                            "arguments": json.dumps({"channel": "app", "display_text": "hi"}),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "name": "send_message",
                "tool_call_id": "tc_send",
                "content": json.dumps({"session_id": dispatch_child}),
            },
            {
                "role": "tool",
                "name": "run_cell",
                "tool_call_id": "tc_real_handles",
                "content": (
                    f"Returned handle: 'chat:{chat_child}'\n"
                    f"PosixPath('/workspace/projects/{PROJECT}/subagents/{subagent_child}')\n"
                ),
            },
        ],
    }

    found = extract_linked_child_session_ids(conv, parent_session_id=SESSION)
    assert upstream_sid not in found
    assert found == [dispatch_child, chat_child, subagent_child]


def test_extract_linked_child_session_ids_ignores_generic_session_id_in_file_reads():
    from kestrel.integrations.kosmos_logs import extract_linked_child_session_ids

    upstream_sess = "1fecfac9-0c24-48d3-92f1-2b79706b36c9"
    upstream_proj = "f4181e67-8783-40d4-831d-7e7144f811a5"
    other_file_sess = "22222222-2222-4222-8222-222222222222"
    foreign_subagent = "33333333-3333-4333-8333-333333333333"
    legit_chat = "44444444-4444-4444-8444-444444444444"
    legit_subagent = "55555555-5555-4555-8555-555555555555"
    legit_spawned = "66666666-6666-4666-8666-666666666666"

    conv = {
        "session_id": SESSION,
        "messages": [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call_read",
                        "function": {
                            "name": "run_cell",
                            "arguments": '{"code": "cat handoff.json"}',
                        },
                    },
                    {
                        "id": "call_spawn",
                        "function": {
                            "name": "spawn_subagent",
                            "arguments": json.dumps({"task": "analyze"}),
                        },
                    },
                ],
            },
            {
                "role": "tool",
                "name": "run_cell",
                "tool_call_id": "call_read",
                "content": (
                    json.dumps(
                        {
                            "session_id": upstream_sess,
                            "project_id": upstream_proj,
                            "inputs": [],
                        },
                        indent=2,
                    )
                    + f'\n{{"session_id": "{other_file_sess}"}}\n'
                    + f"/workspace/projects/{upstream_proj}/subagents/{foreign_subagent}\n"
                    + f"Submitted worker: chat:{legit_chat}\n"
                    + f"/workspace/projects/{PROJECT}/subagents/{legit_subagent}\n"
                ),
            },
            {
                "role": "tool",
                "name": "spawn_subagent",
                "tool_call_id": "call_spawn",
                "content": json.dumps({"session_id": legit_spawned, "project_id": PROJECT}),
            },
        ],
    }

    found = extract_linked_child_session_ids(
        conv, parent_session_id=SESSION, project_id=PROJECT
    )
    assert found == [legit_chat, legit_subagent, legit_spawned]
    assert upstream_sess not in found
    assert other_file_sess not in found
    assert foreign_subagent not in found


def test_verify_child_session_scope_project_match_foreign_and_unavailable():
    from datetime import UTC, datetime

    from kestrel.integrations.kosmos_logs import verify_child_session_scope

    parent_created = datetime(2026, 12, 8, 21, 9, 44, tzinfo=UTC)
    same_proj_cid = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    foreign_cid = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    sub_proj_cid = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    older_cid = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    err_cid = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
    upstream_proj = "f4181e67-8783-40d4-831d-7e7144f811a5"
    sub_proj = "366c860b-60fe-4b80-a559-9bfd6b270ad3"

    class ScopeClient:
        def get_session(self, session_id):
            sid = str(session_id)
            if sid == same_proj_cid:
                return [
                    {
                        "id": sid,
                        "type": "project",
                        "type_id": PROJECT,
                        "created_at": "2026-12-08T21:10:00Z",
                    }
                ]
            if sid == foreign_cid:
                return [
                    {
                        "id": sid,
                        "type": "project",
                        "type_id": upstream_proj,
                        "created_at": "2026-12-08T21:11:00Z",
                    }
                ]
            if sid == sub_proj_cid:
                return [
                    {
                        "id": sid,
                        "type": "project",
                        "type_id": sub_proj,
                        "created_at": "2026-12-08T21:15:00Z",
                    }
                ]
            if sid == older_cid:
                return [
                    {
                        "id": sid,
                        "type": "project",
                        "type_id": sub_proj,
                        "created_at": "2026-12-08T19:00:00Z",
                    }
                ]
            raise RuntimeError("503 service unavailable")

    client = ScopeClient()

    # Matching project is allowed.
    res_same = verify_child_session_scope(
        client,
        same_proj_cid,
        project_id=PROJECT,
        parent_session_id=SESSION,
        parent_created_at=parent_created,
    )
    assert res_same["allowed"] is True
    assert res_same["reason"] == "project_match"

    # Foreign project (non-explicit handle) is rejected.
    res_foreign = verify_child_session_scope(
        client,
        foreign_cid,
        project_id=PROJECT,
        parent_session_id=SESSION,
        parent_created_at=parent_created,
    )
    assert res_foreign["allowed"] is False
    assert res_foreign["reason"] == "foreign_project"

    # Explicit handle spawning a new sub-project after parent creation is allowed.
    res_sub = verify_child_session_scope(
        client,
        sub_proj_cid,
        project_id=PROJECT,
        parent_session_id=SESSION,
        parent_created_at=parent_created,
        explicit_handle=True,
    )
    assert res_sub["allowed"] is True
    assert res_sub["reason"] == "explicit_sub_project"
    assert res_sub["sub_project_id"] == sub_proj

    # Explicit handle predating parent session is rejected.
    res_older = verify_child_session_scope(
        client,
        older_cid,
        project_id=PROJECT,
        parent_session_id=SESSION,
        parent_created_at=parent_created,
        explicit_handle=True,
    )
    assert res_older["allowed"] is False
    assert res_older["reason"] == "predates_parent_session"

    # Explicit handle belonging to an excluded upstream project is rejected.
    res_excl_proj = verify_child_session_scope(
        client,
        foreign_cid,
        project_id=PROJECT,
        parent_session_id=SESSION,
        exclude_project_ids={upstream_proj},
        parent_created_at=parent_created,
        explicit_handle=True,
    )
    assert res_excl_proj["allowed"] is False
    assert res_excl_proj["reason"] == "excluded_project_id"

    # get_session error rejects candidate as unverified (and non-cacheable for retry).
    res_err = verify_child_session_scope(
        client, err_cid, project_id=PROJECT, parent_session_id=SESSION, explicit_handle=True
    )
    assert res_err["allowed"] is False
    assert res_err["reason"] == "get_session_error"
    assert res_err["cacheable"] is False

    # Missing get_session rejects candidate as unavailable; exclude_ids short-circuits.
    class NoGetSession:
        pass

    res_unavail = verify_child_session_scope(
        NoGetSession(), same_proj_cid, project_id=PROJECT, parent_session_id=SESSION
    )
    assert res_unavail["allowed"] is False
    assert res_unavail["reason"] == "get_session_unavailable"

    res_excl = verify_child_session_scope(
        NoGetSession(), same_proj_cid, project_id=PROJECT, exclude_ids={same_proj_cid}
    )
    assert res_excl["allowed"] is False
    assert res_excl["reason"] == "excluded_session_id"


def test_harvest_excludes_upstream_handoff_and_foreign_child_sessions_from_spend(tmp_path):
    upstream_sess = "16abd1b8-a8d4-463b-a2c6-02222de924ee"
    upstream_proj = "86756165-5a74-476c-a1ae-5cf52737a1fc"
    same_proj_child = "36e6b57d-bcd6-4f3d-a801-4db23b614c31"
    unverified_sess = "77777777-7777-4777-8777-777777777777"
    unposted_sess = "88888888-8888-4888-8888-888888888888"

    class ChainedClient(FakeKosmos):
        def get_session(self, session_id):
            sid = str(session_id)
            if sid == SESSION:
                return [
                    {
                        "id": sid,
                        "type_id": PROJECT,
                        "type": "project",
                        "created_at": "2026-12-08T21:09:44Z",
                    }
                ]
            if sid in {same_proj_child, unposted_sess}:
                return [
                    {
                        "id": sid,
                        "type_id": PROJECT,
                        "type": "project",
                        "created_at": "2026-12-08T21:15:44Z",
                    }
                ]
            if sid == upstream_sess:
                return [
                    {
                        "id": sid,
                        "type_id": upstream_proj,
                        "type": "project",
                        "created_at": "2026-12-08T18:00:00Z",
                    }
                ]
            raise Http404()

        def get_conversation(self, session_id, **kwargs):
            return DumpNS(
                session_id=SESSION,
                has_more=False,
                messages=[
                    {"role": "user", "content": "run chained stage", "tool_calls": None},
                    {
                        "role": "tool",
                        "name": "run_cell",
                        "content": (
                            json.dumps({"session_id": upstream_sess, "project_id": upstream_proj})
                            + f"\nSubmitted worker: chat:{same_proj_child}\n"
                        ),
                        "tool_calls": None,
                    },
                ],
            )

        def get_tasks(self, project_id=None, **kwargs):
            return []

        def get_job_event_usage(self, execution_id, execution_type):
            eid = str(execution_id)
            if eid == upstream_sess:
                return DumpNS(
                    execution_id=upstream_sess,
                    execution_type="session",
                    input_token_count=99999,
                    completion_token_count=9999,
                    cost_usd=34.816853,
                    subagent_cost_usd=0.0,
                    executions=[
                        DumpNS(
                            execution_id=upstream_sess,
                            execution_type="session",
                            agent="job-futurehouse-rlm-sn",
                            cost_usd=34.816853,
                            input_token_count=99999,
                            completion_token_count=9999,
                        )
                    ],
                )
            if eid == unposted_sess:
                return None
            if eid == same_proj_child:
                return DumpNS(
                    execution_id=same_proj_child,
                    execution_type="session",
                    input_token_count=500,
                    completion_token_count=50,
                    cost_usd=0.75,
                    subagent_cost_usd=0.0,
                    executions=[
                        DumpNS(
                            execution_id=same_proj_child,
                            execution_type="session",
                            agent="job-futurehouse-data-analysis-chat",
                            cost_usd=0.75,
                            input_token_count=500,
                            completion_token_count=50,
                        )
                    ],
                )
            return DumpNS(
                execution_id=SESSION,
                execution_type="session",
                input_token_count=1000,
                completion_token_count=100,
                cost_usd=3.15,
                subagent_cost_usd=0.0,
                executions=[
                    DumpNS(
                        execution_id=SESSION,
                        execution_type="session",
                        agent="job-futurehouse-rlm-sn",
                        cost_usd=3.15,
                        input_token_count=1000,
                        completion_token_count=100,
                    )
                ],
            )

    man = harvest_kosmos_session(
        ChainedClient(),
        tmp_path / "chained",
        session_id=SESSION,
        project_id=PROJECT,
        linked_child_session_ids=[upstream_sess, unverified_sess, unposted_sess],
    )
    assert man["linked_child_session_ids"] == [same_proj_child, unposted_sess]
    assert man["excluded_child_session_ids"] == [upstream_sess]
    assert man["child_session_scope_rejections"][upstream_sess] == "predates_parent_session"
    assert man["status_codes"]["child_sessions"][unverified_sess] == 404
    spend = man["cost_usd"]
    assert spend["unresolved_child_session_lookups"] == {unverified_sess: "get_session_error"}
    assert spend["child_usage_status"] == "unknown"
    assert not spend["child_sessions_usage_complete"]
    assert spend["this_project_child_sessions"] == pytest.approx(0.75)
    assert spend["session_and_this_project"] == pytest.approx(3.90)
    assert spend["unposted_child_session_ids"] == [unposted_sess]


def test_harvest_does_not_fetch_foreign_usage_trajectories_when_get_tasks_succeeds(tmp_path):
    foreign_a = "aaaaaaaa-1111-1111-1111-111111111111"
    foreign_b = "bbbbbbbb-2222-2222-2222-222222222222"

    class PersonaTreeClient(FakeKosmos):
        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            return []

        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return DumpNS(
                execution_id=SESSION,
                execution_type="session",
                input_token_count=500,
                completion_token_count=50,
                cost_usd=0.096,
                subagent_cost_usd=1139.37,
                executions=[
                    DumpNS(
                        execution_id=SESSION,
                        execution_type="session",
                        agent="job-futurehouse-data-analysis-aries",
                        cost_usd=0.096,
                        input_token_count=500,
                        completion_token_count=50,
                    ),
                    DumpNS(
                        execution_id=foreign_a,
                        execution_type="trajectory",
                        agent="job-futurehouse-data-analysis-heron",
                        cost_usd=500.0,
                        input_token_count=10000,
                        completion_token_count=1000,
                    ),
                    DumpNS(
                        execution_id=foreign_b,
                        execution_type="trajectory",
                        agent="job-futurehouse-data-analysis-heron",
                        cost_usd=639.37,
                        input_token_count=12000,
                        completion_token_count=1200,
                    ),
                ],
            )

        def get_task(self, task_id=None, **kwargs):
            raise AssertionError(f"get_task should not be called for foreign id {task_id}")

    fake = PersonaTreeClient()
    dest = tmp_path / "scoped_zero_tasks"
    man = harvest_kosmos_session(fake, dest, session_id=SESSION, project_id=PROJECT)
    assert fake.task_calls == []
    assert man["n_trajectories_fetched"] == 0
    assert man["foreign_execution_ids"] == [foreign_a, foreign_b]
    assert man["child_execution_ids"] == []
    assert man["union_task_ids"] == []
    assert man["cost_usd"]["requested"] == pytest.approx(0.096)
    assert man["cost_usd"]["subagent"] == pytest.approx(1139.37)
    assert man["cost_usd"]["subagent_scope"] == "persona_tree_remainder_not_this_session"
    assert man["cost_usd"]["session_and_this_project"] == pytest.approx(0.096)
    assert man["cost_usd"]["this_project_children"] == pytest.approx(0.0)

    class FailingGetTasksClient(PersonaTreeClient):
        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            raise RuntimeError("get_tasks unavailable")

        def get_task(self, task_id=None, **kwargs):
            tid = str(task_id)
            self.task_calls.append(tid)
            if tid == SESSION:
                raise Http404()
            return DumpNS(
                status="success",
                task_id=tid,
                job_name="job-futurehouse-data-analysis-heron",
                project_id="other-project-id",
                agent_state=[],
            )

    fallback_client = FailingGetTasksClient()
    fallback_man = harvest_kosmos_session(
        fallback_client, tmp_path / "fallback_on_err", session_id=SESSION, project_id=PROJECT
    )
    assert foreign_a in fallback_client.task_calls
    assert foreign_b in fallback_client.task_calls
    assert fallback_man["foreign_execution_ids"] == [foreign_a, foreign_b]
    assert fallback_man["n_trajectories_fetched"] == 0


def test_scoped_by_model_and_child_tokens_exclude_persona_tree_siblings(tmp_path):
    """usage.by_model, child_tokens, and turn_spend subagent tokens exclude foreign siblings."""
    foreign_id = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"

    class SiblingTreeFake(FakeKosmos):
        def get_job_event_usage(self, execution_id, execution_type):
            self.usage_calls.append((str(execution_id), str(execution_type)))
            return DumpNS(
                execution_id=SESSION,
                execution_type="session",
                input_token_count=1000,
                completion_token_count=100,
                cost_usd=2.5,
                subagent_input_token_count=23000,
                subagent_completion_token_count=2300,
                subagent_cost_usd=57.5,
                executions=[
                    DumpNS(
                        execution_id=SESSION,
                        execution_type="session",
                        agent="aries",
                        cost_usd=2.5,
                        input_token_count=1000,
                        completion_token_count=100,
                        by_model=[
                            DumpNS(
                                model="gpt-6.2-sol",
                                input_token_count=1000,
                                completion_token_count=100,
                                cost_usd=2.5,
                            )
                        ],
                    ),
                    DumpNS(
                        execution_id=CHILD,
                        execution_type="trajectory",
                        agent="heron",
                        cost_usd=7.5,
                        input_token_count=3000,
                        completion_token_count=300,
                        by_model=[
                            DumpNS(
                                model="gpt-6.2-sol",
                                input_token_count=3000,
                                completion_token_count=300,
                                cost_usd=7.5,
                            )
                        ],
                    ),
                    DumpNS(
                        execution_id=foreign_id,
                        execution_type="trajectory",
                        agent="heron",
                        cost_usd=50.0,
                        input_token_count=20000,
                        completion_token_count=2000,
                        by_model=[
                            DumpNS(
                                model="gpt-6.2-sol",
                                input_token_count=20000,
                                completion_token_count=2000,
                                cost_usd=50.0,
                            )
                        ],
                    ),
                ],
            )

    fake = SiblingTreeFake()
    dest = tmp_path / "scoped_usage"
    agent = _agent(fake, tmp_path, complete_log_dir=dest)
    run = run_artifact(kosmos_test_artifact(), agent, run_id="scoped1")
    assert run.usage is not None
    assert run.usage.cost is not None
    assert run.usage.cost.amount == pytest.approx(10.0)
    assert run.usage.cost.attribution_scope == "session_and_this_project"
    assert run.usage.child_cost is not None
    assert run.usage.child_cost.amount == pytest.approx(7.5)
    assert run.usage.extra["persona_tree_remainder_usd"] == pytest.approx(57.5)

    # Scoped child_tokens must reflect only this-project children (3000/300), not persona tree.
    assert run.usage.child_tokens is not None
    assert run.usage.child_tokens.input == 3000
    assert run.usage.child_tokens.output == 300

    # Scoped by_model must reconcile with cost_usd (10.0), excluding foreign_id (50.0).
    assert run.usage.by_model
    model_cost = sum(
        m.cost.amount for m in run.usage.by_model if m.cost and m.cost.amount is not None
    )
    assert model_cost == pytest.approx(10.0)
    assert sum(m.tokens.input for m in run.usage.by_model if m.tokens.input is not None) == 4000
    assert sum(m.tokens.output for m in run.usage.by_model if m.tokens.output is not None) == 400

    # turn_spend snapshot tokens must also be project-scoped, not persona-tree rollup.
    turn_spend = run.usage.extra.get("turn_spend")
    assert isinstance(turn_spend, dict)
    final_snap = turn_spend["turn_spend_snapshots"][-1]["spend"]["tokens"]
    assert final_snap["input_token_count"] == 1000
    assert final_snap["completion_token_count"] == 100
    assert final_snap["subagent_input_token_count"] == 3000
    assert final_snap["subagent_completion_token_count"] == 300


def test_harvest_concurrent_downloads_rate_limit_retry_and_deterministic_order(tmp_path):
    """Concurrent harvest overlaps I/O, retries 429 safely, and preserves deterministic order."""
    import threading
    import time

    tids = [f"11111111-1111-4111-8111-11111111111{i}" for i in range(4)]
    eids = [f"22222222-2222-4222-8222-22222222222{i}" for i in range(4)]
    active_lock = threading.Lock()
    active_tasks = 0
    max_active_tasks = 0
    retry_counts: dict[str, int] = {}

    class ConcurrentFake(FakeKosmos):
        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset > 0:
                return []
            return [DumpNS(task_id=tid, project_id=PROJECT, status="success") for tid in tids]

        def get_job_event_usage(self, execution_id, execution_type):
            return DumpNS(
                execution_id=SESSION,
                execution_type="session",
                input_token_count=10,
                completion_token_count=2,
                cost_usd=0.1,
                subagent_cost_usd=0.0,
                executions=[
                    DumpNS(
                        execution_id=SESSION,
                        execution_type="session",
                        agent="aries",
                        cost_usd=0.1,
                        input_token_count=10,
                        completion_token_count=2,
                        by_model=[],
                    )
                ],
            )

        def get_task(self, task_id=None, **kwargs):
            nonlocal active_tasks, max_active_tasks
            tid = str(task_id)
            with active_lock:
                active_tasks += 1
                max_active_tasks = max(max_active_tasks, active_tasks)
            try:
                time.sleep(0.03)
                if tid == tids[1]:
                    with active_lock:
                        n = retry_counts.get(tid, 0)
                        retry_counts[tid] = n + 1
                    if n == 0:
                        raise Http404(429, "rate limited")
                if tid == tids[2]:
                    raise Http404(404, "missing")
                return DumpNS(
                    status="success",
                    task_id=tid,
                    project_id=PROJECT,
                    agent_state=[],
                )
            finally:
                with active_lock:
                    active_tasks -= 1

        def list_files(self, trajectory_id):
            return []

        def search_data_storage(self, criteria=None, limit=100, offset=0, **kwargs):
            if offset > 0:
                return []
            return [
                {"id": eid, "name": f"file_{i}.json", "project_id": PROJECT}
                for i, eid in enumerate(eids)
            ]

        def get_data_storage_entry(self, entry_id):
            eid = str(entry_id)
            time.sleep(0.02)
            if eid == eids[2]:
                raise Http404(404, "entry missing")
            idx = eids.index(eid)
            return {
                "id": eid,
                "name": f"file_{idx}.json",
                "content": f'{{"idx": {idx}}}',
                "is_collection": False,
            }

    fake = ConcurrentFake()
    dest = tmp_path / "concurrent_harvest"
    man = harvest_kosmos_session(
        fake,
        dest,
        session_id=SESSION,
        project_id=PROJECT,
        max_workers=4,
        retry_backoff_s=0.0,
    )
    assert max_active_tasks >= 2
    assert retry_counts.get(tids[1]) == 2
    assert man["harvest_mode"] == "full"
    assert man["n_trajectories_fetched"] == 3
    assert man["n_project_entry_bodies"] == 3
    # Errors must be deterministically recorded for the two 404 targets, not the retried 429.
    task_errs = [e for e in man["errors"] if e["op"] == "get_task"]
    assert [e["id"] for e in task_errs] == [tids[2]]
    entry_errs = [e for e in man["errors"] if e["op"] == "get_data_storage_entry"]
    assert [e["id"] for e in entry_errs] == [eids[2]]
    # Paths preserve deterministic order for trajectories and entries.
    traj_paths = [p for p in man["paths"] if p.startswith("trajectories/")]
    assert traj_paths == [
        f"trajectories/{tids[0]}.json",
        f"trajectories/{tids[1]}.json",
        f"trajectories/{tids[3]}.json",
    ]


def test_harvest_slim_mode_skips_trajectories_and_non_required_entries(tmp_path):
    """Slim harvest skips trajectory bodies and non-required entries, keeping handoff + usage."""
    fetched_tasks: list[str] = []
    fetched_entries: list[str] = []

    class SlimFake(FakeKosmos):
        def get_task(self, task_id=None, **kwargs):
            fetched_tasks.append(str(task_id))
            raise AssertionError("slim harvest must not fetch trajectory bodies")

        def search_data_storage(self, criteria=None, limit=100, offset=0, **kwargs):
            if offset > 0:
                return []
            return [
                {"id": "entry-handoff", "name": "handoff.json", "project_id": PROJECT},
                {"id": "entry-out", "name": "out.json", "project_id": PROJECT},
                {"id": "entry-scratch", "name": "intermediate_dump.csv", "project_id": PROJECT},
            ]

        def get_data_storage_entry(self, entry_id):
            eid = str(entry_id)
            fetched_entries.append(eid)
            names = {
                "entry-handoff": "handoff.json",
                "entry-out": "out.json",
                "entry-scratch": "intermediate_dump.csv",
            }
            return {
                "id": eid,
                "name": names[eid],
                "content": '{"ok": true}',
                "is_collection": False,
            }

    fake = SlimFake()
    dest = tmp_path / "slim_harvest"
    man = harvest_kosmos_session(
        fake,
        dest,
        session_id=SESSION,
        project_id=PROJECT,
        harvest_mode="slim",
        signed_url_names={"handoff.json", "out.json"},
    )
    assert fetched_tasks == []
    assert fetched_entries == ["entry-handoff", "entry-out"]
    assert man["harvest_mode"] == "slim"
    assert man["n_trajectories_fetched"] == 0
    assert man["n_project_search_hits"] == 3
    assert man["n_project_entry_bodies"] == 2
    assert (dest / "usage_session.json").is_file()
    assert (dest / "files/project_search.json").is_file()
    assert (dest / "files/project_entries/entry-handoff.json").is_file()
    assert not (dest / "files/project_entries/entry-scratch.json").exists()

    with pytest.raises(ValueError, match="harvest_mode"):
        harvest_kosmos_session(
            fake, dest, session_id=SESSION, project_id=PROJECT, harvest_mode="bogus"
        )


def test_harvest_bounds_to_this_project_without_fetching_foreign_persona_executions(tmp_path):
    foreign_ids = [f"99990000-0000-0000-0000-{i:012d}" for i in range(50)]

    class SharedPersonaClient(FakeKosmos):
        def get_tasks(self, project_id=None, limit=50, offset=0, **kwargs):
            if offset:
                return []
            return [
                {"id": CHILD, "status": "success"},
                {"id": MISSING, "status": "failed"},
            ]

        def get_job_event_usage(self, execution_id, execution_type):
            rows = [
                DumpNS(
                    execution_id=SESSION,
                    execution_type="session",
                    agent="aries",
                    cost_usd=0.25,
                    input_token_count=100,
                    completion_token_count=20,
                    by_model=[],
                ),
                DumpNS(
                    execution_id=CHILD,
                    execution_type="trajectory",
                    agent="heron",
                    cost_usd=0.10,
                    input_token_count=50,
                    completion_token_count=10,
                    by_model=[],
                ),
                *(
                    DumpNS(
                        execution_id=fid,
                        execution_type="trajectory",
                        agent="heron",
                        cost_usd=1.00,
                        input_token_count=1000,
                        completion_token_count=100,
                        by_model=[],
                    )
                    for fid in foreign_ids
                ),
            ]
            return DumpNS(
                execution_id=SESSION,
                execution_type="session",
                input_token_count=100,
                completion_token_count=20,
                cost_usd=0.25,
                subagent_cost_usd=50.10,
                executions=rows,
            )

    fake = SharedPersonaClient()
    dest = tmp_path / "bounded_harvest"
    man = harvest_kosmos_session(
        fake,
        dest,
        session_id=SESSION,
        project_id=PROJECT,
        run_id="bounded",
        history=True,
    )
    # Never issue get_task for any of the 50 foreign persona executions.
    assert set(fake.task_calls) == {CHILD, MISSING}
    assert set(man["foreign_execution_ids"]) == set(foreign_ids)
    assert (dest / f"trajectories/{CHILD}.json").is_file()
    assert (dest / f"trajectories/{CHILD}.history.json").is_file()
    assert not any((dest / f"trajectories/{fid}.json").exists() for fid in foreign_ids)
    # A 404 on a task that IS in get_tasks(PROJECT) is still recorded in errors.
    assert any(e["id"] == MISSING and e["status"] == 404 for e in man["errors"])
