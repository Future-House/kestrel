"""Reattach passively to an existing Kosmos/Aries session after the local submitter exits.

Polls only session-scoped and ``get_tasks(project_id=)`` GET endpoints; never sends
chat messages, interrupts, or task cancellations. Posted USD is a lower bound (session
``cost_usd`` plus unique this-project child rows). Kestrel cannot enforce a hard invoice
ceiling. Edison exposes no independent Aries parent turn status; a remaining sandbox
claim is ``unknown_still_claimed``, never complete.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from kestrel.api.files import atomic_write_text
from kestrel.execution.splice_freeze import (
    freeze_verified_stage_handoff,
    named_storage_bodies,
    verify_stage_handoff,
)
from kestrel.integrations.edison import _status
from kestrel.integrations.edison_usage import execution_type_arg
from kestrel.integrations.kosmos_logs import (
    _WORKER_TERMINAL,
    SESSION_USAGE_TYPE,
    UNRESOLVED_CHILD_SCOPE_REASONS,
    _field,
    _messages,
    _norm_session_id,
    _payload_project_id,
    _row_session_id,
    _row_task_id,
    _search_entry_id,
    _search_entry_name,
    _session_created_at,
    _session_project_id,
    dump_jsonable,
    extract_child_session_ids,
    extract_linked_child_session_ids,
    harvest_kosmos_session,
    http_status,
    list_project_sessions,
    list_project_tasks,
    summarize_turn_spend,
    unanswered_child_dispatch,
    uuid_or_str,
    verify_child_session_scope,
)
from kestrel.integrations.kosmos_logs import (
    posted_session_and_project_usd as posted_session_and_project_usd,
)
from kestrel.integrations.kosmos_logs import (
    summarize_stop_attempts as summarize_stop_attempts,
)
from kestrel.models.handoff import load_handoff
from kestrel.stages.promote import sha256_file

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
OPTIONAL_POLL_OPS = frozenset({"list_sessions", "get_session"})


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


def write_monitor_state(
    path: Path, state: dict[str, Any], *, now: datetime | None = None,
) -> None:
    state["updated_utc"] = _iso(now if now is not None else _utc_now())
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


def stage_bindings_match(
    saved: Mapping[str, Any] | None,
    current: Mapping[str, Any] | None,
) -> bool:
    """Return True when two stage bindings represent the same target-stage contract.

    Ignores whole-package ``package_manifest_sha256`` so edits to unrelated stages
    do not invalidate an in-flight stage receipt. Compares ``stage_prompt_sha256``
    whenever both bindings carry it, preserving compatibility with legacy receipts.
    """
    if not isinstance(saved, Mapping) or not isinstance(current, Mapping):
        return False
    keys = (set(saved) | set(current)) - {"package_manifest_sha256"}
    if ("stage_prompt_sha256" in saved) != ("stage_prompt_sha256" in current):
        keys.discard("stage_prompt_sha256")
    return all(
        k in saved and k in current and saved[k] == current[k]
        for k in keys
    )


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
        max_signed_url_bytes: int | None = None,
        max_total_signed_url_bytes: int | None = None,
        signed_url_opener: Any = None,
        freeze_dir: Path | str | None = None,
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
        self._child_session_statuses: dict[str, str] = {}
        self._child_session_error: str | None = None
        self._pending_loaded_child_session_ids: list[str] = []
        self._sub_project_ids: set[str] = set()
        self._excluded_child_session_reasons: dict[str, str] = {}
        self._child_session_verification_cache: dict[str, dict[str, Any]] = {}
        self._parent_created_at: datetime | None = None
        self._parent_session_checked: bool = False
        self._child_session_usage: dict[str, Any] = {}
        self._child_session_usage_polled_at: dict[str, float] = {}
        self._child_session_usage_errors: dict[str, str] = {}
        self._max_signed_url_bytes = max_signed_url_bytes
        self._max_total_signed_url_bytes = max_total_signed_url_bytes
        self._signed_url_opener = signed_url_opener
        self.freeze_dir = Path(freeze_dir) if freeze_dir is not None else None
        self._handoff_complete = False
        self._verified_handoff: dict[str, Any] | None = None
        self._frozen_handoff: dict[str, Any] | None = None
        self._freeze_error: str | None = None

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
        from kestrel.integrations.kosmos import (
            _client_base_url,
            _sanitize_service_uri,
            edison_api_key_env,
        )

        kwargs.pop("client", None)
        deployment = kwargs.pop("deployment_provenance", None) or {}
        client_kw = {}
        if stage := deployment.get("api_stage"):
            client_kw["stage"] = stage.upper()
        key_env = edison_api_key_env(stage or os.environ.get("EDISON_PLATFORM_STAGE"))
        if api_key := os.environ.get(key_env):
            client_kw["api_key"] = api_key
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
        self._handoff_complete = False
        self._verified_handoff = None
        self._frozen_handoff = None
        self._freeze_error = None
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
                    if self._check_stage_handoff_complete(snapshot):
                        exit_reason = "handoff_complete"
                        break
                    self._sleep(min(self.poll_interval_s, remaining()))
            except _MonitorDeadline:
                exit_reason = "observation_timeout"
            except KeyboardInterrupt:
                exit_reason = "local_detach"
        if exit_reason == "handoff_complete":
            self._maybe_freeze_verified_handoff()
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
        initial_spend = posted_session_and_project_usd(
            usage, session_id=self.session_id, project_child_ids=[]
        )
        snapshot.update(
            tokens=initial_spend["tokens"],
            spend=initial_spend,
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
            child_session_scope_rejections=self._excluded_child_session_reasons,
        )
        rejections = {
            cid: reason for cid, reason in self._excluded_child_session_reasons.items()
            if cid not in spend["unresolved_child_session_lookups"]
        }
        snapshot.update({
            "usage": usage,
            "conversation": conv,
            "sandbox_claimed": claimed,
            "sandbox_claim_detail": claim_detail,
            "project_tasks": tasks,
            "project_task_error": task_err,
            "project_child_ids": child_ids,
            "linked_child_session_ids": list(self._linked_child_session_ids),
            "child_session_statuses": dict(self._child_session_statuses),
            "child_session_error": self._child_session_error,
            "excluded_child_session_ids": sorted(rejections),
            "child_session_scope_rejections": rejections,
            "project_task_statuses": statuses,
            "tokens": spend["tokens"],
            "spend": spend,
            "poll_ops": list(self._poll_log),
        })
        return snapshot

    def harvest(self) -> dict[str, Any]:
        previous = self.last_manifest or {}
        hc = (self.last_state or {}).get("handoff_continuation") or previous.get(
            "handoff_continuation"
        )
        extra = {
            **{k: previous[k] for k in ("send", "span_addendum_sent", "continue_sent")
               if k in previous},
            **({"handoff_continuation": hc} if hc is not None else {}),
            "monitor": True,
            "stop_reason": (self.last_state or {}).get("stop_reason"),
            "stop_requested": self.stop_requested,
            "stop_confirmed": False,
            "kosmos_complete": False,
        }
        harvest_kw: dict[str, Any] = {}
        if self._max_signed_url_bytes is not None:
            harvest_kw["max_signed_url_bytes"] = self._max_signed_url_bytes
        if self._max_total_signed_url_bytes is not None:
            harvest_kw["max_total_signed_url_bytes"] = self._max_total_signed_url_bytes
        if self._signed_url_opener is not None:
            harvest_kw["signed_url_opener"] = self._signed_url_opener
        stage_binding = (self.last_state or {}).get("stage_binding")
        if isinstance(stage_binding, dict):
            source_name = stage_binding.get("handoff_source_name")
            req_outputs = (
                stage_binding.get("required_outputs") or stage_binding.get("handoff_files")
            )
            if isinstance(source_name, str) and source_name.strip() and req_outputs:
                harvest_kw["signed_url_names"] = {
                    source_name.strip(),
                    *(str(n).strip() for n in req_outputs if isinstance(n, str) and n.strip()),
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
            **harvest_kw,
        )
        return self.last_manifest

    def _check_stage_handoff_complete(self, snapshot: dict[str, Any]) -> bool:
        """Return True when stage_binding handoff + companions are verified and session is idle."""
        stage_binding = (self.last_state or {}).get("stage_binding")
        if not isinstance(stage_binding, dict):
            return False
        if not stage_binding.get("handoff_source_name"):
            return False
        if snapshot.get("project_task_error") is not None:
            return False
        statuses = snapshot.get("project_task_statuses") or {}
        if any(s not in _WORKER_TERMINAL for s in statuses.values()):
            return False
        if snapshot.get("child_session_error") is not None:
            return False
        child_statuses = snapshot.get("child_session_statuses") or {}
        if any(s and s not in _WORKER_TERMINAL for s in child_statuses.values()):
            return False
        if unanswered_child_dispatch(snapshot.get("conversation")):
            return False
        status, selected = verify_stage_handoff(
            self.dest,
            stage_binding=stage_binding,
            expected_session_id=self.session_id,
        )
        if status != "available" or selected is None:
            return False
        body, manifest = selected
        self._handoff_complete = True
        self._verified_handoff = {
            "source_name": stage_binding.get("handoff_source_name"),
            "stage_id": manifest.stage_id,
            "run_id": manifest.run_id,
            "sha256": "sha256:" + hashlib.sha256(body).hexdigest(),
            "n_completed": manifest.n_completed,
            "n_pending": manifest.n_pending,
            "outputs": [
                {"name": item.name, "sha256": item.sha256} for item in manifest.outputs
            ],
        }
        return True

    def _resolve_freeze_dir(self) -> Path | None:
        if self.freeze_dir is not None:
            return self.freeze_dir
        stage_binding = (self.last_state or {}).get("stage_binding")
        if isinstance(stage_binding, dict):
            raw = stage_binding.get("freeze_dir") or stage_binding.get("freeze_destination")
            if isinstance(raw, str) and raw.strip():
                return Path(raw.strip())
        return None

    def _maybe_freeze_verified_handoff(self) -> None:
        target = self._resolve_freeze_dir()
        stage_binding = (self.last_state or {}).get("stage_binding")
        if target is None or not isinstance(stage_binding, dict):
            return
        try:
            self._frozen_handoff = freeze_verified_stage_handoff(
                self.dest,
                target,
                stage_binding=stage_binding,
                expected_session_id=self.session_id,
            )
            self._freeze_error = None
        except (OSError, ValueError) as exc:
            self._frozen_handoff = None
            self._freeze_error = str(exc)

    def _persist(
        self, snapshot: dict[str, Any], *, elapsed_s: float, final: bool = False,
        observation_exit_reason: str | None = None, deadline_phase: str | None = None,
        harvest_partial: bool | None = None,
    ) -> dict[str, Any]:
        claimed = snapshot.get("sandbox_claimed")
        spend = snapshot.get("spend") or posted_session_and_project_usd(
            None, session_id=self.session_id, project_child_ids=[]
        )
        if final and observation_exit_reason == "handoff_complete":
            monitor_status = "handoff_complete"
        elif final:
            monitor_status = "incomplete"
        elif claimed is True:
            monitor_status = "unknown_still_claimed"
        elif self.stop_requested:
            monitor_status = "stop_requested"
        else:
            monitor_status = "watching"
        now = self._now()
        now_iso = _iso(now)
        base = {
            k: v for k, v in (self.last_state or {}).items()
            if k != "posted_spend_threshold_usd"
        }
        monitor_elapsed_s = max(0.0, float(elapsed_s))
        launched = _parse_iso(base.get("launched_at"))
        total_elapsed_s = (
            max(monitor_elapsed_s, (now - launched).total_seconds())
            if launched is not None
            else monitor_elapsed_s
        )
        state = {
            **base,
            "schema_version": MONITOR_SCHEMA,
            "session_id": self.session_id,
            "project_id": self.project_id,
            "persona_id": self.persona_id,
            "complete_log_dir": str(self.dest.resolve()),
            "polled_at": now_iso,
            "finished_at": now_iso if final else None,
            "wall_started_at": _iso(self.wall_started_at) if self.wall_started_at else None,
            "elapsed_s": total_elapsed_s,
            "monitor_elapsed_s": monitor_elapsed_s,
            "observation_timeout_s": self.observation_timeout_s,
            "n_messages": snapshot.get("n_messages"),
            "tokens": snapshot.get("tokens") or _session_tokens(None),
            "project_task_statuses": snapshot.get("project_task_statuses") or {},
            "child_session_statuses": snapshot.get("child_session_statuses") or {},
            "project_child_ids": snapshot.get("project_child_ids") or [],
            "linked_child_session_ids": (
                snapshot.get("linked_child_session_ids")
                if "linked_child_session_ids" in snapshot
                else list(self._linked_child_session_ids)
            ),
            "spend": spend,
            "excluded_child_session_ids": snapshot.get("excluded_child_session_ids", []),
            "child_session_scope_rejections": snapshot.get("child_session_scope_rejections", {}),
            "usage_posted": spend.get("usage_posted"),
            "posted_usd_is_lower_bound": True,
            "sandbox_claimed": claimed,
            "sandbox_claim_scope": "project",
            "stop_requested": self.stop_requested,
            "stop_confirmed": False,
            "stop_outcomes": summarize_stop_attempts(self._cancel_attempts),
            "session_turn_observation": interrupt_turn_observation(self._cancel_attempts),
            "kosmos_complete": False,
            "provider_completion_verified": False,
            "handoff_complete": self._handoff_complete,
            "verified_handoff": self._verified_handoff,
            **(
                {"frozen_handoff": self._frozen_handoff}
                if self._frozen_handoff is not None
                else {}
            ),
            **(
                {"freeze_error": self._freeze_error}
                if self._freeze_error is not None
                else {}
            ),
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
        if state.get("segments") and launched is not None:
            state["segment_elapsed_s"] = max(
                state.get("segment_elapsed_s") or 0.0,
                (now - launched).total_seconds(),
            )
        prior_n = state.get("continuation_dispatch_prior_n_messages")
        statuses = snapshot.get("project_task_statuses") or {}
        child_statuses = snapshot.get("child_session_statuses") or {}
        if (
            final
            and state.get("continuation_dispatch") == "pending"
            and isinstance(prior_n, int)
            and not isinstance(prior_n, bool)
            and snapshot.get("conversation") is not None
            and snapshot.get("n_messages") == prior_n
            and claimed is not True
            and snapshot.get("project_task_error") is None
            and all(s in _WORKER_TERMINAL for s in statuses.values())
            and snapshot.get("child_session_error") is None
            and all(s in _WORKER_TERMINAL for s in child_statuses.values() if s)
            and not unanswered_child_dispatch(snapshot.get("conversation"))
        ):
            state["continuation_dispatch"] = "cleared_not_dispatched"
            state.pop("continuation_dispatch_prior_n_messages", None)
        hc = state.get("handoff_continuation")
        dispatches = (
            hc.get("dispatches")
            if isinstance(hc, dict) and isinstance(hc.get("dispatches"), list)
            else None
        )
        state["turn_spend"] = summarize_turn_spend(
            dispatches,
            spend,
            final_tokens=state["tokens"],
            final_captured_at=state["polled_at"],
        )
        write_monitor_state(self.state_path, state, now=now)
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
                cid = _norm_session_id(item)
                if (
                    cid
                    and cid != _norm_session_id(self.session_id)
                    and cid not in self._pending_loaded_child_session_ids
                ):
                    self._pending_loaded_child_session_ids.append(cid)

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

    def _resolve_parent_created_at(self) -> datetime | None:
        if self._parent_session_checked:
            return self._parent_created_at
        self._parent_session_checked = True
        getter = getattr(self.client, "get_session", None)
        if not callable(getter):
            return None
        self._poll_log.append(("get_session", self.session_id))
        with contextlib.suppress(Exception):
            payload = getter(uuid_or_str(self.session_id))
            self._parent_created_at = _session_created_at(payload)
        return self._parent_created_at

    def _discover_child_sessions(self, conv: Any) -> None:
        self._child_session_error = None
        if callable(getattr(self.client, "list_sessions", None)):
            self._poll_log.append(("list_sessions", self.project_id))
            _, rows, errors = list_project_sessions(self.client, self.project_id)
            if errors:
                self._child_session_error = str(errors[0].get("detail") or errors[0])
            else:
                for row in rows:
                    cid = _norm_session_id(_row_session_id(row))
                    if not cid or cid == _norm_session_id(self.session_id):
                        continue
                    if cid not in self._linked_child_session_ids:
                        self._linked_child_session_ids.append(cid)
                    self._excluded_child_session_reasons.pop(cid, None)
                    self._child_session_statuses[cid] = _row_status(row)
        explicit_handles = extract_child_session_ids(
            conv, session_id=self.session_id, project_id=self.project_id
        )
        explicit_set = set(explicit_handles)
        extracted = extract_linked_child_session_ids(
            conv, parent_session_id=self.session_id, project_id=self.project_id
        )
        candidates: list[str] = []
        seen_cands: set[str] = set()
        for cid in (*explicit_handles, *extracted, *self._pending_loaded_child_session_ids):
            norm = _norm_session_id(cid)
            if (
                norm
                and norm != _norm_session_id(self.session_id)
                and norm not in self._linked_child_session_ids
                and norm not in seen_cands
            ):
                seen_cands.add(norm)
                candidates.append(norm)
        self._pending_loaded_child_session_ids.clear()
        if not candidates:
            return
        parent_created = self._resolve_parent_created_at()
        for cid in candidates:
            cached = self._child_session_verification_cache.get(cid)
            if cached is not None:
                ver = cached
            else:
                if callable(getattr(self.client, "get_session", None)):
                    self._poll_log.append(("get_session", cid))
                ver = verify_child_session_scope(
                    self.client,
                    cid,
                    project_id=self.project_id,
                    parent_session_id=self.session_id,
                    allowed_sub_project_ids=self._sub_project_ids,
                    parent_created_at=parent_created,
                    explicit_handle=cid in explicit_set,
                )
                if ver["cacheable"]:
                    self._child_session_verification_cache[cid] = ver
            if not ver["allowed"]:
                self._excluded_child_session_reasons[cid] = ver["reason"]
                continue
            self._excluded_child_session_reasons.pop(cid, None)
            sub_pid = ver.get("sub_project_id")
            if sub_pid and sub_pid != str(self.project_id):
                self._sub_project_ids.add(sub_pid)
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


def collect_kosmos_handoff(
    state_path: Path,
    dest: Path,
    *,
    storage_entry_id: str | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Collect a bound handoff once, optionally pinning its storage entry and bytes."""
    selection = None
    if storage_entry_id is not None or expected_sha256 is not None:
        digest = (expected_sha256 or "").lower().removeprefix("sha256:")
        if not (storage_entry_id and storage_entry_id.strip()
                and re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ValueError("Supply both --storage-entry-id and a valid --expected-sha256")
        selection = {"storage_entry_id": storage_entry_id, "sha256": f"sha256:{digest}"}
    saved = read_monitor_state(state_path)
    binding = saved.get("stage_binding")
    source = binding.get("handoff_source_name") if isinstance(binding, dict) else None
    if not isinstance(source, str) or source in {"", ".", ".."} or Path(source).name != source:
        raise ValueError("Kosmos receipt has no valid handoff source binding")
    deployment = saved.get("deployment_provenance")
    if not isinstance(deployment, dict) or not (deployment.get("api_stage")
                                                 or deployment.get("api_base_url")):
        raise ValueError("Kosmos receipt is missing deployment provenance")
    if selection and not (isinstance(binding.get("stage_id"), str) and binding["stage_id"].strip()):
        raise ValueError("Explicit selection requires a recorded stage ID")
    required = (saved.get("required_outputs") or binding.get("required_outputs")
                or binding.get("handoff_files") or [])
    if not isinstance(required, list) or any(not isinstance(n, str) for n in required):
        raise ValueError("Invalid required outputs in Kosmos receipt")
    names = {source, *required}
    # The validator's required_outputs are companions, not the source manifest itself.
    binding = {**binding, "required_outputs": sorted(names - {source})}
    dest = dest.resolve()
    original = saved.get("complete_log_dir")
    if dest.is_relative_to(state_path.resolve().parent) or (
        original and dest.is_relative_to(Path(original).resolve())
    ):
        raise ValueError("Collection destination must be outside the original log directory")
    identity = {key: saved[key] for key in ("session_id", "project_id")}
    if dest.exists():
        receipt = dest / "collection.json"
        if not receipt.is_file():
            raise ValueError(f"Collection destination already exists: {dest}")
        prior = json.loads(receipt.read_bytes())
        if (
            not isinstance(prior, dict) or prior.get("stage_binding") != binding
            or any(prior.get(k) != v for k, v in identity.items())
            or prior.get("deployment_provenance", None if selection else deployment) != deployment
            or prior.get("selected_handoff") != selection
        ):
            raise ValueError("Existing collection does not match the bound receipt and selection")
        path = dest / "handoff" / "handoff.json"
        if selection and sha256_file(path.parent / source) != selection["sha256"]:
            raise ValueError("Selected source checksum failed verification")
        if sha256_file(path) != prior.get("handoff_sha256") or any(
            out.name != Path(out.name).name or out.path != out.name
            or sha256_file(path.parent / out.name) != out.sha256
            for out in load_handoff(path).outputs
        ):
            raise ValueError("Collected handoff or companion checksum failed verification")
        return prior

    monitor = KosmosMonitor.from_env(
        **identity, dest=dest, deployment_provenance=deployment,
    )
    previous_rejections = saved.get("child_session_scope_rejections") or {}
    unresolved = (saved.get("spend") or {}).get("unresolved_child_session_lookups") or {}
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".kestrel-collect-", dir=dest.parent) as temp:
        staged = Path(temp) / "result"
        log = staged / "log"

        def harvest() -> dict[str, Any]:
            return harvest_kosmos_session(
                monitor.client, log, **identity,
                persona_id=saved.get("persona_id"), job_name=saved.get("job_name"),
                run_id=binding.get("run_id"), harvest_mode="slim", signed_url_names=names,
                all_signed_url_revisions=True,
                linked_child_session_ids={
                    *(saved.get("linked_child_session_ids") or ()), *unresolved,
                    *(cid for cid, reason in previous_rejections.items()
                      if reason in UNRESOLVED_CHILD_SCOPE_REASONS),
                },
                exclude_child_session_ids={
                    *(saved.get("upstream_session_ids") or ()),
                    *(cid for cid, reason in previous_rejections.items()
                      if reason not in UNRESOLVED_CHILD_SCOPE_REASONS),
                },
                exclude_project_ids=saved.get("upstream_project_ids"),
            )

        def source_versions() -> dict[str, bytes | None]:
            # Use the project-scoped search as the index, even if an entry body fetch failed.
            index = log / "files" / "project_search.json"
            rows = json.loads(index.read_bytes()) if index.is_file() else []
            bodies = dict(named_storage_bodies(log, source))
            return {
                eid: bodies.get(eid) for row in rows
                if _search_entry_name(row) == source and (eid := _search_entry_id(row))
            }

        def selected_body(versions: dict[str, bytes | None]) -> bytes | None:
            if selection is None:
                return None
            session_path = log / "session.json"
            session = json.loads(session_path.read_bytes()) if session_path.is_file() else None
            if (_session_project_id(session) != identity["project_id"]
                    or _row_session_id(session) not in (None, identity["session_id"])):
                raise ValueError("Cannot verify the recorded session in the recorded project")
            body = versions.get(selection["storage_entry_id"])
            if body is None:
                raise ValueError("Selected entry is unavailable under the bound handoff name")
            if f"sha256:{hashlib.sha256(body).hexdigest()}" != selection["sha256"]:
                raise ValueError("Selected storage entry checksum does not match --expected-sha256")
            return body

        manifest = harvest()
        versions = source_versions()
        body = selected_body(versions)
        initial_names = names.copy()
        # Legacy receipts may omit declared companions. Discover names from the source bytes.
        for body_candidate in ((body,) if body is not None else versions.values()):
            if body_candidate is None:
                continue
            try:
                candidate = json.loads(body_candidate)
            except (UnicodeDecodeError, ValueError):
                continue
            outputs = candidate.get("outputs") if isinstance(candidate, dict) else None
            if isinstance(outputs, list):
                for row in outputs:
                    name = row.get("name") if isinstance(row, dict) else None
                    if (
                        isinstance(name, str) and name not in {"", ".", ".."}
                        and Path(name).name == name
                    ):
                        names.add(name)
        if names != initial_names:
            shutil.rmtree(log)
            manifest = harvest()
            versions = source_versions()
            body = selected_body(versions)
        if selection is None and any(candidate is None for candidate in versions.values()):
            raise ValueError("Cannot establish a unique handoff: a storage entry is unreadable")
        frozen = freeze_verified_stage_handoff(
            log, staged / "handoff", stage_binding=binding, expected_session_id=saved["session_id"],
            expected_project_id=saved["project_id"], source_body=body,
        )
        result = {
            **identity,
            "deployment_provenance": deployment,
            "stage_binding": binding,
            "selected_handoff": selection,
            "competing_handoffs": [
                {"storage_entry_id": eid,
                 "sha256": f"sha256:{hashlib.sha256(candidate).hexdigest()}" if candidate else None}
                for eid, candidate in sorted(versions.items())
                if selection is None or eid != selection["storage_entry_id"]
            ] if selection or frozen["status"] == "ambiguous" else [],
            "observer_exit_reason": saved.get("observation_exit_reason"),
            "provider_completion": "unknown",
            "handoff_status": "verified" if frozen["frozen"] else frozen["status"],
            "handoff_sha256": frozen["handoff_sha256"],
            "cost_usd": {k: manifest["cost_usd"][k] for k in (
                "session_and_this_project", "attributed_child_ids", "unposted_child_ids",
                "unresolved_child_session_lookups", "child_sessions_usage_complete",
                "child_usage_status", "posted_usd_is_lower_bound",
            )},
            "excluded_child_session_ids": manifest["excluded_child_session_ids"],
        }
        if frozen["frozen"]:
            atomic_write_text(staged / "collection.json", json.dumps(result, indent=2) + "\n")
            staged.rename(dest)
        return result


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
