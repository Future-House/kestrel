"""Reattach to an existing Kosmos/Aries session after the local submitter exits.

Polls only session-scoped and ``get_tasks(project_id=)`` endpoints. Posted USD is a
lower bound (session ``cost_usd`` plus unique this-project child rows). Kestrel cannot
enforce a hard invoice ceiling. The Edison API exposes no reliable Aries terminal
status; a remaining sandbox claim is ``unknown_still_claimed``, never complete.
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
    _row_task_id,
    dump_jsonable,
    harvest_kosmos_session,
    http_status,
    list_project_tasks,
    uuid_or_str,
)
from kestrel.integrations.kosmos_logs import (
    posted_session_and_project_usd as posted_session_and_project_usd,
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
_CHILD_TERMINAL = frozenset(
    {"success", "fail", "failed", "cancelled", "truncated", "interrupted"}
)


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
    """Request the UI stop for this Aries session and record the provider response."""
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
    """Watch an existing Aries session. Does not ``send_chat_message`` or create a project."""

    def __init__(
        self,
        client: Any,
        *,
        session_id: str,
        project_id: str,
        dest: Path | str,
        max_usd: float,
        max_wall_s: float,
        persona_id: str | None = None,
        state_path: Path | None = None,
        poll_interval_s: float = 5.0,
        execution_type: Any = SESSION_USAGE_TYPE,
        sleep: Any = None,
        now: Any = None,
    ):
        if not session_id or not project_id:
            raise ValueError("session_id and project_id are required")
        require_monitor_caps(max_usd, max_wall_s)
        if poll_interval_s < 0:
            raise ValueError("poll_interval_s must be >= 0")
        self.client = client
        self.session_id = str(session_id)
        self.project_id = str(project_id)
        self.persona_id = str(persona_id) if persona_id else None
        self.dest = Path(dest)
        self.state_path = state_path or self.dest / MONITOR_STATE_NAME
        self.max_usd = float(max_usd)
        self.max_wall_s = float(max_wall_s)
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
        """Observe until the local wall deadline, including poll and harvest I/O."""
        started = self._clock()
        self._load_state()
        now = self._now()
        if self.wall_started_at is None:
            self.wall_started_at = now
        already_elapsed = max(0.0, (now - self.wall_started_at).total_seconds())
        self._poll_snapshot = {}
        phase = "wait"
        harvest_partial = bool((self.last_state or {}).get("harvest_partial"))

        def elapsed() -> float:
            return already_elapsed + (self._clock() - started)

        def remaining() -> float:
            left = self.max_wall_s - elapsed()
            if left <= 0:
                raise _MonitorDeadline
            return left

        def expired(*_: Any) -> None:
            raise _MonitorDeadline

        if not hasattr(signal, "setitimer"):
            raise ValueError("Kosmos monitor deadline requires a POSIX main thread")
        if any(signal.getitimer(signal.ITIMER_REAL)):
            raise ValueError("Kosmos monitor requires an unused ITIMER_REAL timer")
        previous = signal.signal(signal.SIGALRM, expired)
        try:
            signal.setitimer(signal.ITIMER_REAL, remaining())
            if self.last_state is None:
                self._persist({}, elapsed_s=elapsed())
            while True:
                remaining()
                phase = "poll"
                snapshot = self.poll()
                self._persist(snapshot, elapsed_s=elapsed())
                remaining()
                phase = "budget_stop"
                self._maybe_cap_stop(snapshot, elapsed())
                remaining()
                phase = "harvest"
                harvest_partial = True
                self.harvest()
                harvest_partial = False
                phase = "wait"
                self._sleep(min(self.poll_interval_s, remaining()))
        except _MonitorDeadline:
            pass
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
        return self._persist(
            {**(self.last_state or {}), **self._poll_snapshot},
            elapsed_s=elapsed(),
            final=True,
            deadline_phase=phase,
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
        spend = posted_session_and_project_usd(
            usage, session_id=self.session_id, project_child_ids=child_ids
        )
        snapshot.update({
            "usage": usage,
            "conversation": conv,
            "sandbox_claimed": claimed,
            "sandbox_claim_detail": claim_detail,
            "project_tasks": tasks,
            "project_task_error": task_err,
            "project_child_ids": child_ids,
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
            "stop_confirmed": self.stop_confirmed,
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
            extra_manifest=extra,
        )
        return self.last_manifest

    def _maybe_cap_stop(self, snapshot: dict[str, Any], elapsed: float) -> None:
        spend = snapshot.get("spend") or {}
        posted = spend.get("posted_total_usd")
        if spend.get("usage_posted") and posted is not None and posted > self.max_usd:
            def persist() -> None:
                self._persist(snapshot, elapsed_s=elapsed)

            if not self.stop_requested:
                self.stop_requested = True
                self.last_state = {**(self.last_state or {}), "stop_reason": "budget_cap"}
                persist()
                self._cancel_attempts.append(
                    interrupt_chat_session(self.client, self.session_id, reason="budget_cap")
                )
                self._interrupted = True
                persist()
            self._cancel_project_children(snapshot.get("project_tasks") or [], persist)

    def _cancel_project_children(self, rows: list[Any], persist: Any) -> None:
        fn = getattr(self.client, "cancel_task", None)
        for row in rows:
            tid = _row_task_id(row)
            if not tid or tid == self.session_id or tid in self._cancelled_ids:
                continue
            st = _row_status(row)
            if st in _CHILD_TERMINAL:
                continue
            rec: dict[str, Any] = {
                "id": tid,
                "op": "cancel_task",
                "reason": "budget_cap",
            }
            self._cancelled_ids.add(tid)
            persist()
            if fn is None:
                rec["detail"] = "cancel_task not implemented on client"
            else:
                try:
                    rec["returned"] = fn(tid)
                except Exception as exc:
                    rec["detail"] = f"{type(exc).__name__}: {exc}"
                    rec["status"] = http_status(exc)
            self._cancel_attempts.append(rec)
            persist()

    def _persist(
        self, snapshot: dict[str, Any], *, elapsed_s: float, final: bool = False,
        deadline_phase: str | None = None, harvest_partial: bool | None = None,
    ) -> dict[str, Any]:
        claimed = snapshot.get("sandbox_claimed")
        spend = snapshot.get("spend") or posted_session_and_project_usd(
            None, session_id=self.session_id, project_child_ids=[]
        )
        wall_hit = final or elapsed_s >= self.max_wall_s
        if wall_hit:
            monitor_status = "incomplete"
        elif claimed is True:
            monitor_status = "unknown_still_claimed"
        elif self.stop_requested:
            monitor_status = "stop_requested"
        else:
            monitor_status = "watching"
        state = {
            **(self.last_state or {}),
            "schema_version": MONITOR_SCHEMA,
            "session_id": self.session_id,
            "project_id": self.project_id,
            "persona_id": self.persona_id,
            "complete_log_dir": str(self.dest.resolve()),
            "polled_at": _iso(self._now()),
            "wall_started_at": _iso(self.wall_started_at) if self.wall_started_at else None,
            "elapsed_s": elapsed_s,
            "max_usd": self.max_usd,
            "max_wall_s": self.max_wall_s,
            "n_messages": snapshot.get("n_messages"),
            "tokens": snapshot.get("tokens") or _session_tokens(None),
            "project_task_statuses": snapshot.get("project_task_statuses") or {},
            "project_child_ids": snapshot.get("project_child_ids") or [],
            "spend": spend,
            "usage_posted": spend.get("usage_posted"),
            "posted_usd_is_lower_bound": True,
            "sandbox_claimed": claimed,
            "sandbox_claim_scope": "project",
            "stop_requested": self.stop_requested,
            "stop_confirmed": self.stop_confirmed,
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
                "Stable conversation, interrupt HTTP 200, missing children, and "
                "local process exit do not mean Kosmos completed. "
                "A sandbox claim belongs to the project and does not establish session activity."
            ),
            "final": final,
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
        started = _parse_iso(raw.get("wall_started_at"))
        if started is not None:
            self.wall_started_at = started
        self.stop_requested = bool(raw.get("stop_requested"))
        # Older monitor state inferred confirmation from project claims; do not carry it forward.
        self.stop_confirmed = False
        self._interrupted = bool(raw.get("interrupted"))
        attempts = raw.get("cancel_attempts") or []
        if isinstance(attempts, list):
            self._cancel_attempts = [a for a in attempts if isinstance(a, dict)]
        cancelled = raw.get("cancelled_ids") or []
        if isinstance(cancelled, list):
            self._cancelled_ids = {str(x) for x in cancelled if x}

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


def _session_tokens(usage: Any) -> dict[str, Any]:
    return {
        name: _field(usage, name)
        for name in (
            "input_token_count", "completion_token_count",
            "subagent_input_token_count", "subagent_completion_token_count",
        )
    }


def require_monitor_caps(max_usd: float | None, max_wall_s: float | None) -> None:
    if max_usd is None or not isfinite(max_usd) or max_usd <= 0:
        raise ValueError("Kosmos monitor requires a positive --max-usd (or saved cap)")
    if max_wall_s is None or not isfinite(max_wall_s) or max_wall_s <= 0:
        raise ValueError("Kosmos monitor requires a positive --max-wall-s (or saved cap)")


