"""Edison job as a Kestrel agent under test.

``edison-client`` is imported only when constructing a live client. Tests pass a fake
object with ``create_task`` / ``get_task`` / ``get_job_event_usage``. This adapter does
not retry ``create_task`` (the real SDK may; that can double-submit), and does not treat
builder ``eff.*`` spend as AUT usage. On USD cap or timeout it calls ``cancel_task`` once
on the trajectory id (not a hard preempt of an in-flight token stream).

Kosmos is not a ``JobNames`` value in edison-client 0.18.0. Historical DTO Aries/Heron
runs are recovered with GET ``get_session`` / ``get_job_event_usage`` / ``get_task`` /
``get_conversation`` (see ``docs/usage.md``). This adapter still only *submits*
``create_task`` jobs; it does not call ``send_chat_message``.
"""

from __future__ import annotations

import json
import time
from contextlib import suppress
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from kestrel.execution.attachments import query_context
from kestrel.execution.runner import AgentIncomplete
from kestrel.integrations.edison_usage import execution_type_arg, snapshot_from_job_event_usage
from kestrel.integrations.kosmos_logs import usage_has_posted
from kestrel.integrations.sql_usage import SqlUsageCollector, poll_sql_usage, sql_usd_cap_tripped
from kestrel.models import AgentResponse, TaskInput, ToolCallRecord, UsageQuery, UsageSnapshot
from kestrel.usage.collect import UsageCollector
from kestrel.usage.watch import BudgetThresholds, WatchStatus, evaluate_budget

# Aliases from edison-client 0.18.0 ``JobNames``. Custom deployed jobs pass through as-is.
_JOB_NAME_ALIASES = {
    "LITERATURE": "job-futurehouse-paperqa3",
    "LITERATURE_HIGH": "job-futurehouse-paperqa3-high",
    "ANALYSIS": "job-futurehouse-data-analysis-crow-high",
    "MOLECULES": "job-futurehouse-data-analysis-molecules",
    "PRECEDENT": "job-futurehouse-paperqa3-precedent",
    "CROW": "job-futurehouse-paperqa3",
    "FALCON": "job-futurehouse-paperqa3",
    "OWL": "job-futurehouse-paperqa3-precedent",
    "DUMMY": "job-futurehouse-dummy-env",
    "PHOENIX": "job-futurehouse-phoenix",
    "FINCH": "job-futurehouse-data-analysis-crow-high",
}

_TERMINAL = frozenset({"success", "fail", "cancelled", "truncated"})
_FAILED = frozenset({"fail", "cancelled", "truncated"})


@runtime_checkable
class EdisonTaskClient(Protocol):
    def create_task(self, task_data: Any, files: list[str] | None = None) -> Any: ...

    def get_task(self, task_id: str | None = None, **kwargs: Any) -> Any: ...


def resolve_job_name(name: str) -> str:
    key = name.strip()
    return _JOB_NAME_ALIASES.get(key.upper(), key)


def render_edison_query(task: TaskInput) -> str:
    parts = [task.prompt]
    ctx = query_context(task)
    if ctx:
        parts.append("Context:\n" + json.dumps(ctx, indent=1, sort_keys=True))
    if task.options:
        parts.append(
            "Options:\n" + "\n".join(f"{chr(65 + i)}. {o}" for i, o in enumerate(task.options))
        )
    return "\n\n".join(parts)


def _status(value: Any) -> str:
    if hasattr(value, "value"):
        value = value.value
    return str(value or "").strip().lower()


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "value"):
        return str(value.value)
    return str(value)


def _answer_from_response(resp: Any) -> str:
    for attr in ("formatted_answer", "answer", "task_summary"):
        text = getattr(resp, attr, None)
        if isinstance(text, str) and text.strip():
            return text
    return ""


def _drop_empty(meta: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in meta.items() if v is not None and v != ""}


def _agent_state_len(resp: Any) -> int | None:
    state = getattr(resp, "agent_state", None)
    if isinstance(state, list):
        return len(state)
    if state is None:
        return None
    return 1


