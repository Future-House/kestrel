"""Reattach passively to an existing Kosmos/Aries session after the local submitter exits.

Polls only session-scoped and ``get_tasks(project_id=)`` GET endpoints; never sends
chat messages, interrupts, or task cancellations. Posted USD is a lower bound (session
``cost_usd`` plus unique this-project child rows). Kestrel cannot enforce a hard invoice
ceiling. Edison exposes no independent Aries parent turn status; a remaining sandbox
claim is ``unknown_still_claimed``, never complete.
"""

from __future__ import annotations

import contextlib
import json
import signal
import time
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from typing import Any

from kestrel.api.files import atomic_write_text
from kestrel.integrations.edison import _status
from kestrel.integrations.edison_usage import execution_type_arg
from kestrel.integrations.kosmos_logs import (
    SESSION_USAGE_TYPE,
    _field,
    _messages,
    _payload_project_id,
    _row_session_id,
    _row_task_id,
    as_id,
    dump_jsonable,
    extract_linked_child_session_ids,
    harvest_kosmos_session,
    http_status,
    list_project_sessions,
    list_project_tasks,
    uuid_or_str,
)
from kestrel.integrations.kosmos_logs import (
    posted_session_and_project_usd as posted_session_and_project_usd,
)
from kestrel.integrations.kosmos_logs import (
    summarize_stop_attempts as summarize_stop_attempts,
)

MONITOR_SCHEMA = "kestrel.kosmos_monitor/v1"
MONITOR_STATE_NAME = "monitor.json"
POLL_OPS = frozenset(
    {
        "get_job_event_usage",
        "get_conversation",
        "get_chat_sandbox_claim",
        "get_tasks",
    }
)
OPTIONAL_POLL_OPS = frozenset({"list_sessions"})


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(ts: datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC).isoformat()


