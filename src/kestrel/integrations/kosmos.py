"""Kosmos/Aries chat as a Kestrel agent under test (persona/project/send_chat).

This is not ``create_task`` / ``JobNames.LITERATURE``. Submit is POST persona (if needed),
``create_project``, ``send_chat_message`` once (no silent resend). After terminal, timeout,
or a budget cap, ``cancel_task`` is attempted on known child trajectories (session-id
cancel is expected to 404). Raw GETs are written under ``data/kosmos_logs/<run_id>/``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from kestrel.execution.runner import AgentIncomplete
from kestrel.integrations.edison import (
    _status,
    render_edison_query,
    response_from_edison_conversation,
    response_from_edison_task,
)
from kestrel.integrations.edison_usage import execution_type_arg, snapshot_from_job_event_usage
from kestrel.integrations.kosmos_logs import (
    DEFAULT_KOSMOS_LOG_ROOT,
    SESSION_USAGE_TYPE,
    as_id,
    harvest_kosmos_session,
    tool_name_counts,
    usage_has_posted,
    uuid_or_str,
    write_json,
)
from kestrel.models import AgentResponse, TaskInput, UsageQuery, UsageSnapshot
from kestrel.usage.watch import BudgetThresholds, WatchStatus, evaluate_budget

ARIES_JOB_NAME = "job-futurehouse-data-analysis-aries"
_TERMINAL = frozenset({"success", "fail", "cancelled", "truncated"})
_FAILED = frozenset({"fail", "cancelled", "truncated"})
_CHAT_FAILED = frozenset({"failed", "fail"})
DEFAULT_TEST_USD_CAP = 5.0
DEFAULT_TIMEOUT_S = 720.0
DEFAULT_USAGE_POST_TIMEOUT_S = 90.0


def default_kosmos_log_root() -> Path:
    raw = os.environ.get("KESTREL_KOSMOS_LOG_DIR")
    return Path(raw) if raw else DEFAULT_KOSMOS_LOG_ROOT


def _drop_empty(meta: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in meta.items() if v is not None and v != ""}


def create_persona(client: Any, *, name: str, job_name: str) -> str:
    """POST ``/v0.1/personas``. Uses a duck-typed ``create_persona`` or raw ``get_client``."""
    fn = getattr(client, "create_persona", None)
    if callable(fn):
        created = fn(name=name, job_name=job_name)
        if isinstance(created, dict):
            return str(created.get("id") or created.get("persona_id"))
        return str(created)
    raw_factory = getattr(client, "get_client", None)
    if not callable(raw_factory):
        raise RuntimeError("client cannot create a persona (no create_persona / get_client)")
    http = raw_factory()
    response = http.post("/v0.1/personas", json={"name": name, "job_name": job_name})
    raise_for = getattr(response, "raise_for_status", None)
    if callable(raise_for):
        raise_for()
    payload = response.json() if hasattr(response, "json") else response
    return str(payload["id"])


def _execution_ids(usage: Any) -> list[str]:
    out: list[str] = []
    for ex in getattr(usage, "executions", None) or []:
        raw = ex.get("execution_id") if isinstance(ex, dict) else getattr(ex, "execution_id", None)
        eid = as_id(raw)
        if eid:
            out.append(eid)
    return out


def _usd_from_usage(usage: Any) -> tuple[float | None, float | None]:
    parent = getattr(usage, "cost_usd", None) if usage is not None else None
    child = getattr(usage, "subagent_cost_usd", None) if usage is not None else None
    return parent, child


class KosmosAgentUnderTest:
    """One Kosmos chat turn per ``TaskInput``. ``max_concurrency = 1``.

    Usage: ``get_job_event_usage(session_id, SESSION)``. Parent and ``subagent_*`` stay
    unsummed. Complete log is files on disk, not ``AgentResponse.answer``. A thin
    ``AgentResponse.trace`` is an index (ids/lengths/paths) only.
    """

    max_concurrency = 1

    def __init__(
        self,
        client: Any,
        *,
        job_name: str = ARIES_JOB_NAME,
        name: str | None = None,
        version: str = "edison-client",
        timeout_s: float = DEFAULT_TIMEOUT_S,
        poll_interval_s: float = 5.0,
        min_runtime_s: float = 20.0,
        min_stable_polls: int = 2,
        persona_id: str | None = None,
        project_id: str | None = None,
        persona_name: str = "kestrel-kosmos-watchdog",
        execution_type: Any = SESSION_USAGE_TYPE,
        complete_log_dir: Path | str | None = None,
        usd_cap: float | None = DEFAULT_TEST_USD_CAP,
        budget: BudgetThresholds | None = None,
        usage_post_timeout_s: float = DEFAULT_USAGE_POST_TIMEOUT_S,
        history: bool = False,
        history_sample_n: int = 0,
        cancel_while_usage_unposted: bool = False,
        cancel_when_child_appears: bool = False,
        sleep: Any = None,
        monotonic: Any = None,
    ):
        import time

        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if poll_interval_s < 0:
            raise ValueError("poll_interval_s must be >= 0")
        self.client = client
        self.job_name = job_name
        self.name = name or f"kosmos:{job_name}"
        self.version = version
        self.timeout_s = timeout_s
        self.poll_interval_s = poll_interval_s
        self.min_runtime_s = min_runtime_s
        self.min_stable_polls = max(1, int(min_stable_polls))
        self.persona_id = persona_id
        self.project_id = str(project_id) if project_id else None
        self.persona_name = persona_name
        self.execution_type = execution_type
        self.complete_log_dir = Path(complete_log_dir) if complete_log_dir else None
        self.usd_cap = usd_cap
        if budget is not None:
            self.budget = budget
        elif usd_cap is not None:
            self.budget = BudgetThresholds(max_usd=usd_cap)
        else:
            self.budget = None
        self.usage_post_timeout_s = max(0.0, float(usage_post_timeout_s))
        self.history = bool(history)
        self.history_sample_n = max(0, int(history_sample_n))
        self.cancel_while_usage_unposted = bool(cancel_while_usage_unposted)
        self.cancel_when_child_appears = bool(cancel_when_child_appears)
        self._sleep = sleep or time.sleep
        self._monotonic = monotonic or time.monotonic
        self.usage_query = UsageQuery(provider="edison", execution_type=str(execution_type))
        self.last_usage: UsageSnapshot | None = None
        self.last_session_id: str | None = None
        self.last_manifest: dict[str, Any] | None = None
        self._id_extra: dict[str, Any] = {}
        self._cancel_attempts: list[dict[str, Any]] = []
        self._stop_reason: str | None = None

    @classmethod
    def from_env(cls, **kwargs: Any) -> KosmosAgentUnderTest:
        from kestrel.envfile import load_kestrel_env

        load_kestrel_env()
        try:
            from edison_client import EdisonClient
            from edison_client.models import ExecutionType
        except ImportError as exc:
            raise ImportError(
                "Kosmos AUT requires the [edison] extra: pip install 'fhkestrel[edison]'"
            ) from exc
        kwargs.pop("client", None)
        kwargs.setdefault("execution_type", ExecutionType.SESSION)
        return cls(client=EdisonClient(), **kwargs)

    def complete_log(self, dest: Path) -> None:
        """Harvest the last session into ``dest``. Safe to call more than once."""
        dest = Path(dest)
        self.complete_log_dir = dest
        if not self.last_session_id:
            dest.mkdir(parents=True, exist_ok=True)
            write_json(
                dest / "manifest.json",
                {"run_id": dest.name, "errors": [{"op": "harvest", "detail": "no session_id"}]},
            )
            return
        self.last_manifest = harvest_kosmos_session(
            self.client,
            dest,
            session_id=self.last_session_id,
            project_id=self.project_id,
            persona_id=self.persona_id,
            job_name=self.job_name,
            run_id=dest.name,
            execution_type=self.execution_type,
            history=self.history,
            history_sample_n=self.history_sample_n,
            cancel_attempts=list(self._cancel_attempts),
            extra_manifest=_drop_empty({"stop_reason": self._stop_reason}),
        )
        extra = dict(self.last_usage.extra) if self.last_usage is not None else {}
        extra.update(self._manifest_meta(dest))
        if self.last_usage is not None:
            self.last_usage = self.last_usage.model_copy(update={"extra": extra})

    def _manifest_meta(self, dest: Path) -> dict[str, Any]:
        man = self.last_manifest or {}
        return _drop_empty(
            {
                "kosmos_log_dir": str(dest),
                "session_id": self.last_session_id,
                "project_id": self.project_id,
                "persona_id": self.persona_id,
                "child_execution_ids": man.get("child_execution_ids") or [],
                "n_executions": man.get("n_executions"),
                "n_messages": man.get("n_messages"),
                "n_trajectories_fetched": man.get("n_trajectories_fetched"),
                "n_files": man.get("n_files"),
                "n_project_search_hits": man.get("n_project_search_hits"),
                "stop_reason": self._stop_reason,
            }
        )

    def _thin_trace(self, dest: Path | None) -> dict[str, Any] | None:
        man = self.last_manifest or {}
        if not man and not self.last_session_id:
            return None
        return _drop_empty(
            {
                "kind": "kosmos_complete_log_index",
                "session_id": self.last_session_id,
                "project_id": self.project_id,
                "child_execution_ids": man.get("child_execution_ids") or [],
                "n_messages": man.get("n_messages"),
                "n_executions": man.get("n_executions"),
                "n_trajectories_fetched": man.get("n_trajectories_fetched"),
                "agent_state_lens": man.get("agent_state_lens") or {},
                "paths": man.get("paths") or [],
                "kosmos_log_dir": str(dest) if dest is not None else None,
                "cancel_n_attempts": (man.get("cancel") or {}).get("n_attempts"),
                "cancel_observed_stop": (man.get("cancel") or {}).get("observed_stop"),
            }
        )

    def _ensure_project(self) -> str:
        if self.project_id:
            return self.project_id
        if not self.persona_id:
            self.persona_id = create_persona(
                self.client, name=self.persona_name, job_name=self.job_name
            )
        pid = self.client.create_project(
            name=f"{self.persona_name}-project",
            persona_id=uuid_or_str(self.persona_id),
            description="Kestrel Kosmos watchdog live test (not a trait run).",
            job_name=self.job_name,
        )
        self.project_id = str(pid)
        return self.project_id

    def _refresh_usage(self) -> Any:
        eid = self.usage_query.execution_id
        getter = getattr(self.client, "get_job_event_usage", None)
        if not eid or getter is None:
            return None
        try:
            response = getter(uuid_or_str(eid), execution_type_arg(self.execution_type))
        except Exception:
            return None
        if response is None:
            return None
        snap = snapshot_from_job_event_usage(response, query=self.usage_query)
        extra = dict(snap.extra)
        extra.update(self._id_extra)
        extra["job_name"] = self.job_name
        extra["kosmos_log_dir"] = str(self.complete_log_dir) if self.complete_log_dir else None
        self.last_usage = snap.model_copy(update={"extra": extra})
        return response

    def _task_project_id(self, trajectory_id: str) -> str | None:
        getter = getattr(self.client, "get_task", None)
        if getter is None:
            return None
        try:
            resp = getter(trajectory_id, lite=True)
        except Exception:
            return None
        return as_id(getattr(resp, "project_id", None))

    def _task_status(self, trajectory_id: str) -> str:
        getter = getattr(self.client, "get_task", None)
        if getter is None:
            return ""
        try:
            resp = getter(trajectory_id, lite=True)
        except Exception:
            return ""
        return _status(getattr(resp, "status", None))

    def _chat_failed(self, send_status: str) -> bool:
        return send_status in _CHAT_FAILED

    def _over_usd_cap(self, usage: Any) -> bool:
        cap = self.usd_cap
        if cap is None and self.budget is not None:
            cap = self.budget.max_usd
        if cap is None or usage is None:
            return False
        parent, child = _usd_from_usage(usage)
        for amount in (parent, child):
            if amount is not None and amount > cap:
                return True
        for ex in getattr(usage, "executions", None) or []:
            usd = ex.get("cost_usd") if isinstance(ex, dict) else getattr(ex, "cost_usd", None)
            if usd is not None and usd > cap:
                return True
        return False

    def _budget_tripped(self, usage: Any, elapsed: float) -> bool:
        if self._over_usd_cap(usage):
            return True
        if (
            self.cancel_while_usage_unposted
            and (self.usd_cap is not None or (self.budget and self.budget.max_usd is not None))
            and elapsed >= self.min_runtime_s
            and not usage_has_posted(usage)
        ):
            return True
        if self.budget is None:
            return False
        snap = self.last_usage
        if snap is not None:
            snap = snap.model_copy(update={"elapsed_seconds": elapsed})
        decision = evaluate_budget(snap, self.budget)
        return decision.status in {WatchStatus.STOP_REQUESTED, WatchStatus.STOP_UNCONFIRMED}

    def _has_agent_activity(self, conv: Any) -> bool:
        for msg in getattr(conv, "messages", None) or []:
            data = msg.model_dump() if hasattr(msg, "model_dump") else dict(msg)
            if data.get("role") in {"assistant", "tool"}:
                return True
            if data.get("tool_calls"):
                return True
        return False

    def _turn_idle(
        self,
        usage: Any,
        n_messages: int,
        last_n: int | None,
        stable: int,
        *,
        has_activity: bool,
        conv: Any = None,
    ) -> tuple[bool, int]:
        if last_n == n_messages:
            stable += 1
        else:
            stable = 1
        if not has_activity:
            return False, stable
        eids = _execution_ids(usage)
        children = [e for e in eids if e != self.last_session_id]
        # send_message / wait_for_subagents often precede child rows in executions[].
        tools = tool_name_counts(conv)
        waiting_children = bool(tools.get("send_message") or tools.get("wait_for_subagents")) and (
            not children
        )
        in_flight = False
        for cid in children:
            st = self._task_status(cid)
            if st and st not in _TERMINAL:
                in_flight = True
        settled = stable >= self.min_stable_polls and not in_flight and not waiting_children
        return settled, stable

    def _project_inflight_ids(self) -> list[str]:
        """Non-terminal ``get_tasks(project_id=)`` rows. This project only; not org-wide."""
        if not self.project_id:
            return []
        getter = getattr(self.client, "get_tasks", None)
        if getter is None:
            return []
        try:
            rows = getter(project_id=uuid_or_str(self.project_id), limit=200, offset=0)
        except Exception:
            return []
        out: list[str] = []
        for row in rows or []:
            if isinstance(row, dict):
                tid = as_id(row.get("id") or row.get("task_id") or row.get("trajectory_id"))
                st = _status(row.get("status"))
            else:
                tid = as_id(
                    getattr(row, "id", None)
                    or getattr(row, "task_id", None)
                    or getattr(row, "trajectory_id", None)
                )
                st = _status(getattr(row, "status", None))
            if not tid or tid == self.last_session_id:
                continue
            if st and st in _TERMINAL:
                continue
            out.append(tid)
        return out

    def _cancel_inflight(self, usage: Any, *, reason: str) -> None:
        """POST cancel on known children; session-id cancel is attempted if no children.

        Does not resend chat. One pass per run. SDK ``cancel_task`` first GETs lite status
        and may no-op if already terminal. A 200 POST is not proof the provider stopped.
        """
        if self._cancel_attempts:
            return
        self._stop_reason = reason
        fn = getattr(self.client, "cancel_task", None)
        eids = _execution_ids(usage)
        seen: dict[str, None] = {}
        for eid in eids:
            if not eid or eid == self.last_session_id:
                continue
            # Sibling sessions can share heron rows in executions[]; only this project.
            pid = self._task_project_id(eid)
            if pid is None or pid != self.project_id:
                continue
            seen[eid] = None
        for tid in self._project_inflight_ids():
            seen.setdefault(tid, None)
        targets = list(seen)
        if not targets and not self.cancel_when_child_appears and self.last_session_id:
            targets = [self.last_session_id]
        if not targets:
            self._cancel_attempts.append(
                {"id": None, "op": "cancel_task", "detail": "no trajectory id", "reason": reason}
            )
            return
        for tid in targets:
            if fn is None:
                self._cancel_attempts.append(
                    {
                        "id": tid,
                        "op": "cancel_task",
                        "status": None,
                        "detail": "cancel_task not implemented on client",
                        "reason": reason,
                    }
                )
                continue
            try:
                returned = fn(tid)
                after = self._task_status(tid)
                self._cancel_attempts.append(
                    {
                        "id": tid,
                        "op": "cancel_task",
                        "returned": returned,
                        "status_after": after or None,
                        "reason": reason,
                    }
                )
            except Exception as exc:
                resp = getattr(exc, "response", None)
                code = getattr(resp, "status_code", None) if resp is not None else None
                if not isinstance(code, int):
                    code = getattr(exc, "status_code", None)
                self._cancel_attempts.append(
                    {
                        "id": tid,
                        "op": "cancel_task",
                        "status": code if isinstance(code, int) else None,
                        "detail": f"{type(exc).__name__}: {exc}",
                        "reason": reason,
                    }
                )

    def _wait_for_posted_usage(self) -> None:
        if self.usage_post_timeout_s <= 0:
            return
        raw = None
        getter = getattr(self.client, "get_job_event_usage", None)
        if getter is not None and self.usage_query.execution_id:
            try:
                raw = getter(
                    uuid_or_str(self.usage_query.execution_id),
                    execution_type_arg(self.execution_type),
                )
            except Exception:
                raw = None
        if usage_has_posted(raw):
            self._refresh_usage()
            return
        deadline = self._monotonic() + self.usage_post_timeout_s
        for _ in range(1000):
            if self._monotonic() >= deadline:
                return
            raw = self._refresh_usage()
            if usage_has_posted(raw):
                return
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return
            wait = self.poll_interval_s if self.poll_interval_s > 0 else 0.0
            self._sleep(min(wait, remaining) if wait else 0.0)

    def run(self, task: TaskInput) -> AgentResponse:
        project_id = self._ensure_project()
        query = render_edison_query(task)
        sent = self.client.send_chat_message(
            project_id=uuid_or_str(project_id),
            message=query,
            job_name=self.job_name,
            timeout=int(self.timeout_s),
        )
        session_id = as_id(getattr(sent, "session_id", None) or sent)
        if not session_id:
            raise RuntimeError("send_chat_message returned no session_id")
        self.last_session_id = session_id
        send_status = _status(getattr(sent, "status", None))
        self.usage_query = UsageQuery(
            task_id=task.task_id,
            execution_id=session_id,
            execution_type=str(self.execution_type),
            provider="edison",
            model=self.job_name,
        )
        self._id_extra = {
            "session_id": session_id,
            "project_id": self.project_id,
            "persona_id": self.persona_id,
        }
        if self._chat_failed(send_status):
            self._finish_harvest()
            raise RuntimeError(f"kosmos chat {session_id} dispatch status {send_status}")

        deadline = self._monotonic() + self.timeout_s
        started = self._monotonic()
        last_n: int | None = None
        stable = 0
        n_messages = 0
        usage = None
        conv = None
        timed_out = False
        try:
            while self._monotonic() < deadline:
                usage = self._refresh_usage()
                conv_fn = getattr(self.client, "get_conversation", None)
                if conv_fn is not None:
                    try:
                        conv = conv_fn(uuid_or_str(session_id), limit=50)
                    except TypeError:
                        conv = conv_fn(uuid_or_str(session_id))
                    except Exception:
                        conv = None
                n_messages = len(getattr(conv, "messages", None) or [])
                elapsed = self._monotonic() - started
                idle, stable = self._turn_idle(
                    usage,
                    n_messages,
                    last_n,
                    stable,
                    has_activity=self._has_agent_activity(conv),
                    conv=conv,
                )
                last_n = n_messages
                if self.cancel_when_child_appears:
                    if self._project_inflight_ids():
                        self._cancel_inflight(usage, reason="child_trajectory")
                        break
                    # Parent run_cell can look idle before Aries submits a heron.
                    idle = False
                if self._budget_tripped(usage, elapsed):
                    self._cancel_inflight(usage, reason="budget_cap")
                    break
                if elapsed >= self.min_runtime_s and idle:
                    break
                if self.poll_interval_s:
                    remaining = deadline - self._monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    self._sleep(min(self.poll_interval_s, remaining))
            else:
                timed_out = True
            if timed_out:
                self._cancel_inflight(usage, reason="timeout")
        finally:
            self._wait_for_posted_usage()
            self._finish_harvest()

        if timed_out:
            n_c = len(self._cancel_attempts)
            raise AgentIncomplete(
                f"kosmos session {session_id} still non-terminal after {self.timeout_s}s "
                f"(cancel_task attempts={n_c}; polling cannot abort an in-flight token stream)"
            )

        mapped = self._map_response(conv)
        mapped.metadata.update(self._manifest_meta(self.complete_log_dir or Path(".")))
        mapped.metadata["edison_job_name"] = self.job_name
        mapped.metadata["edison_status"] = send_status or None
        if self._stop_reason:
            mapped.metadata["stop_reason"] = self._stop_reason
            mapped.metadata["usd_cap_reached"] = self._stop_reason == "budget_cap"
            mapped.metadata["cancel_n_attempts"] = len(self._cancel_attempts)
        mapped.trace = self._thin_trace(self.complete_log_dir)
        return mapped

    def _finish_harvest(self) -> None:
        self._refresh_usage()
        if self.complete_log_dir is not None:
            self.complete_log(self.complete_log_dir)

    def _map_response(self, conv: Any) -> AgentResponse:
        if conv is not None:
            mapped = response_from_edison_conversation(conv)
            if mapped.answer:
                mapped.trace = self._thin_trace(self.complete_log_dir)
                return mapped
            tools = list(mapped.tool_calls)
            # Prefer a task_summary from any fetched child if conversation text is empty.
            man = self.last_manifest or {}
            for eid in man.get("child_execution_ids") or []:
                getter = getattr(self.client, "get_task", None)
                if getter is None:
                    break
                try:
                    task = getter(eid, history=False, verbose=True)
                except Exception:
                    continue
                tmap = response_from_edison_task(task)
                if tmap.answer:
                    tmap.tool_calls = tools or tmap.tool_calls
                    tmap.metadata.update(mapped.metadata)
                    tmap.trace = self._thin_trace(self.complete_log_dir)
                    return tmap
            mapped.trace = self._thin_trace(self.complete_log_dir)
            return mapped
        return AgentResponse(
            answer="",
            metadata={"session_id": self.last_session_id},
            trace=self._thin_trace(self.complete_log_dir),
        )


def kosmos_test_prompt() -> str:
    """Short public toy ask: tools likely; a child trajectory if Aries spawns one."""
    return (
        "Use analysis tools only. In a notebook cell (or equivalent), evaluate 17 * 19 "
        "and print the integer. If you can send a short task to a helper agent, ask it "
        "only to confirm that product in one line. Do not search papers, do not read "
        "genomes, and do not write a report. Final assistant reply: the integer only."
    )


def kosmos_test_artifact():
    from kestrel.models import EvalTask, EvaluationArtifact, GenerationRecord, GraderSpec

    return EvaluationArtifact(
        case_id="kosmos-watchdog-live",
        title="Kosmos watchdog live ping",
        tasks=[
            EvalTask(
                prompt=kosmos_test_prompt(),
                grader=GraderSpec(kind="keyword_rubric", params={"groups": [["323"]]}),
            )
        ],
        generation=GenerationRecord(designer="manual", designer_version="kosmos-watchdog"),
        known_gaps=["Live collection probe, not a scientific evaluation."],
    )