def _tool_call_records(raw: Any) -> list[ToolCallRecord]:
    out: list[ToolCallRecord] = []
    if not raw:
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else {}
        name = item.get("name") or fn.get("name")
        if not name:
            continue
        args = item.get("arguments")
        if not isinstance(args, dict):
            args = fn.get("arguments") if isinstance(fn.get("arguments"), dict) else {}
        out.append(ToolCallRecord(name=str(name), arguments=args))
    return out


def response_from_edison_task(resp: Any) -> AgentResponse:
    """Map a ``get_task`` payload onto ``AgentResponse`` without a ``trace`` field.

    Heron verbose tasks observed 2026-11-17 had ``task_summary`` and ``agent_state``
    (step list) but no ``answer`` / ``formatted_answer`` / ``session_id`` / ``tool_history``.
    Nested ``environment_frame.state`` is not copied (can contain paper-scale text).
    """
    n_state = _agent_state_len(resp)
    meta = _drop_empty(
        {
            "edison_job_name": _as_str(getattr(resp, "job_name", None)),
            "edison_status": _status(getattr(resp, "status", None)) or None,
            "trajectory_id": _as_str(getattr(resp, "task_id", None) or getattr(resp, "id", None)),
            "project_id": _as_str(getattr(resp, "project_id", None)),
            "session_id": _as_str(getattr(resp, "session_id", None)),
            "task_id": _as_str(getattr(resp, "task_id", None)),
            "agent_state_len": n_state,
            "trace_fetched": bool(n_state),
            "has_tool_history": getattr(resp, "tool_history", None) is not None,
            "started_at": _as_str(getattr(resp, "started_at", None)),
        }
    )
    return AgentResponse(answer=_answer_from_response(resp), metadata=meta)


def response_from_edison_conversation(conv: Any) -> AgentResponse:
    """Map one ``get_conversation`` page. Assistant text on the page may be empty."""
    msgs = getattr(conv, "messages", None) or []
    answers: list[str] = []
    tool_calls: list[ToolCallRecord] = []
    for msg in msgs:
        data = msg.model_dump() if hasattr(msg, "model_dump") else dict(msg)
        role = data.get("role")
        content = data.get("content")
        if role == "assistant" and isinstance(content, str) and content.strip():
            answers.append(content)
        tool_calls.extend(_tool_call_records(data.get("tool_calls")))
    return AgentResponse(
        answer=answers[-1] if answers else "",
        tool_calls=tool_calls,
        metadata=_drop_empty(
            {
                "session_id": _as_str(getattr(conv, "session_id", None)),
                "n_messages": len(msgs),
                "conversation_page": True,
                "has_more": bool(getattr(conv, "has_more", False)),
            }
        ),
    )


def _uuid_or_str(value: str) -> Any:
    try:
        return UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return value


