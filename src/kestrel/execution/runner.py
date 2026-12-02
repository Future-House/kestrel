"""Framework-agnostic agent contract and artifact runner.

Any agent can be evaluated by implementing ``AgentUnderTest``: a name, a version, and
``run(TaskInput) -> AgentResponse`` (sync or async). Aviary/LDP agents are wrapped by
``kestrel.integrations``.

Client wall-clock usage is always attached. Provider token/cost collection is optional and
read-only. A budget watch may request a stop; remaining tasks are recorded as ``not_run``
and the agent run is ``incomplete`` (not scientifically complete).
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import inspect
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from string import Formatter
from typing import Protocol, runtime_checkable
from uuid import uuid4

from kestrel.execution.graders import grade
from kestrel.models import (
    AgentResponse,
    AgentRunResult,
    AgentRunStatus,
    EvalTask,
    EvaluationArtifact,
    GradeStatus,
    TaskInput,
    TaskResult,
    UsageQuery,
    UsageSnapshot,
)
from kestrel.usage.collect import UsageCollector
from kestrel.usage.timing import overlay_wall_clock, wall_clock_snapshot
from kestrel.usage.watch import BudgetThresholds, WatchStatus, evaluate_budget


class AgentIncomplete(Exception):
    """The agent did not finish this task. Remote work may still be running."""

    def __init__(self, reason: str, *, response: AgentResponse | None = None):
        super().__init__(reason)
        self.reason = reason
        self.response = response


@runtime_checkable
class AgentUnderTest(Protocol):
    name: str
    version: str

    def run(self, task: TaskInput) -> AgentResponse:  # may also be ``async def``
        ...


def task_input(task: EvalTask) -> TaskInput:
    """Project a task to what the agent may see (no reference, no grader)."""
    return TaskInput(
        task_id=task.task_id,
        prompt=task.prompt,
        context=task.context,
        options=task.options,
        family=task.family,
        available_tools=task.required_tools,
    )


async def _call(agent: AgentUnderTest, ti: TaskInput) -> AgentResponse:
    out = agent.run(ti)
    if inspect.isawaitable(out):
        out = await out
    if not isinstance(out, AgentResponse):
        raise TypeError(f"Agent returned {type(out).__name__}, expected AgentResponse")
    return out


def _agent_query(agent: AgentUnderTest) -> UsageQuery:
    extra = getattr(agent, "usage_query", None)
    if isinstance(extra, UsageQuery):
        return extra
    if isinstance(extra, dict):
        return UsageQuery.model_validate(extra)
    return UsageQuery()


def _collect(collector: UsageCollector | None, query: UsageQuery) -> UsageSnapshot | None:
    if collector is None:
        return None
    return collector.collect(query)


_LOG_ID_PART = re.compile(r"^[A-Za-z0-9._-]+$")


def complete_log_run_id(
    artifact: EvaluationArtifact | None = None,
    *,
    explicit: str | None = None,
    now: dt.datetime | None = None,
    extra_fields: Mapping[str, str] | None = None,
) -> str:
    """Relative log path under the complete-log root.

    ``explicit`` wins. Else artifact ``extra.complete_log_id`` is a format string
    whose fields come from ``case_id``, ``family``, ``utc``, ``replicate`` (default
    ``r01``), and string/number keys on the first task ``reference``. Default
    template is ``{case_id}/{utc}`` when ``case_id`` is set, otherwise a 12-char
    hex id. ``..`` is rejected.
    """
    if explicit:
        return _safe_log_relpath(explicit)
    fields = _log_id_fields(artifact, now=now, extra_fields=extra_fields)
    extra = artifact.extra if artifact is not None and isinstance(artifact.extra, dict) else {}
    template = extra.get("complete_log_id")
    if isinstance(template, str) and template.strip():
        return _safe_log_relpath(_render_log_id(template.strip(), fields))
    if fields.get("case_id"):
        return _safe_log_relpath(_render_log_id("{case_id}/{utc}", fields))
    return uuid4().hex[:12]


def _log_id_fields(
    artifact: EvaluationArtifact | None,
    *,
    now: dt.datetime | None,
    extra_fields: Mapping[str, str] | None = None,
) -> dict[str, str]:
    stamp = (now or dt.datetime.now(dt.UTC)).strftime("%Y%m%dT%H%M%SZ")
    fields: dict[str, str] = {"utc": stamp, "replicate": "r01"}
    if artifact is not None:
        fields["case_id"] = artifact.case_id or ""
        fields["artifact_id"] = artifact.artifact_id or ""
        if artifact.tasks:
            task = artifact.tasks[0]
            fields["family"] = task.family or ""
            raw = task.reference if isinstance(task.reference, dict) else {}
            for key, value in raw.items():
                if key in fields:
                    continue
                if isinstance(value, str | int | float) and not isinstance(value, bool):
                    fields[key] = str(value)
    if extra_fields:
        for key, value in extra_fields.items():
            if value:
                fields[key] = str(value)
    return fields


def _render_log_id(template: str, fields: dict[str, str]) -> str:
    names = [name for _, name, _, _ in Formatter().parse(template) if name]
    missing = [name for name in names if not fields.get(name)]
    if missing:
        raise ValueError(f"complete_log_id missing fields: {missing}")
    return template.format(**{name: fields[name] for name in names})


def _safe_log_relpath(value: str) -> str:
    parts = Path(value).parts
    if not parts or any(part in {"", ".", ".."} or not _LOG_ID_PART.match(part) for part in parts):
        raise ValueError(
            f"complete-log run_id must be a relative path of [A-Za-z0-9._-] parts: {value!r}"
        )
    return str(Path(*parts))


def _complete_log_dest(
    agent: AgentUnderTest,
    *,
    complete_log_root: Path | None,
    run_id: str | None,
    artifact: EvaluationArtifact | None = None,
    extra_fields: Mapping[str, str] | None = None,
) -> Path | None:
    hook = getattr(agent, "complete_log", None)
    if not callable(hook):
        return None
    existing = getattr(agent, "complete_log_dir", None)
    if isinstance(existing, Path) and existing:
        return existing
    if complete_log_root is None:
        complete_log_root = Path(os.environ.get("KESTREL_KOSMOS_LOG_DIR", "data/kosmos_logs"))
    rid = complete_log_run_id(artifact, explicit=run_id, extra_fields=extra_fields)
    dest = Path(complete_log_root) / rid
    dest.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(Exception):
        agent.complete_log_dir = dest  # type: ignore[attr-defined]
    return dest


def _run_complete_log(agent: AgentUnderTest, dest: Path | None) -> None:
    if dest is None:
        return
    hook = getattr(agent, "complete_log", None)
    if not callable(hook):
        return
    dest.mkdir(parents=True, exist_ok=True)
    hook(dest)


def _finish_usage(
    *,
    collector: UsageCollector | None,
    query: UsageQuery,
    started_at: str,
    ended_at: str,
    elapsed: float,
    fallback: UsageSnapshot | None = None,
) -> tuple[UsageSnapshot, list[UsageSnapshot]]:
    wall = wall_clock_snapshot(
        started_at=started_at, ended_at=ended_at, elapsed_seconds=elapsed, query=query
    )
    events: list[UsageSnapshot] = [wall]
    provider = _collect(collector, query)
    if provider is None:
        provider = fallback
    if provider is None:
        return wall, events
    events.append(provider)
    return overlay_wall_clock(provider, wall), events


async def _grade_one(agent: AgentUnderTest, task: EvalTask) -> TaskResult:
    try:
        resp = await _call(agent, task_input(task))
    except AgentIncomplete as exc:
        return TaskResult(
            task_id=task.task_id,
            status=GradeStatus.AGENT_ERROR,
            detail=f"incomplete: {exc.reason}",
            response=exc.response,
        )
    except Exception as exc:
        return TaskResult(
            task_id=task.task_id,
            status=GradeStatus.AGENT_ERROR,
            detail=f"{type(exc).__name__}: {exc}",
        )
    g = grade(task, resp)
    return TaskResult(
        task_id=task.task_id,
        status=g.status,
        score=g.score,
        passed=g.passed,
        detail=g.detail,
        response=resp,
    )


async def arun_artifact(
    artifact: EvaluationArtifact,
    agent: AgentUnderTest,
    *,
    max_concurrency: int = 8,
    collector: UsageCollector | None = None,
    budget: BudgetThresholds | None = None,
    complete_log_root: Path | None = None,
    run_id: str | None = None,
    log_fields: Mapping[str, str] | None = None,
    clock=time.perf_counter,
) -> AgentRunResult:
    """Run and grade every task.

    Concurrent execution is used only when no budget watch is set and the agent does not
    cap ``max_concurrency`` at 1. A watch or an ``AgentIncomplete`` result skips remaining
    local tasks. Kosmos AUT may also POST ``cancel_task`` on a cap; that is not a hard
    preempt of an in-flight token stream (see ``docs/usage.md``).
    """
    t0 = clock()
    started_at = dt.datetime.now(dt.UTC).isoformat()
    watch_requested = False
    skip_remaining = False
    status = AgentRunStatus.COMPLETE
    incomplete_reason = None
    agent_cap = getattr(agent, "max_concurrency", None)
    if isinstance(agent_cap, int) and agent_cap >= 1:
        max_concurrency = min(max_concurrency, agent_cap)
    log_dest = _complete_log_dest(
        agent,
        complete_log_root=complete_log_root,
        run_id=run_id,
        artifact=artifact,
        extra_fields=log_fields,
    )

    if budget is None and max_concurrency > 1:
        sem = asyncio.Semaphore(max_concurrency)

        async def one(task: EvalTask) -> TaskResult:
            async with sem:
                result = await _grade_one(agent, task)
                _run_complete_log(agent, log_dest)
                return result

        results = list(await asyncio.gather(*(one(t) for t in artifact.tasks)))
    else:
        results = []
        scoped_wall = hasattr(agent, "last_session_elapsed_s")
        excluded_wall_s = 0.0
        for task in artifact.tasks:
            if watch_requested or skip_remaining:
                why = (
                    "not run: budget stop requested (not a scientific grade)"
                    if watch_requested
                    else "not run: earlier task incomplete (not a scientific grade)"
                )
                results.append(
                    TaskResult(
                        task_id=task.task_id,
                        status=GradeStatus.NOT_RUN,
                        detail=why,
                    )
                )
                continue
            task_start = clock() if scoped_wall else None
            results.append(await _grade_one(agent, task))
            _run_complete_log(agent, log_dest)
            if (results[-1].detail or "").startswith("incomplete:"):
                skip_remaining = True
            if budget is None:
                continue
            now = clock()
            session_elapsed = getattr(agent, "last_session_elapsed_s", None)
            if task_start is not None and session_elapsed is not None:
                # The session wall limit excludes provider setup and log collection.
                excluded_wall_s += max(0.0, now - task_start - session_elapsed)
            wall = wall_clock_snapshot(
                started_at=started_at,
                ended_at=dt.datetime.now(dt.UTC).isoformat(),
                elapsed_seconds=now - t0 - excluded_wall_s,
                query=_agent_query(agent),
            )
            mid = _collect(collector, _agent_query(agent))
            observed = overlay_wall_clock(mid, wall) if mid is not None else wall
            decision = evaluate_budget(observed, budget, stop_was_requested=watch_requested)
            if decision.status in {
                WatchStatus.STOP_REQUESTED,
                WatchStatus.STOP_UNCONFIRMED,
            }:
                watch_requested = True
                status = AgentRunStatus.INCOMPLETE
                incomplete_reason = (
                    "budget stop requested: "
                    + "; ".join(decision.reasons)
                    + " (polling is not a hard cap; in-flight work may overshoot)"
                )

    ended_at = dt.datetime.now(dt.UTC).isoformat()
    elapsed = clock() - t0
    if any((r.detail or "").startswith("incomplete:") for r in results):
        status = AgentRunStatus.INCOMPLETE
        incomplete_reason = incomplete_reason or next(
            r.detail for r in results if (r.detail or "").startswith("incomplete:")
        )
    elif results and all(r.status == GradeStatus.AGENT_ERROR for r in results):
        status = AgentRunStatus.ERROR
        incomplete_reason = incomplete_reason or results[0].detail
    usage, events = _finish_usage(
        collector=collector,
        query=_agent_query(agent),
        started_at=started_at,
        ended_at=ended_at,
        elapsed=elapsed,
        fallback=getattr(agent, "last_usage", None),
    )
    if log_dest is not None:
        extra = dict(usage.extra)
        extra.setdefault("kosmos_log_dir", str(log_dest))
        usage = usage.model_copy(update={"extra": extra})
    return AgentRunResult(
        agent_name=agent.name,
        agent_version=agent.version,
        artifact_id=artifact.artifact_id,
        results=list(results),
        status=status,
        incomplete_reason=incomplete_reason,
        usage=usage,
        usage_events=events,
    )


def run_artifact(
    artifact: EvaluationArtifact,
    agent: AgentUnderTest,
    **kwargs,
) -> AgentRunResult:
    return asyncio.run(arun_artifact(artifact, agent, **kwargs))
