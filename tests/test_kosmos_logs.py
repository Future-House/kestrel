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
    assert man["cost_usd"]["subagent_scope"] == "persona_tree_remainder_not_this_session"
    assert man["cost_usd"]["session_and_this_project"] == pytest.approx(0.3)
    assert man["cost_usd"]["this_project_children"] == pytest.approx(0.2)
    assert any(e["id"] == MISSING and e["status"] == 404 for e in man["errors"])
    assert any(e["id"] == SESSION and e["op"] == "get_task" for e in man["errors"])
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
    assert run.usage.child_tokens.input is None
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
            # Parent project has no direct trajectories; sub_proj_1 lists sub_traj_1.
            if str(project_id) == sub_proj_1:
                return [DumpNS(id=sub_traj_1, project_id=sub_proj_1, status="success")]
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