class EdisonAgentUnderTest:
    """Submit one Edison job per ``TaskInput`` and map the result to ``AgentResponse``.

    Long-running. ``max_concurrency = 1`` so the runner will not open several paid jobs
    at once. Timeouts and USD caps call ``cancel_task`` once on the trajectory id, then
    raise ``AgentIncomplete`` unless the provider status is already ``cancelled``.
    Usage is attached via ``get_job_event_usage``; parent and subagent totals stay
    unsummed (see ``edison_usage``). Mid-run zeros do not trip a USD cap unless
    ``cancel_while_usage_unposted`` is set (unknown is not under-budget).
    """

    max_concurrency = 1

    def __init__(
        self,
        client: EdisonTaskClient,
        *,
        job_name: str = "LITERATURE",
        name: str | None = None,
        version: str = "edison-client",
        timeout_s: float = 600.0,
        poll_interval_s: float = 5.0,
        min_runtime_s: float = 0.0,
        environment_config: dict[str, Any] | None = None,
        execution_type: str = "trajectory",
        usd_cap: float | None = None,
        budget: BudgetThresholds | None = None,
        cancel_while_usage_unposted: bool = False,
        sql_usage: bool | UsageCollector = False,
        sleep: Any = time.sleep,
        monotonic: Any = time.monotonic,
    ):
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if poll_interval_s < 0:
            raise ValueError("poll_interval_s must be >= 0")
        self.client = client
        self.job_name = resolve_job_name(job_name)
        self.name = name or f"edison:{self.job_name}"
        self.version = version
        self.timeout_s = timeout_s
        self.poll_interval_s = poll_interval_s
        self.min_runtime_s = max(0.0, float(min_runtime_s))
        self.environment_config = environment_config
        self.execution_type = execution_type
        self.usd_cap = usd_cap
        if budget is not None:
            self.budget = budget
        elif usd_cap is not None:
            self.budget = BudgetThresholds(max_usd=usd_cap)
        else:
            self.budget = None
        self.cancel_while_usage_unposted = bool(cancel_while_usage_unposted)
        self._sleep = sleep
        self._monotonic = monotonic
        self.usage_query = UsageQuery(provider="edison", execution_type=execution_type)
        self.last_usage: UsageSnapshot | None = None
        self._sql_usage = SqlUsageCollector() if sql_usage is True else sql_usage or None
        self._last_sql_usage: UsageSnapshot | None = None
        self.last_trajectory_id: str | None = None
        self._id_extra: dict[str, Any] = {}
        self._cancel_attempts: list[dict[str, Any]] = []
        self._stop_reason: str | None = None

    @classmethod
    def from_env(cls, **kwargs: Any) -> EdisonAgentUnderTest:
        """Build a live ``EdisonClient`` from ``EDISON_PLATFORM_API_KEY``. Not for tests."""
        from kestrel.envfile import load_kestrel_env

        load_kestrel_env()
        try:
            from edison_client import EdisonClient
        except ImportError as exc:
            raise ImportError(
                "Edison AUT requires the [edison] extra: pip install 'fhkestrel[edison]'"
            ) from exc
        kwargs.pop("client", None)
        return cls(client=EdisonClient(), **kwargs)

    def _over_usd_cap(self, usage: Any) -> bool:
        cap = self.usd_cap
        if cap is None and self.budget is not None:
            cap = self.budget.max_usd
        if cap is None or usage is None:
            return False
        parent = getattr(usage, "cost_usd", None)
        child = getattr(usage, "subagent_cost_usd", None)
        for amount in (parent, child):
            if amount is not None and amount > cap:
                return True
        for ex in getattr(usage, "executions", None) or []:
            usd = ex.get("cost_usd") if isinstance(ex, dict) else getattr(ex, "cost_usd", None)
            if usd is not None and usd > cap:
                return True
        return False

    def _budget_tripped(self, usage: Any, elapsed: float) -> bool:
        cap = self.usd_cap if self.usd_cap is not None else (
            self.budget.max_usd if self.budget else None
        )
        if self._over_usd_cap(usage) or sql_usd_cap_tripped(self._last_sql_usage, cap):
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

    def _task_status(self, trajectory_id: str) -> str:
        getter = getattr(self.client, "get_task", None)
        if getter is None:
            return ""
        try:
            resp = getter(trajectory_id, lite=True)
        except Exception:
            return ""
        return _status(getattr(resp, "status", None))

    def _cancel_inflight(self, trajectory_id: str, *, reason: str) -> None:
        if self._cancel_attempts:
            return
        self._stop_reason = reason
        fn = getattr(self.client, "cancel_task", None)
        if fn is None:
            self._cancel_attempts.append(
                {
                    "id": trajectory_id,
                    "op": "cancel_task",
                    "detail": "cancel_task not implemented on client",
                    "reason": reason,
                }
            )
            return
        try:
            returned = fn(trajectory_id)
            after = self._task_status(trajectory_id)
            self._cancel_attempts.append(
                {
                    "id": trajectory_id,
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
                    "id": trajectory_id,
                    "op": "cancel_task",
                    "status": code if isinstance(code, int) else None,
                    "detail": f"{type(exc).__name__}: {exc}",
                    "reason": reason,
                }
            )

    def run(self, task: TaskInput) -> AgentResponse:
        payload: dict[str, Any] = {
            "name": self.job_name,
            "query": render_edison_query(task),
        }
        if self.environment_config is not None:
            payload["runtime_config"] = {"environment_config": self.environment_config}
        trajectory_id = str(self.client.create_task(payload))
        self.last_trajectory_id = trajectory_id
        self._set_query(task, trajectory_id=trajectory_id)
        deadline = self._monotonic() + self.timeout_s
        started = self._monotonic()
        last = None
        status = ""
        usage = None
        timed_out = False
        while self._monotonic() < deadline:
            last = self.client.get_task(trajectory_id, lite=True)
            status = _status(getattr(last, "status", None))
            usage = self._refresh_usage()
            elapsed = self._monotonic() - started
            if status in _TERMINAL:
                last = self.client.get_task(trajectory_id, lite=False)
                status = _status(getattr(last, "status", None))
                break
            if self._budget_tripped(usage, elapsed):
                self._cancel_inflight(trajectory_id, reason="budget_cap")
                last = self.client.get_task(trajectory_id, lite=True)
                status = _status(getattr(last, "status", None))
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
            self._cancel_inflight(trajectory_id, reason="timeout")
            last = self.client.get_task(trajectory_id, lite=True)
            status = _status(getattr(last, "status", None))
        self._record_ids(last, task, trajectory_id)
        self._refresh_usage()
        meta = {
            "edison_job_name": self.job_name,
            "edison_status": status,
            "trajectory_id": trajectory_id,
            "project_id": _as_str(getattr(last, "project_id", None)) if last is not None else None,
            "session_id": _as_str(getattr(last, "session_id", None)) if last is not None else None,
            "task_id": _as_str(getattr(last, "task_id", None)) if last is not None else None,
            "stop_reason": self._stop_reason,
            "cancel_n_attempts": len(self._cancel_attempts),
            "cancel_returned": (
                self._cancel_attempts[0].get("returned") if self._cancel_attempts else None
            ),
            "cancel_status_after": (
                self._cancel_attempts[0].get("status_after") if self._cancel_attempts else None
            ),
            "usd_cap_reached": self._stop_reason == "budget_cap",
        }
        if self._stop_reason:
            raise AgentIncomplete(
                f"edison task {trajectory_id} still {status or 'non-terminal'} "
                f"stop={self._stop_reason} "
                f"cancel_task attempts={len(self._cancel_attempts)} "
                f"returned={meta.get('cancel_returned')} "
                f"status_after={meta.get('cancel_status_after')}"
            )
        if status in _FAILED:
            raise RuntimeError(f"edison task {trajectory_id} ended with status {status}")
        if last is None:
            raise AgentIncomplete(f"edison task {trajectory_id} produced no get_task payload")
        mapped = response_from_edison_task(last)
        mapped.metadata.update(_drop_empty(meta))
        return mapped

    def _set_query(self, task: TaskInput, *, trajectory_id: str) -> None:
        self.usage_query = UsageQuery(
            task_id=task.task_id,
            execution_id=trajectory_id,
            execution_type=self.execution_type,
            provider="edison",
            model=self.job_name,
        )

    def _record_ids(self, resp: Any, task: TaskInput, trajectory_id: str) -> None:
        tid = _as_str(getattr(resp, "task_id", None)) or trajectory_id
        self._set_query(task, trajectory_id=tid)
        extra_sid = _as_str(getattr(resp, "session_id", None))
        extra_pid = _as_str(getattr(resp, "project_id", None))
        if extra_sid or extra_pid:
            # UsageQuery has no session/project fields; keep them on last_usage.extra later.
            self._id_extra = {"session_id": extra_sid, "project_id": extra_pid}
        else:
            self._id_extra = {}

    def _refresh_usage(self) -> Any:
        eid = self.usage_query.execution_id
        getter = getattr(self.client, "get_job_event_usage", None)
        response = None
        if eid and getter is not None:
            with suppress(Exception):
                response = getter(
                    _uuid_or_str(eid), execution_type_arg(self.usage_query.execution_type)
                )
        api = (
            snapshot_from_job_event_usage(response, query=self.usage_query)
            if response is not None else None
        )
        if self._sql_usage is not None:
            self._last_sql_usage = poll_sql_usage(self._sql_usage, self.usage_query, api)
        snap = api or self._last_sql_usage
        if snap is None:
            return None
        extra = dict(snap.extra)
        if api is not None and self._sql_usage is not None:
            extra["sql_usage"] = (
                self._last_sql_usage.model_dump(mode="json")
                if self._last_sql_usage is not None else None
            )
        extra.update(getattr(self, "_id_extra", {}))
        extra["job_name"] = self.job_name
        extra["stop_reason"] = self._stop_reason
        extra["cancel_n_attempts"] = len(self._cancel_attempts)
        self.last_usage = snap.model_copy(update={"extra": extra})
        return response