def _parse_iso(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _row_status(row: Any) -> str:
    if isinstance(row, dict):
        return _status(row.get("status"))
    return _status(getattr(row, "status", None))


def write_monitor_state(path: Path, state: dict[str, Any]) -> None:
    if segments := state.get("segments"):
        segment = segments[-1]
        posted = (state.get("spend") or {}).get("posted_total_usd")
        baseline = segment["starting_posted_usd"]
        segment.update(
            elapsed_s=state.get("segment_elapsed_s"),
            ending_posted_usd=posted,
            posted_usd_delta=(
                posted - baseline
                if posted is not None and baseline is not None and posted >= baseline
                else None
            ),
            monitor_status=state.get("monitor_status"),
            stop_reason=state.get("stop_reason"),
        )
    atomic_write_text(path, json.dumps(dump_jsonable(state), indent=2) + "\n")


def read_monitor_state(path: Path) -> dict[str, Any]:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read Kosmos state {path}: {exc}") from exc
    if not isinstance(state, dict) or state.get("schema_version") != MONITOR_SCHEMA:
        raise ValueError(f"Invalid Kosmos monitor state: {path}")
    for key in ("session_id", "project_id"):
        if not isinstance(state.get(key), str) or not state[key].strip():
            raise ValueError(f"Missing {key} in Kosmos monitor state: {path}")
    return state


def interrupt_chat_session(client: Any, session_id: str, *, reason: str) -> dict[str, Any]:
    """Request the UI stop for this Aries session and record the provider response.

    A 200 response or ``interrupted`` payload does not independently verify parent
    termination and does not cancel worker trajectories.
    """
    path = f"/v0.1/chat/{session_id}/interrupt"
    rec: dict[str, Any] = {
        "id": session_id, "op": "chat_interrupt", "path": path, "reason": reason,
    }
    fn = getattr(client, "interrupt_chat_session", None)
    try:
        if callable(fn):
            rec["returned"] = body = fn(session_id)
        else:
            post = getattr(getattr(client, "client", None), "post", None)
            if not callable(post):
                rec["detail"] = "chat interrupt client missing"
                return rec
            response = post(path)
            code = getattr(response, "status_code", None)
            rec["status"] = code
            if isinstance(code, int) and code >= 400:
                rec["detail"] = f"interrupt endpoint returned HTTP {code}"
            body = None
            with contextlib.suppress(Exception):
                body = response.json()
                rec["returned"] = body
        if status := _status(_field(body, "status")):
            rec["status_after"] = status
    except Exception as exc:
        rec["status"] = http_status(exc)
        rec["detail"] = f"{type(exc).__name__}: {exc}"
    print(
        f"kosmos chat_interrupt session={session_id} "
        f"status={rec.get('status_after') or rec.get('status') or rec.get('detail')}",
        flush=True,
    )
    return rec


def interrupt_turn_observation(attempts: list[dict[str, Any]]) -> str | None:
    if any(
        a.get("op") == "chat_interrupt" and a.get("status_after") in {
            "no_session", "already_finished"
        }
        for a in attempts
    ):
        return "no_active_turn_at_interrupt"
    return None


class _MonitorDeadline(BaseException):
    """Escape provider error handling and retries without stopping remote work."""


class KosmosMonitor:
    """Passively observe an existing Aries session (GETs only; no launch or stop POSTs)."""

    def __init__(
        self,
        client: Any,
        *,
        session_id: str,
        project_id: str,
        dest: Path | str,
        observation_timeout_s: float | None = None,
        persona_id: str | None = None,
        state_path: Path | None = None,
        poll_interval_s: float = 5.0,
        execution_type: Any = SESSION_USAGE_TYPE,
        child_usage_poll_interval_s: float = 30.0,
        child_usage_max_per_poll: int = 8,
        sleep: Any = None,
        now: Any = None,
    ):
        if not session_id or not project_id:
            raise ValueError("session_id and project_id are required")
        validate_observation_timeout(observation_timeout_s)
        if poll_interval_s < 0:
            raise ValueError("poll_interval_s must be >= 0")
        self.client = client
        self.session_id = str(session_id)
        self.project_id = str(project_id)
        self.persona_id = str(persona_id) if persona_id else None
        self.dest = Path(dest)
        self.state_path = state_path or self.dest / MONITOR_STATE_NAME
        self.observation_timeout_s = observation_timeout_s
        self.poll_interval_s = float(poll_interval_s)
        self.execution_type = execution_type
        self._sleep = sleep or time.sleep
        self._now = now or _utc_now
        self._clock = time.monotonic if now is None else lambda: self._now().timestamp()
        self._poll_snapshot: dict[str, Any] = {}
        self.wall_started_at: datetime | None = None
        self.stop_requested = False
        self.stop_confirmed = False
        self._cancel_attempts: list[dict[str, Any]] = []
        self._cancelled_ids: set[str] = set()
        self._interrupted = False
        self._poll_log: list[tuple[str, str | None]] = []
        self.last_state: dict[str, Any] | None = None
        self.last_manifest: dict[str, Any] | None = None
        self.child_usage_poll_interval_s = max(0.0, float(child_usage_poll_interval_s))
        self.child_usage_max_per_poll = max(1, int(child_usage_max_per_poll))
        self._linked_child_session_ids: list[str] = []
        self._child_session_usage: dict[str, Any] = {}
        self._child_session_usage_polled_at: dict[str, float] = {}
        self._child_session_usage_errors: dict[str, str] = {}

    @classmethod
    def from_env(cls, **kwargs: Any) -> KosmosMonitor:
        from kestrel.envfile import load_kestrel_env

        load_kestrel_env()
        try:
            from edison_client import EdisonClient
            from edison_client.models import ExecutionType
        except ImportError as exc:
            raise ImportError(
                "Kosmos monitor requires the [edison] extra: pip install 'fhkestrel[edison]'"
            ) from exc
        from kestrel.integrations.kosmos import _client_base_url, _sanitize_service_uri

        kwargs.pop("client", None)
        deployment = kwargs.pop("deployment_provenance", None) or {}
        client_kw = {}
        if stage := deployment.get("api_stage"):
            client_kw["stage"] = stage.upper()
        if uri := _sanitize_service_uri(deployment.get("service_uri")):
            client_kw["service_uri"] = uri
        kwargs.setdefault("execution_type", ExecutionType.SESSION)
        client = EdisonClient(**client_kw)
        if (expected := deployment.get("api_base_url")) and _client_base_url(client) != expected:
            raise ValueError("Kosmos monitor client endpoint differs from the receipt")
        return cls(client=client, **kwargs)

    def run(self) -> dict[str, Any]:
        """Observe passively until detached or the optional local observation timeout expires."""
        self._load_state()
        started = self._clock()
        self.wall_started_at = self._now()
        timeout = self.observation_timeout_s
        self._poll_snapshot = {}
        phase = "wait"
        harvest_partial = bool((self.last_state or {}).get("harvest_partial"))

        def elapsed() -> float:
            return self._clock() - started

        def remaining() -> float:
            if timeout is None:
                return float("inf")
            left = timeout - elapsed()
            if left <= 0:
                raise _MonitorDeadline
            return left

        def expired(*_: Any) -> None:
            raise _MonitorDeadline

        with contextlib.ExitStack() as cleanup:
            if timeout is not None:
                if not hasattr(signal, "setitimer"):
                    raise ValueError("Kosmos observation timeout requires a POSIX main thread")
                if any(signal.getitimer(signal.ITIMER_REAL)):
                    raise ValueError("Kosmos observation timeout needs an unused ITIMER_REAL timer")
                previous = signal.signal(signal.SIGALRM, expired)
                cleanup.callback(signal.signal, signal.SIGALRM, previous)
                cleanup.callback(signal.setitimer, signal.ITIMER_REAL, 0)
            try:
                if timeout is not None:
                    signal.setitimer(signal.ITIMER_REAL, remaining())
                if self.last_state is None:
                    self._persist({}, elapsed_s=elapsed())
                while True:
                    remaining()
                    phase = "poll"
                    snapshot = self.poll()
                    self._persist(snapshot, elapsed_s=elapsed())
                    remaining()
                    phase = "harvest"
                    harvest_partial = True
                    self.harvest()
                    harvest_partial = False
                    phase = "wait"
                    self._sleep(min(self.poll_interval_s, remaining()))
            except _MonitorDeadline:
                exit_reason = "observation_timeout"
            except KeyboardInterrupt:
                exit_reason = "local_detach"
        return self._persist(
            {**(self.last_state or {}), **self._poll_snapshot},
            elapsed_s=elapsed(),
            final=True,
            observation_exit_reason=exit_reason,
            deadline_phase=phase if exit_reason == "observation_timeout" else None,
            harvest_partial=harvest_partial or phase == "harvest",
        )

    def poll(self) -> dict[str, Any]:
        """Session + this-project GETs only. No org-wide ``get_tasks``."""
        self._poll_log.clear()
        snapshot = self._poll_snapshot = {}
        usage = self._usage()
        snapshot.update(
            tokens=_session_tokens(usage),
            spend=posted_session_and_project_usd(
                usage, session_id=self.session_id, project_child_ids=[]
            ),
        )
        conv = self._conversation()
        snapshot["n_messages"] = len(_messages(conv))
        claimed, claim_detail = self._sandbox_claim()
        snapshot["sandbox_claimed"] = claimed
        tasks, task_err = self._project_tasks()
        tasks = [t for t in tasks if _payload_project_id(t) in (None, self.project_id)]
        child_ids = [
            tid
            for tid in (_row_task_id(row) for row in tasks)
            if tid and tid != self.session_id
        ]
        statuses = {
            tid: (_row_status(row) or None)
            for row in tasks
            if (tid := _row_task_id(row))
        }
        self._discover_child_sessions(conv)
        self._poll_child_session_usage()
        spend = posted_session_and_project_usd(
            usage,
            session_id=self.session_id,
            project_child_ids=child_ids,
            child_session_ids=self._linked_child_session_ids,
            child_session_usages=self._child_session_usage,
            child_session_errors=self._child_session_usage_errors,
        )
        snapshot.update({
            "usage": usage,
            "conversation": conv,
            "sandbox_claimed": claimed,
            "sandbox_claim_detail": claim_detail,
            "project_tasks": tasks,
            "project_task_error": task_err,
            "project_child_ids": child_ids,
            "linked_child_session_ids": list(self._linked_child_session_ids),
            "project_task_statuses": statuses,
            "spend": spend,
            "poll_ops": list(self._poll_log),
        })
        return snapshot

    def harvest(self) -> dict[str, Any]:
        previous = self.last_manifest or {}
        extra = {
            **{k: previous[k] for k in ("send", "span_addendum_sent", "continue_sent")
               if k in previous},
            "monitor": True,
            "stop_reason": (self.last_state or {}).get("stop_reason"),
            "stop_requested": self.stop_requested,
            "stop_confirmed": False,
            "kosmos_complete": False,
        }
        self.last_manifest = harvest_kosmos_session(
            self.client,
            self.dest,
            session_id=self.session_id,
            project_id=self.project_id,
            persona_id=self.persona_id,
            job_name=(self.last_state or {}).get("job_name"),
            run_id=self.dest.name,
            execution_type=self.execution_type,
            cancel_attempts=list(self._cancel_attempts),
            linked_child_session_ids=list(self._linked_child_session_ids),
            child_session_usages=dict(self._child_session_usage),
            extra_manifest=extra,
        )
        return self.last_manifest

    def _persist(
        self, snapshot: dict[str, Any], *, elapsed_s: float, final: bool = False,
        observation_exit_reason: str | None = None, deadline_phase: str | None = None,
        harvest_partial: bool | None = None,
    ) -> dict[str, Any]:
        claimed = snapshot.get("sandbox_claimed")
        spend = snapshot.get("spend") or posted_session_and_project_usd(
            None, session_id=self.session_id, project_child_ids=[]
        )
        if final:
            monitor_status = "incomplete"
        elif claimed is True:
            monitor_status = "unknown_still_claimed"
        elif self.stop_requested:
            monitor_status = "stop_requested"
        else:
            monitor_status = "watching"
        base = {
            k: v for k, v in (self.last_state or {}).items()
            if k != "posted_spend_threshold_usd"
        }
        state = {
            **base,
            "schema_version": MONITOR_SCHEMA,
            "session_id": self.session_id,
            "project_id": self.project_id,
            "persona_id": self.persona_id,
            "complete_log_dir": str(self.dest.resolve()),
            "polled_at": _iso(self._now()),
            "wall_started_at": _iso(self.wall_started_at) if self.wall_started_at else None,
            "elapsed_s": elapsed_s,
            "observation_timeout_s": self.observation_timeout_s,
            "n_messages": snapshot.get("n_messages"),
            "tokens": snapshot.get("tokens") or _session_tokens(None),
            "project_task_statuses": snapshot.get("project_task_statuses") or {},
            "project_child_ids": snapshot.get("project_child_ids") or [],
            "linked_child_session_ids": (
                snapshot.get("linked_child_session_ids")
                if "linked_child_session_ids" in snapshot
                else list(self._linked_child_session_ids)
            ),
            "spend": spend,
            "usage_posted": spend.get("usage_posted"),
            "posted_usd_is_lower_bound": True,
            "sandbox_claimed": claimed,
            "sandbox_claim_scope": "project",
            "stop_requested": self.stop_requested,
            "stop_confirmed": False,
            "stop_outcomes": summarize_stop_attempts(self._cancel_attempts),
            "session_turn_observation": interrupt_turn_observation(self._cancel_attempts),
            "kosmos_complete": False,
            "monitor_status": monitor_status,
            "cancel_attempts": list(self._cancel_attempts),
            "cancelled_ids": sorted(self._cancelled_ids),
            "interrupted": self._interrupted,
            "notes": (
                "Posted USD is a lower bound. Unposted usage is not current spend. "
                "Kestrel cannot guarantee a hard USD ceiling without incremental "
                "provider usage or provider-enforced per-request budgets. "
                "Passive monitor reattachment is read-only and never stops remote work. "
                "Parent chat interrupt termination is unverified and does not stop workers; "
                "worker cancellation is tracked separately via cancel_task and get_task. "
                "Stable conversation, interrupt HTTP 200, missing children, and "
                "local process exit do not mean Kosmos completed. "
                "A sandbox claim belongs to the project and does not establish session activity."
            ),
            "final": final,
            "observation_exit_reason": observation_exit_reason,
            "deadline_phase": deadline_phase,
            "harvest_partial": (
                bool((self.last_state or {}).get("harvest_partial"))
                if harvest_partial is None else harvest_partial
            ),
        }
        if state.get("segments"):
            launched = _parse_iso(state.get("launched_at"))
            if launched is not None:
                state["segment_elapsed_s"] = max(
                    state.get("segment_elapsed_s") or 0.0,
                    (self._now() - launched).total_seconds(),
                )
        write_monitor_state(self.state_path, state)
        self.last_state = state
        return state

    def _load_state(self) -> None:
        manifest = self.dest / "manifest.json"
        if manifest.exists():
            existing = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(existing, dict) or (
                existing.get("session_id"), existing.get("project_id")
            ) != (self.session_id, self.project_id):
                raise ValueError(f"Kosmos harvest IDs do not match {manifest}")
            self.last_manifest = existing
        if not self.state_path.exists():
            return
        raw = read_monitor_state(self.state_path)
        if (raw["session_id"], raw["project_id"]) != (self.session_id, self.project_id):
            raise ValueError(f"Kosmos session/project do not match {self.state_path}")
        dest = raw.get("complete_log_dir")
        if dest and Path(dest).resolve() != self.dest.resolve():
            raise ValueError(f"Kosmos harvest destination does not match {self.state_path}")
        if self.persona_id and raw.get("persona_id") not in (None, self.persona_id):
            raise ValueError(f"Kosmos persona does not match {self.state_path}")
        self.last_state = raw
        self.persona_id = self.persona_id or raw.get("persona_id")
        self.stop_requested = bool(raw.get("stop_requested"))
        # Never carry forward inferred parent stop confirmation from older receipts.
        self.stop_confirmed = False
        self._interrupted = bool(raw.get("interrupted"))
        attempts = raw.get("cancel_attempts") or []
        if isinstance(attempts, list):
            self._cancel_attempts = [a for a in attempts if isinstance(a, dict)]
        cancelled = raw.get("cancelled_ids") or []
        if isinstance(cancelled, list):
            self._cancelled_ids = {str(x) for x in cancelled if x}
        linked = raw.get("linked_child_session_ids") or []
        if isinstance(linked, list):
            for item in linked:
                cid = as_id(item)
                if cid and cid != self.session_id and cid not in self._linked_child_session_ids:
                    self._linked_child_session_ids.append(cid)

    def _usage(self) -> Any:
        getter = getattr(self.client, "get_job_event_usage", None)
        self._poll_log.append(("get_job_event_usage", self.session_id))
        if getter is None:
            return None
        try:
            return getter(
                uuid_or_str(self.session_id),
                execution_type_arg(self.execution_type),
            )
        except Exception:
            return None

    def _conversation(self) -> Any:
        getter = getattr(self.client, "get_conversation", None)
        self._poll_log.append(("get_conversation", self.session_id))
        if getter is None:
            return None
        try:
            return getter(uuid_or_str(self.session_id), limit=None)
        except TypeError:
            with contextlib.suppress(Exception):
                return getter(uuid_or_str(self.session_id))
            return None
        except Exception:
            return None

    def _sandbox_claim(self) -> tuple[bool | None, str | None]:
        getter = getattr(self.client, "get_chat_sandbox_claim", None)
        self._poll_log.append(("get_chat_sandbox_claim", self.session_id))
        if getter is None:
            return None, "get_chat_sandbox_claim not implemented"
        try:
            claim = getter(uuid_or_str(self.session_id))
        except Exception as exc:
            code = http_status(exc)
            if code == 404:
                return False, "no project sandbox claim"
            return None, f"{type(exc).__name__}: {exc}"
        if claim is None:
            return False, None
        return True, None

    def _project_tasks(self) -> tuple[list[Any], str | None]:
        self._poll_log.append(("get_tasks", self.project_id))
        code, rows, errors = list_project_tasks(self.client, self.project_id)
        err = None
        if errors:
            err = str(errors[0].get("detail") or errors[0])
        if code and code >= 400 and err is None:
            err = f"get_tasks http {code}"
        return list(rows or []), err

    def _discover_child_sessions(self, conv: Any) -> None:
        if callable(getattr(self.client, "list_sessions", None)):
            self._poll_log.append(("list_sessions", self.project_id))
            _, rows, errors = list_project_sessions(self.client, self.project_id)
            if not errors:
                for row in rows:
                    cid = _row_session_id(row)
                    if (
                        cid
                        and cid != self.session_id
                        and cid not in self._linked_child_session_ids
                    ):
                        self._linked_child_session_ids.append(cid)
        for cid in extract_linked_child_session_ids(conv, parent_session_id=self.session_id):
            if cid not in self._linked_child_session_ids:
                self._linked_child_session_ids.append(cid)

    def _poll_child_session_usage(self) -> None:
        if not self._linked_child_session_ids:
            return
        getter = getattr(self.client, "get_job_event_usage", None)
        if getter is None:
            return
        now = self._clock()
        never_polled = [
            cid
            for cid in self._linked_child_session_ids
            if cid not in self._child_session_usage_polled_at
        ]
        stale = [
            cid
            for cid in self._linked_child_session_ids
            if cid in self._child_session_usage_polled_at
            and (now - self._child_session_usage_polled_at[cid])
            >= self.child_usage_poll_interval_s
        ]
        stale.sort(key=lambda cid: self._child_session_usage_polled_at[cid])
        for cid in [*never_polled, *stale][: self.child_usage_max_per_poll]:
            self._child_session_usage_polled_at[cid] = now
            self._poll_log.append(("get_job_event_usage", cid))
            try:
                resp = getter(uuid_or_str(cid), execution_type_arg(SESSION_USAGE_TYPE))
            except Exception as exc:
                self._child_session_usage_errors[cid] = f"{type(exc).__name__}: {exc}"
                continue
            self._child_session_usage[cid] = resp
            self._child_session_usage_errors.pop(cid, None)


def _session_tokens(usage: Any) -> dict[str, Any]:
    return {
        name: _field(usage, name)
        for name in (
            "input_token_count", "completion_token_count",
            "subagent_input_token_count", "subagent_completion_token_count",
        )
    }


def _require_positive_setting(value: float | None, option: str) -> None:
    if value is None or not isfinite(value) or value <= 0:
        raise ValueError(f"Kosmos requires a finite positive {option}")


def validate_observation_timeout(observation_timeout_s: float | None) -> None:
    if observation_timeout_s is not None:
        _require_positive_setting(observation_timeout_s, "--observation-timeout-s")
