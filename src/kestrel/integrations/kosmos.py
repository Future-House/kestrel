"""Kosmos/Aries chat as a Kestrel agent under test (persona/project/send_chat).

This is not ``create_task`` / ``JobNames.LITERATURE``. Submit is POST persona (if needed),
``create_project``, ``send_chat_message`` once (no silent resend). Local observation timeouts
and SIGINT detach locally without stopping Edison. On explicit SIGTERM stop, the AUT POSTs
``/v0.1/chat/{session_id}/interrupt`` (parent termination unverified; does not stop workers)
and separately POSTs ``cancel_task`` on known this-project worker trajectories with
``get_task`` post-checks. Session-id ``cancel_task`` 404s and is not used. Raw GETs are
written under ``data/kosmos_logs/<run_id>/``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
import socket
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from kestrel.agent_session import AgentSessionRefused, refuse_in_agent_session
from kestrel.execution.attachments import (
    data_storage_ids_from_task,
    normalize_attachments,
    upload_attachments,
)
from kestrel.execution.handoff_continuation import (
    DEFAULT_HANDOFF_NUDGE_SETTLE_S,
    AmbiguityReason,
    HandoffCheckResult,
    HandoffContinuationPolicy,
    HandoffReviewDecision,
    HandoffReviewRecommendation,
    NudgeSendOutcome,
    SettleTracker,
    TurnIdleAssessment,
    apply_handoff_review_decision,
    build_handoff_review_evidence,
    build_handoff_review_request,
    classify_handoff_ambiguity,
    compute_evidence_digest,
    dispatch_handoff_nudge,
    evaluate_review_decision_eligibility,
    handoff_continuation_snapshot,
)
from kestrel.execution.runner import AgentIncomplete
from kestrel.execution.splice_freeze import (
    HandoffSpec,
    named_bytes,
    select_splice_handoff,
    undownloaded_named_entries,
    verify_stage_handoff,
)
from kestrel.integrations.edison import (
    _status,
    render_edison_query,
    response_from_edison_conversation,
    response_from_edison_task,
)
from kestrel.integrations.edison_usage import execution_type_arg, snapshot_from_job_event_usage
from kestrel.integrations.kosmos_logs import (
    _WORKER_TERMINAL,
    DEFAULT_HARVEST_MAX_WORKERS,
    DEFAULT_KOSMOS_LOG_ROOT,
    DEFAULT_MAX_SIGNED_URL_BYTES,
    DEFAULT_MAX_TOTAL_SIGNED_URL_BYTES,
    SESSION_USAGE_TYPE,
    _field,
    _messages,
    _norm_session_id,
    _payload_project_id,
    _row_session_id,
    _row_task_id,
    _session_created_at,
    as_id,
    assistant_turn_stopped,
    build_spend_snapshot,
    child_session_activity_state,
    extract_child_session_ids,
    extract_linked_child_session_ids,
    harvest_kosmos_session,
    http_status,
    list_project_sessions,
    list_project_tasks,
    posted_session_and_project_usd,
    project_entry_names,
    project_entry_revision_key,
    project_entry_snapshot,
    summarize_turn_spend,
    unanswered_child_dispatch,
    uuid_or_str,
    validate_harvest_mode,
    verify_child_session_scope,
    write_json,
)
from kestrel.integrations.kosmos_monitor import (
    MONITOR_SCHEMA,
    MONITOR_STATE_NAME,
    _MonitorDeadline,
    _session_tokens,
    interrupt_chat_session,
    interrupt_turn_observation,
    read_monitor_state,
    stage_bindings_match,
    summarize_stop_attempts,
    write_monitor_state,
)
from kestrel.integrations.sql_usage import SqlUsageCollector, poll_sql_usage
from kestrel.models import AgentResponse, TaskInput, UsageQuery, UsageSnapshot
from kestrel.models.child_span import ChildSpan, SpanVocab, child_span_from_mapping
from kestrel.models.usage import CostAmount, CostKind, ModelBreakdown, TokenCounts
from kestrel.usage.collect import UsageCollector
from kestrel.usage.span_log import SPANS_FILENAME, SpanLog
from kestrel.usage.spans import (
    coverage_manifest_counts,
    join_spans_to_usage,
)
from kestrel.usage.watch import BudgetThresholds

# Adapter-suggested roles for a Kosmos AgentSpec.span_vocab — not Kestrel core columns.
KOSMOS_SPAN_ROLES = ("extract", "verify", "deep_dive", "paperqa")

ARIES_JOB_NAME = "job-futurehouse-data-analysis-aries"
_TERMINAL = frozenset({"success", "fail", "cancelled", "truncated"})
_FAILED = frozenset({"fail", "cancelled", "truncated"})
_CHAT_FAILED = frozenset({"failed", "fail"})
DEFAULT_TIMEOUT_S = 720.0
DEFAULT_TTL_SECONDS = 14_400
DEFAULT_USAGE_POST_TIMEOUT_S = 90.0
HEURISTIC_IDLE_GATE_KIND = "heuristic_idle_proxy"


def _turn_key_from_conversation(conv: Any, *, gate_id: str | None = None) -> str:
    msgs = _messages(conv)
    last = _message_dict(msgs[-1])
    if gate_id:
        return f"gate:{len(msgs)}:{gate_id}"
    msg_id = as_id(last.get("message_id") or last.get("id"))
    if msg_id:
        return f"msg:{len(msgs)}:{msg_id}"
    canonical = json.dumps(
        {
            "role": last.get("role"),
            "content": last.get("content"),
            "tool_call_id": last.get("tool_call_id"),
            "tool_calls": last.get("tool_calls"),
        },
        sort_keys=True,
        default=str,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"msg:{len(msgs)}:{digest}"


def scoped_model_breakdowns(rows: Any) -> list[ModelBreakdown]:
    if not isinstance(rows, list):
        return []
    out: list[ModelBreakdown] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        model = str(row.get("model") or "").strip()
        if not model:
            continue
        cost_usd = row.get("cost_usd")
        inp = row.get("input_token_count")
        completion = row.get("completion_token_count")
        out.append(
            ModelBreakdown(
                model=model,
                provider="edison",
                tokens=TokenCounts(
                    input=inp,
                    output=completion,
                    total=inp + completion if inp is not None and completion is not None else None,
                ),
                cost=CostAmount(
                    amount=cost_usd,
                    currency="USD" if cost_usd is not None else None,
                    kind=CostKind.PROVIDER_OBSERVED if cost_usd is not None else CostKind.UNKNOWN,
                    attribution_scope="session_and_this_project",
                ),
            )
        )
    return out


def _conversation_tail_key(conv: Any) -> tuple[Any, ...]:
    msgs = _messages(conv)
    if not msgs:
        return (0, None)
    return (len(msgs), _turn_key_from_conversation(conv, gate_id=_acknowledged_app_gate(conv)))


def _evaluate_heuristic_turn_idle(
    conv: Any,
    worker_statuses: dict[str, str],
    worker_error: str | None,
) -> TurnIdleAssessment:
    """Classify Kosmos turn state as ``active``, ``idle``, or ``unknown``.

    Edison public APIs (edison-client 0.18.0/0.19.0) expose no parent-turn status
    endpoint, so this assessment always records ``provider_completion_verified=False``.
    """
    def _res(
        state: Any,
        reason: str,
        turn_key: str | None = None,
        sig: tuple[Any, ...] | None = None,
    ) -> TurnIdleAssessment:
        return TurnIdleAssessment(
            state=state,
            gate_kind=HEURISTIC_IDLE_GATE_KIND,
            provider_completion_verified=False,
            reason=reason,
            turn_key=turn_key,
            settle_signature=sig,
        )

    if worker_error is not None:
        return _res("unknown", "project_tasks_unavailable")
    for status in worker_statuses.values():
        if not status:
            return _res("unknown", "worker_status_unknown")
        if status not in _WORKER_TERMINAL:
            return _res("active", "worker_active")
    if conv is None:
        return _res("unknown", "conversation_unavailable")
    if not _messages(conv):
        return _res("unknown", "conversation_empty")
    if unanswered_child_dispatch(conv):
        return _res("active", "unanswered_child_dispatch")
    gate = _acknowledged_app_gate(conv)
    if gate is not None:
        turn_key = _turn_key_from_conversation(conv, gate_id=gate)
        reason = "acknowledged_app_gate"
    elif assistant_turn_stopped(conv):
        turn_key = _turn_key_from_conversation(conv)
        reason = "assistant_turn_stopped"
    else:
        return _res("active", "parent_turn_not_stopped")
    sig = (turn_key, tuple(sorted(worker_statuses.items())))
    return _res("idle", reason, turn_key=turn_key, sig=sig)


def _handoff_candidate_summaries(
    dest: Path,
    handoff_spec: HandoffSpec,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Summarize readable handoff manifest candidates on disk without any model call."""
    seen: dict[str, dict[str, Any]] = {}
    for body in named_bytes(dest, handoff_spec.source_name):
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        if digest in seen:
            continue
        summary: dict[str, Any] = {"sha256": digest, "bytes": len(body)}
        try:
            parsed = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            summary["parse_error"] = type(exc).__name__
        else:
            if isinstance(parsed, dict):
                pending = parsed.get("pending")
                completed = parsed.get("completed")
                outputs = parsed.get("outputs")
                summary.update(
                    {
                        "stage_id": parsed.get("stage_id") or parsed.get("splice_id"),
                        "session_id": parsed.get("session_id"),
                        "run_id": parsed.get("run_id") or parsed.get("extraction_run_id"),
                        "pending": list(pending) if isinstance(pending, list) else pending,
                        "completed_count": len(completed) if isinstance(completed, list) else None,
                        "output_names": [
                            str(item.get("name"))
                            for item in (outputs if isinstance(outputs, list) else [])
                            if isinstance(item, dict) and item.get("name")
                        ],
                    }
                )
            else:
                summary["parse_error"] = "not_a_json_object"
        seen[digest] = summary
    if not seen:
        return None, []
    ordered_digests = sorted(seen)
    checkpoint_digest = (
        "sha256:" + hashlib.sha256(",".join(ordered_digests).encode("utf-8")).hexdigest()
    )
    return checkpoint_digest, [seen[d] for d in ordered_digests]

# First line of Aries send_message.display_text only. Never Heron query or the body.
CHILD_SPAN_HEADER_RE = re.compile(
    r"^kestrel\.child_span(?:/v1)?\s+"
    r"role=(?P<role>[A-Za-z0-9_]+)"
    r"(?P<rest>(?:\s+(?:execution_id|task_id|trajectory_id|unit_id)=\S+)*)"
    r"\s*$"
)
_HEADER_KV_RE = re.compile(r"(execution_id|task_id|trajectory_id|unit_id)=(\S+)")


def parse_child_span_header(display_text: Any) -> dict[str, str] | None:
    """Parse a machine header on the first line of ``display_text``. Ignores the rest.

    Expected: ``kestrel.child_span role=<vocab> [execution_id=<id>] [unit_id=<scalar>]``.
    Does not read Heron ``query`` or free-text science after the first newline.
    """
    if display_text is None:
        return None
    text = display_text if isinstance(display_text, str) else str(display_text)
    if not text:
        return None
    first = text.split("\n", 1)[0].strip()
    match = CHILD_SPAN_HEADER_RE.match(first)
    if not match:
        return None
    out: dict[str, str] = {"role": match.group("role")}
    for key, val in _HEADER_KV_RE.findall(match.group("rest") or ""):
        if val:
            out[key] = val
    return out


def _tool_call_arguments(item: dict[str, Any]) -> dict[str, Any]:
    raw = item.get("arguments")
    fn = item.get("function") if isinstance(item.get("function"), dict) else {}
    if raw is None:
        raw = fn.get("arguments") if isinstance(fn, dict) else None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _message_dict(msg: Any) -> dict[str, Any]:
    return msg.model_dump() if hasattr(msg, "model_dump") else dict(msg)


def _conversation_messages(conv: Any) -> list[Any]:
    msgs = conv.get("messages") if isinstance(conv, dict) else getattr(conv, "messages", None)
    return list(msgs or [])


def _last_send_message_call(conv: Any) -> dict[str, Any] | None:
    for msg in reversed(_conversation_messages(conv)):
        data = _message_dict(msg)
        if data.get("role") == "tool":
            continue
        for item in data.get("tool_calls") or []:
            if not isinstance(item, dict):
                continue
            fn = item.get("function") if isinstance(item.get("function"), dict) else {}
            name = item.get("name") or fn.get("name")
            if name == "send_message":
                return item
        if data.get("role") == "assistant":
            return None
    return None


def app_channel_waiting(conv: Any) -> bool:
    """True when the last send_message is channel=app (UI gate), not a child trajectory."""
    item = _last_send_message_call(conv)
    if item is None:
        return False
    args = _tool_call_arguments(item)
    if str(args.get("channel") or "") != "app":
        return False
    wait = args.get("wait")
    return wait is not False and str(wait).lower() not in {"false", "0"}


def _acknowledged_app_gate(conv: Any) -> str | None:
    if not app_channel_waiting(conv):
        return None
    gate = (_last_send_message_call(conv) or {}).get("id")
    if gate and any(
        msg.get("role") == "tool" and msg.get("tool_call_id") == gate
        for msg in map(_message_dict, _conversation_messages(conv))
    ):
        return str(gate)
    return None


def app_channel_display_text(conv: Any, *, n: int = 240) -> str:
    text = _app_channel_full_display_text(conv)
    if not text:
        return ""
    compact = " ".join(text.split())
    return compact[:n]


def _app_channel_full_display_text(conv: Any) -> str:
    item = _last_send_message_call(conv)
    if item is None:
        return ""
    args = _tool_call_arguments(item)
    text = args.get("display_text")
    return text if isinstance(text, str) else ""


_UNRECOVERABLE_APP_GATE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "platform_permission_error",
        re.compile(
            r"\b(?:DataStorage)?PermissionError\b"
            r"|permission\s+denied\s+(?:for\s+task|to\s+view\s+project|to\s+create)"
            r"|error\s+creating\s+(?:task|data\s+storage\s+entry)\b.*?"
            r"(?:permission\s+denied|not\s+authorized)",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
)


def _unrecoverable_app_gate_reason(conv: Any) -> str | None:
    """Return a reason code when an app gate reports an unrecoverable platform error."""
    text = _app_channel_full_display_text(conv)
    if not text:
        return None
    for reason, pattern in _UNRECOVERABLE_APP_GATE_PATTERNS:
        if pattern.search(text):
            return reason
    return None


def default_kosmos_log_root() -> Path:
    raw = os.environ.get("KESTREL_KOSMOS_LOG_DIR")
    return Path(raw) if raw else DEFAULT_KOSMOS_LOG_ROOT


_DEPLOYMENT_SUFFIX_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def _drop_empty(meta: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in meta.items() if v is not None and v != ""}


def _validate_deployment_suffix(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if not _DEPLOYMENT_SUFFIX_RE.fullmatch(text):
        raise ValueError(
            f"invalid deployment_suffix {value!r}: use lowercase letters, "
            "digits, and internal hyphens"
        )
    return text


def _sanitize_service_uri(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    parsed = urlsplit(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"invalid service_uri {value!r}: expected http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("service_uri must not embed credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("service_uri must not include query parameters or fragments")
    return text.rstrip("/")


class EdisonStageKeyError(ValueError):
    """The selected Edison stage has no configured credential."""


def edison_api_key_env(stage: str | None) -> str:
    if stage and stage.strip().upper() == "DEV":
        if not os.environ.get("EDISON_DEV_API_KEY", "").strip():
            raise EdisonStageKeyError(
                "Edison stage dev requires EDISON_DEV_API_KEY; no platform-key fallback"
            )
        return "EDISON_DEV_API_KEY"
    return "EDISON_PLATFORM_API_KEY"


def _client_base_url(client: Any) -> str | None:
    raw = getattr(client, "base_url", None)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return _sanitize_service_uri(raw)
    except ValueError:
        return None


def _kosmos_upload_addendum(names: tuple[str, ...]) -> str:
    joined = ", ".join(names)
    return (
        "Runtime delivery instructions: this session is unattended; do not wait for a human "
        "reply or call send_message with channel=app and wait=true. After writing the declared "
        f"output files ({joined}) on disk, upload each with e14c.data_storage.upload using that "
        "exact filename as name=. A write that stays only in the local working directory is an "
        "incomplete handoff."
    )


def _persona_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("items", "personas", "data"):
            rows = payload.get(key)
            if isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)]
    return []


def find_persona(client: Any, *, name: str, job_name: str | None = None) -> str | None:
    """GET this user's ``/v0.1/personas`` and return a matching enabled id. Not org-wide tasks."""
    lister = getattr(client, "list_personas", None)
    payload: Any = None
    if callable(lister):
        try:
            payload = lister()
        except Exception:
            payload = None
    if payload is None:
        raw_factory = getattr(client, "get_client", None)
        if not callable(raw_factory):
            return None
        try:
            response = raw_factory().get("/v0.1/personas")
        except Exception:
            return None
        raise_for = getattr(response, "raise_for_status", None)
        if callable(raise_for):
            try:
                raise_for()
            except Exception:
                return None
        payload = response.json() if hasattr(response, "json") else response
    for row in _persona_rows(payload):
        if str(row.get("name") or "") != name:
            continue
        if job_name is not None and row.get("job_name") and str(row.get("job_name")) != job_name:
            continue
        if row.get("enabled") is False:
            continue
        pid = as_id(row.get("id") or row.get("persona_id"))
        if pid:
            return pid
    return None


def ensure_persona(client: Any, *, name: str, job_name: str) -> str:
    found = find_persona(client, name=name, job_name=job_name)
    if found:
        return found
    return create_persona(client, name=name, job_name=job_name)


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
    for ex in _field(usage, "executions") or []:
        raw = ex.get("execution_id") if isinstance(ex, dict) else getattr(ex, "execution_id", None)
        eid = as_id(raw)
        if eid:
            out.append(eid)
    return out


class KosmosAgentUnderTest:
    """One Kosmos chat turn per ``TaskInput``. ``max_concurrency = 1``.

    Usage: ``get_job_event_usage(session_id, SESSION)``. Parent and ``subagent_*`` stay
    unsummed. Complete log is files on disk, not ``AgentResponse.answer``. A thin
    ``AgentResponse.trace`` is an index (ids/lengths/paths) only. Child roles are AUT
    spans (``KOSMOS_SPAN_ROLES`` on ``AgentSpec.span_vocab``), never parsed from query text.
    """

    max_concurrency = 1

    def __init__(
        self,
        client: Any,
        *,
        job_name: str = ARIES_JOB_NAME,
        name: str | None = None,
        version: str = "edison-client",
        timeout_s: float | None = DEFAULT_TIMEOUT_S,
        ttl_seconds: int | None = DEFAULT_TTL_SECONDS,
        poll_interval_s: float = 5.0,
        min_runtime_s: float = 20.0,
        min_stable_polls: int = 2,
        persona_id: str | None = None,
        project_id: str | None = None,
        persona_name: str | None = None,
        execution_type: Any = SESSION_USAGE_TYPE,
        complete_log_dir: Path | str | None = None,
        usd_cap: float | None = None,
        budget: BudgetThresholds | None = None,
        usage_post_timeout_s: float = DEFAULT_USAGE_POST_TIMEOUT_S,
        history: bool = False,
        history_sample_n: int = 0,
        cancel_while_usage_unposted: bool = False,
        sql_usage: bool | UsageCollector = False,
        cancel_when_child_appears: bool = False,
        max_children: int | None = None,
        attachments: Any = None,
        attachment_bases: Any = None,
        span_vocab: SpanVocab | list[str] | None = None,
        span_addendum: bool = False,
        required_handoff: HandoffSpec | None = None,
        handoff_continuation: HandoffContinuationPolicy | None = None,
        idle_handoff_settle_s: float = DEFAULT_HANDOFF_NUDGE_SETTLE_S,
        api_stage: str | None = None,
        service_uri: str | None = None,
        deployment_suffix: str | None = None,
        deployment_revision: str | None = None,
        branch: str | None = None,
        resolved_models: dict[str, str] | None = None,
        harness_addendum: str | None = None,
        upload_addendum: bool = False,
        child_usage_poll_interval_s: float = 30.0,
        child_usage_max_per_poll: int = 8,
        max_signed_url_bytes: int | None = DEFAULT_MAX_SIGNED_URL_BYTES,
        max_total_signed_url_bytes: int | None = DEFAULT_MAX_TOTAL_SIGNED_URL_BYTES,
        signed_url_opener: Any = None,
        harvest_mode: str = "full",
        harvest_max_workers: int = DEFAULT_HARVEST_MAX_WORKERS,
        sleep: Any = None,
        monotonic: Any = None,
    ):
        import time

        if timeout_s is not None and not 0 < timeout_s <= 172_800:
            raise ValueError("timeout_s must be positive and at most 172800")
        if ttl_seconds is not None and (
            type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 86_400
        ):
            raise ValueError("ttl_seconds must be an integer between 60 and 86400")
        if poll_interval_s < 0:
            raise ValueError("poll_interval_s must be >= 0")
        if (
            isinstance(idle_handoff_settle_s, bool)
            or not isinstance(idle_handoff_settle_s, (int, float))
            or not isfinite(idle_handoff_settle_s)
            or idle_handoff_settle_s < 0
        ):
            raise ValueError("idle_handoff_settle_s must be a finite non-negative number")
        self.client = client
        self.job_name = job_name
        self.name = name or f"kosmos:{job_name}"
        self.version = version
        self.timeout_s = timeout_s
        self.ttl_seconds = ttl_seconds
        self.poll_interval_s = poll_interval_s
        self.idle_handoff_settle_s = float(idle_handoff_settle_s)
        self.min_runtime_s = min_runtime_s
        # Retain min_stable_polls for callers; message stability is not a completion signal.
        self.deployment_suffix = _validate_deployment_suffix(deployment_suffix)
        stage_text = str(api_stage).strip().lower() if api_stage else ""
        self.api_stage = stage_text or None
        self.service_uri = _sanitize_service_uri(service_uri)
        self.api_base_url = self.service_uri or _client_base_url(client)
        self.deployment_revision = (
            str(deployment_revision).strip()
            if deployment_revision and str(deployment_revision).strip()
            else None
        )
        self.branch = str(branch).strip() if branch and str(branch).strip() else None
        self.resolved_models = (
            {str(k): str(v) for k, v in resolved_models.items() if str(v).strip()}
            if resolved_models
            else {}
        )
        self.harness_addendum = (
            str(harness_addendum).strip()
            if harness_addendum and str(harness_addendum).strip()
            else None
        )
        self.upload_addendum = bool(upload_addendum)
        self.max_signed_url_bytes = max_signed_url_bytes
        self.max_total_signed_url_bytes = max_total_signed_url_bytes
        self.signed_url_opener = signed_url_opener
        self.harvest_mode = validate_harvest_mode(harvest_mode)
        if (
            isinstance(harvest_max_workers, bool)
            or not isinstance(harvest_max_workers, int)
            or harvest_max_workers < 1
        ):
            raise ValueError(
                f"harvest_max_workers must be a positive integer, got {harvest_max_workers!r}"
            )
        self.harvest_max_workers = harvest_max_workers
        self.persona_id = persona_id
        self.project_id = str(project_id) if project_id else None
        if persona_name is not None and str(persona_name).strip():
            self.persona_name = str(persona_name).strip()
        elif self.deployment_suffix:
            self.persona_name = f"kestrel-kosmos-{self.deployment_suffix}"
        elif self.job_name != ARIES_JOB_NAME:
            self.persona_name = f"kestrel-{self.job_name}"
        else:
            self.persona_name = "kestrel-kosmos-watchdog"
        self.execution_type = execution_type
        self.complete_log_dir = Path(complete_log_dir) if complete_log_dir else None
        self._skip_trajectories_during_harvest = False
        if usd_cap is not None or budget is not None:
            raise ValueError(
                "Kosmos per-session posted-spend stop caps (usd_cap/budget) were removed "
                "because Edison parent termination and automatic posted-spend stops are "
                "unverified; use --max-batch-usd to gate additional launches"
            )
        if cancel_while_usage_unposted:
            raise ValueError(
                "Kosmos cancel_while_usage_unposted was removed because automatic "
                "per-session stops are unverified"
            )
        self.usd_cap = None
        self.budget = None
        self.usage_post_timeout_s = max(0.0, float(usage_post_timeout_s))
        self.history = bool(history)
        self.history_sample_n = max(0, int(history_sample_n))
        self.cancel_while_usage_unposted = False
        self.cancel_when_child_appears = bool(cancel_when_child_appears)
        self.max_children = None if max_children is None else max(0, int(max_children))
        self.attachments = list(attachments or [])
        self.attachment_bases = [Path(b) for b in (attachment_bases or [])]
        self.span_addendum = bool(span_addendum)
        self.required_handoff = required_handoff
        if handoff_continuation is not None and not isinstance(
            handoff_continuation, HandoffContinuationPolicy
        ):
            raise TypeError(
                "handoff_continuation must be a HandoffContinuationPolicy or None"
            )
        self.handoff_continuation = handoff_continuation
        self._uploaded: list[dict[str, Any]] = []
        self._send_meta: dict[str, Any] = {}
        self._n_user_sends = 0
        self._span_addendum_sent = False
        self._continue_sent = False
        if isinstance(span_vocab, (list, tuple)):
            self.span_vocab = SpanVocab(roles=[str(r) for r in span_vocab])
        else:
            self.span_vocab = span_vocab
        self._sleep = sleep or time.sleep
        self._monotonic = monotonic or time.monotonic
        self.usage_query = UsageQuery(provider="edison", execution_type=str(execution_type))
        self.last_usage: UsageSnapshot | None = None
        self._api_key_env: str | None = None
        self._watchdog_started: float | None = None
        self._sql_usage = SqlUsageCollector() if sql_usage is True else sql_usage or None
        self._last_sql_usage: UsageSnapshot | None = None
        self.last_session_id: str | None = None
        self.last_manifest: dict[str, Any] | None = None
        self.last_session_elapsed_s: float | None = None
        self._final_harvest: tuple[str, Path] | None = None
        self.setup_timed_out_before_dispatch = False
        self._launch_steps: list[dict[str, str]] = []
        self._dispatch_attempted = False
        self._id_extra: dict[str, Any] = {}
        self._cancel_attempts: list[dict[str, Any]] = []
        self._stop_reason: str | None = None
        self._watchdog_state: dict[str, Any] = {}
        self._span_buffer: list[ChildSpan] = []
        self._span_log: SpanLog | None = None
        self._pending_headers: list[dict[str, Any]] = []
        self._seen_child_ids: set[str] = set()
        self.child_usage_poll_interval_s = max(0.0, float(child_usage_poll_interval_s))
        self.child_usage_max_per_poll = max(1, int(child_usage_max_per_poll))
        self._linked_child_session_ids: list[str] = []
        self._child_session_statuses_map: dict[str, str] = {}
        self._child_session_usage: dict[str, Any] = {}
        self._child_session_usage_polled_at: dict[str, float] = {}
        self._child_session_usage_errors: dict[str, str] = {}
        self._sub_project_ids: set[str] = set()
        self._exclude_child_session_ids: set[str] = set()
        self._exclude_project_ids: set[str] = set()
        self._excluded_child_session_reasons: dict[str, str] = {}
        self._child_session_verification_cache: dict[str, dict[str, Any]] = {}
        self._parent_created_at: datetime | None = None
        self._parent_session_checked: bool = False
        self._last_project_tasks_error: str | None = None
        if self.complete_log_dir is not None:
            self._span_log = SpanLog.in_log_dir(self.complete_log_dir, vocab=self.span_vocab)

    def handoff_continuation_state(self) -> dict[str, Any] | None:
        raw = self._watchdog_state.get("handoff_continuation")
        return dict(raw) if isinstance(raw, dict) else None

    def deployment_provenance(self) -> dict[str, Any]:
        """Secret-free deployment and target provenance for run records."""
        configured_arm = any(
            [
                self.deployment_suffix,
                self.deployment_revision,
                self.branch,
                self.service_uri,
                self.api_stage and self.api_stage != "prod",
                self.job_name != ARIES_JOB_NAME,
            ]
        )
        return _drop_empty(
            {
                "job_name": self.job_name,
                "api_stage": self.api_stage,
                "api_key_env": self._api_key_env,
                "service_uri": self.service_uri,
                "api_base_url": self.api_base_url,
                "deployment_suffix": self.deployment_suffix,
                "deployment_revision": self.deployment_revision,
                "branch": self.branch,
                "resolved_models": dict(self.resolved_models) if self.resolved_models else None,
                "configured_system_arm": True if configured_arm else None,
            }
        )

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

        deployment_suffix = _validate_deployment_suffix(
            kwargs.get("deployment_suffix") or os.environ.get("KESTREL_KOSMOS_DEPLOYMENT_SUFFIX")
        )
        if deployment_suffix is not None:
            kwargs["deployment_suffix"] = deployment_suffix

        explicit_job = kwargs.get("job_name") or os.environ.get("KESTREL_KOSMOS_JOB_NAME")
        if explicit_job and str(explicit_job).strip():
            kwargs["job_name"] = str(explicit_job).strip()
        elif deployment_suffix is not None:
            kwargs["job_name"] = f"job-futurehouse-aries-{deployment_suffix}"

        api_stage = (
            kwargs.get("api_stage")
            or os.environ.get("KESTREL_EDISON_STAGE")
            or os.environ.get("EDISON_PLATFORM_STAGE")
        )
        if api_stage and str(api_stage).strip():
            kwargs["api_stage"] = str(api_stage).strip()

        service_uri = _sanitize_service_uri(
            kwargs.get("service_uri")
            or os.environ.get("KESTREL_EDISON_SERVICE_URI")
            or os.environ.get("EDISON_SERVICE_URI")
        )
        if service_uri is not None:
            kwargs["service_uri"] = service_uri

        deployment_revision = (
            kwargs.get("deployment_revision")
            or os.environ.get("KESTREL_KOSMOS_DEPLOYMENT_REVISION")
        )
        if deployment_revision and str(deployment_revision).strip():
            kwargs["deployment_revision"] = str(deployment_revision).strip()

        branch = kwargs.get("branch") or os.environ.get("KESTREL_KOSMOS_BRANCH")
        if branch and str(branch).strip():
            kwargs["branch"] = str(branch).strip()

        env_persona = os.environ.get("KESTREL_KOSMOS_PERSONA_ID") or None
        if env_persona:
            kwargs.setdefault("persona_id", env_persona)

        persona_name = (
            kwargs.get("persona_name")
            or os.environ.get("KESTREL_KOSMOS_PERSONA_NAME")
        )
        if persona_name and str(persona_name).strip():
            kwargs["persona_name"] = str(persona_name).strip()

        harvest_mode = (
            kwargs.get("harvest_mode")
            or os.environ.get("KESTREL_KOSMOS_HARVEST_MODE")
        )
        if harvest_mode and str(harvest_mode).strip():
            kwargs["harvest_mode"] = validate_harvest_mode(str(harvest_mode))

        key_env = edison_api_key_env(kwargs.get("api_stage"))
        api_key = os.environ.get(key_env)
        client_kw: dict[str, Any] = {"api_key": api_key} if api_key else {}
        if kwargs.get("api_stage"):
            client_kw["stage"] = str(kwargs["api_stage"]).upper()
        if service_uri is not None:
            client_kw["service_uri"] = service_uri
        agent = cls(client=EdisonClient(**client_kw), **kwargs)
        agent._api_key_env = key_env if api_key else None
        return agent

    def emit_span(
        self,
        span: ChildSpan | dict[str, Any],
        *,
        if_absent: bool = False,
    ) -> ChildSpan:
        """Record a child ``execution_id`` at dispatch. Sync; no network; no query parse."""
        record = child_span_from_mapping(span, vocab=self.span_vocab)
        if self.complete_log_dir is not None:
            if self._span_log is None or self._span_log.path.parent != Path(self.complete_log_dir):
                self._span_log = SpanLog.in_log_dir(self.complete_log_dir, vocab=self.span_vocab)
            return self._span_log.append(record, if_absent=if_absent)
        if if_absent:
            for existing in reversed(self._span_buffer):
                if existing.execution_id == record.execution_id:
                    return existing
        self._span_buffer.append(record)
        return record

    def _note_children_from_usage(self, usage: Any, kids: list[str]) -> None:
        """Python-only sidecar: label child ids when they appear. Role stays unknown.

        ``executions[].agent`` may be stored in attrs (e.g. heron). Query text is never read.
        Named roles come from ``send_message.arguments.role``, a first-line
        ``kestrel.child_span`` header on ``display_text``, or a ``kestrel_spans.jsonl`` ledger.
        """
        by_id = {}
        for ex in _field(usage, "executions") or []:
            if isinstance(ex, dict):
                eid = as_id(ex.get("execution_id"))
                agent = ex.get("agent")
            else:
                eid = as_id(getattr(ex, "execution_id", None))
                agent = getattr(ex, "agent", None)
            if eid:
                by_id[eid] = agent
        for eid in kids:
            if eid in by_id:
                self._emit_unknown_child(eid, agent=by_id[eid])

    def _emit_unknown_child(
        self,
        eid: str,
        *,
        agent: Any = None,
        execution_type: str | None = None,
        discovery_source: str | None = None,
    ) -> None:
        if not eid or eid == self.last_session_id:
            return
        payload: dict[str, Any] = {
            "execution_id": eid,
            "parent_id": self.last_session_id,
            "role": "unknown",
        }
        attrs: dict[str, Any] = {}
        if agent:
            attrs["agent"] = str(agent)[:80]
        if execution_type:
            attrs["execution_type"] = str(execution_type)
        if discovery_source:
            attrs["discovery_source"] = str(discovery_source)
        if attrs:
            payload["attrs"] = attrs
        self.emit_span(payload, if_absent=True)

    def _record_linked_child_sessions(
        self,
        ids: Iterable[str],
        *,
        source: str,
        statuses: Mapping[str, str] | None = None,
    ) -> list[str]:
        """Persist newly discovered child session IDs without duplicating IDs or spans."""
        added: list[str] = []
        existing = set(self._linked_child_session_ids)
        for raw_cid in ids:
            cid = as_id(raw_cid)
            if not cid or cid == self.last_session_id:
                continue
            status_val = _status((statuses or {}).get(cid))
            if cid not in existing:
                existing.add(cid)
                self._linked_child_session_ids.append(cid)
                self._child_session_statuses_map[cid] = status_val
                self._emit_unknown_child(
                    cid,
                    execution_type=SESSION_USAGE_TYPE,
                    discovery_source=source,
                )
                added.append(cid)
            elif status_val:
                self._child_session_statuses_map[cid] = status_val
        return added

    def _resolve_parent_created_at(self) -> datetime | None:
        if self._parent_session_checked:
            return self._parent_created_at
        if not self.last_session_id:
            return None
        self._parent_session_checked = True
        getter = getattr(self.client, "get_session", None)
        if not callable(getter):
            return None
        with contextlib.suppress(Exception):
            payload = getter(uuid_or_str(self.last_session_id))
            self._parent_created_at = _session_created_at(payload)
        return self._parent_created_at

    def _verify_child_session_candidates(
        self,
        ids: Iterable[str],
        *,
        explicit_handles: Iterable[str] = (),
    ) -> list[str]:
        explicit_set = {
            nid for raw in explicit_handles if (nid := _norm_session_id(raw))
        }
        parent_created = self._resolve_parent_created_at()
        verified: list[str] = []
        existing = set(self._linked_child_session_ids)
        for raw_cid in ids:
            cid = _norm_session_id(raw_cid)
            if not cid or cid == _norm_session_id(self.last_session_id):
                continue
            if cid in existing:
                verified.append(cid)
                continue
            cached = self._child_session_verification_cache.get(cid)
            if cached is not None:
                ver = cached
            else:
                ver = verify_child_session_scope(
                    self.client,
                    cid,
                    project_id=self.project_id,
                    parent_session_id=self.last_session_id,
                    allowed_sub_project_ids=self._sub_project_ids,
                    exclude_ids=self._exclude_child_session_ids,
                    exclude_project_ids=self._exclude_project_ids,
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
            verified.append(cid)
        return verified

    def _discover_project_child_sessions(self) -> dict[str, str]:
        """Prefer a project-scoped session listing API when the client supports it."""
        if not self.project_id:
            return dict(self._child_session_statuses_map)
        _, rows, errors = list_project_sessions(self.client, self.project_id)
        if not errors and rows:
            discovered: dict[str, str] = {}
            for row in rows:
                sid = _norm_session_id(_row_session_id(row))
                if not sid or sid == _norm_session_id(self.last_session_id):
                    continue
                if sid in self._exclude_child_session_ids:
                    self._excluded_child_session_reasons[sid] = "excluded_session_id"
                    continue
                if _payload_project_id(row) not in (None, self.project_id):
                    continue
                discovered[sid] = _status(_field(row, "status"))
            if discovered:
                self._record_linked_child_sessions(
                    discovered.keys(), source="list_sessions", statuses=discovered
                )
        return dict(self._child_session_statuses_map)

    def _discover_transcript_child_sessions(self, conv: Any) -> list[str]:
        """Discover verified child chat session IDs referenced in conversation tool payloads."""
        if conv is None:
            return []
        explicit_handles = extract_child_session_ids(
            conv, session_id=self.last_session_id, project_id=self.project_id
        )
        found = extract_linked_child_session_ids(
            conv,
            parent_session_id=self.last_session_id,
            project_id=self.project_id,
            exclude_ids=self._exclude_child_session_ids,
        )
        candidates: list[str] = []
        seen_cands: set[str] = set()
        for cid in (*explicit_handles, *found):
            if cid not in seen_cands:
                seen_cands.add(cid)
                candidates.append(cid)
        if not candidates:
            return []
        verified = self._verify_child_session_candidates(
            candidates, explicit_handles=explicit_handles
        )
        if not verified:
            return []
        return self._record_linked_child_sessions(verified, source="conversation_tool_payload")

    def _poll_child_session_usage(self, *, force_all: bool = False) -> None:
        """Query per-child session usage with polling-interval and fan-out throttling."""
        if not self._linked_child_session_ids:
            return
        getter = getattr(self.client, "get_job_event_usage", None)
        if getter is None:
            return
        now = self._monotonic()
        if force_all:
            due = list(self._linked_child_session_ids)
        else:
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
            due = [*never_polled, *stale][: self.child_usage_max_per_poll]
        for cid in due:
            self._child_session_usage_polled_at[cid] = now
            try:
                resp = getter(uuid_or_str(cid), execution_type_arg(SESSION_USAGE_TYPE))
            except Exception as exc:
                self._child_session_usage_errors[cid] = f"{type(exc).__name__}: {exc}"
                continue
            self._child_session_usage[cid] = resp
            self._child_session_usage_errors.pop(cid, None)
            agent = None
            for ex in _field(resp, "executions") or []:
                ex_id = (
                    as_id(ex.get("execution_id"))
                    if isinstance(ex, dict)
                    else as_id(getattr(ex, "execution_id", None))
                )
                if ex_id == cid:
                    agent = (
                        ex.get("agent") if isinstance(ex, dict) else getattr(ex, "agent", None)
                    )
                    break
            if agent:
                self._emit_unknown_child(
                    cid, agent=agent, execution_type=SESSION_USAGE_TYPE
                )

    def child_session_statuses(self) -> dict[str, str]:
        """Return known or unknown (``""``) statuses for discovered linked child sessions."""
        return dict(self._child_session_statuses_map)

    def child_sessions_idle_proxy_state(self) -> tuple[str, str | None]:
        """Return ``(state, reason)`` for idle-proxy guards over linked child sessions.

        Prevents treating a project with active or unknown-status child sessions as idle solely
        because ``GET /v0.1/trajectories`` returned zero active trajectories.
        """
        return child_session_activity_state(self._child_session_statuses_map)

    def _apply_structured_send_message_roles(self, conv: Any) -> None:
        """Named roles from arguments.role or a first-line display_text header. Never query."""
        if conv is None:
            return
        if isinstance(conv, dict):
            messages = conv.get("messages") or []
        else:
            messages = getattr(conv, "messages", None) or []
        for msg in messages:
            data = msg.model_dump() if hasattr(msg, "model_dump") else dict(msg)
            for item in data.get("tool_calls") or []:
                if not isinstance(item, dict):
                    continue
                fn = item.get("function") if isinstance(item.get("function"), dict) else {}
                name = item.get("name") or fn.get("name")
                if name != "send_message":
                    continue
                args = _tool_call_arguments(item)
                if not args:
                    continue
                role = args.get("role") or args.get("kestrel_role") or args.get("span_role")
                source = "arguments.role" if role else None
                eid = as_id(
                    args.get("execution_id") or args.get("task_id") or args.get("trajectory_id")
                )
                unit = args.get("unit_id")
                header = parse_child_span_header(args.get("display_text"))
                if header:
                    if not role:
                        role = header.get("role")
                        source = "display_text_header"
                    eid = eid or as_id(
                        header.get("execution_id")
                        or header.get("task_id")
                        or header.get("trajectory_id")
                    )
                    if unit is None:
                        unit = header.get("unit_id")
                if not role:
                    continue
                if not eid:
                    unit_s = None
                    if unit is not None and not isinstance(unit, (dict, list)):
                        unit_s = str(unit)
                    self._queue_pending_role(
                        role=str(role),
                        unit_id=unit_s,
                        source=source or "display_text_header",
                    )
                    continue
                payload: dict[str, Any] = {
                    "execution_id": eid,
                    "parent_id": self.last_session_id,
                    "role": str(role),
                    "attrs": {"role_source": source or "arguments.role"},
                }
                if unit is not None and not isinstance(unit, (dict, list)):
                    payload["unit_id"] = str(unit)
                self.emit_span(payload, if_absent=False)

    def _queue_pending_role(self, *, role: str, unit_id: str | None, source: str) -> None:
        key = (role, unit_id, source)
        for pending in self._pending_headers:
            if (
                pending.get("role") == role
                and pending.get("unit_id") == unit_id
                and pending.get("source") == source
                and not pending.get("resolved")
            ):
                return
            if (pending.get("role"), pending.get("unit_id"), pending.get("source")) == key:
                return
        self._pending_headers.append(
            {
                "role": role,
                "unit_id": unit_id,
                "source": source,
                "children_at_seen": set(self._seen_child_ids),
                "resolved": False,
            }
        )

    def _has_unresolved_pending(self) -> bool:
        return any(not p.get("resolved") for p in self._pending_headers)

    def _resolve_pending_roles(self, child_ids: list[str]) -> None:
        """Assign a header-without-id only if exactly one unnamed this-project child appeared.

        Two new children: do not guess; leave unlabeled. Record the heuristic in ``attrs``.
        """
        named = {
            span.execution_id
            for span in self._loaded_spans()
            if span.role not in {"", "unknown"}
        }
        current = list(child_ids)
        for pending in self._pending_headers:
            if pending.get("resolved"):
                continue
            seen = pending.get("children_at_seen") or set()
            new_kids = [cid for cid in current if cid not in seen]
            unnamed_new = [cid for cid in new_kids if cid not in named]
            if len(unnamed_new) == 0:
                continue
            if len(unnamed_new) != 1:
                pending["resolved"] = True
                pending["abandoned"] = True
                continue
            eid = unnamed_new[0]
            payload: dict[str, Any] = {
                "execution_id": eid,
                "parent_id": self.last_session_id,
                "role": str(pending["role"]),
                "attrs": {
                    "role_source": pending.get("source") or "display_text_header",
                    "role_join": "pending_one_child",
                },
            }
            unit = pending.get("unit_id")
            if unit:
                payload["unit_id"] = str(unit)
            self.emit_span(payload, if_absent=False)
            pending["resolved"] = True
            named.add(eid)

    def _loaded_spans(self) -> list[ChildSpan]:
        rows: list[ChildSpan] = []
        if self._span_log is not None:
            rows.extend(self._span_log.load())
        rows.extend(self._span_buffer)
        return rows

    def _has_named_child_role(self, child_ids: list[str]) -> bool:
        wanted = set(child_ids)
        for span in self._loaded_spans():
            if span.execution_id in wanted and span.role not in {"", "unknown"}:
                return True
        return False

    def _maybe_span_addendum(self, child_ids: list[str]) -> None:
        """One follow-up in the same session if children exist but stay unnamed.

        Not a silent resend of the scientific prompt. Off by default (``span_addendum``).
        """
        if not self.span_addendum or self._span_addendum_sent:
            return
        if not child_ids or self._has_named_child_role(child_ids):
            return
        if not self.last_session_id or not self.project_id:
            return
        send = getattr(self.client, "send_chat_message", None)
        if not callable(send):
            return
        send(
            project_id=uuid_or_str(self.project_id),
            message=KOSMOS_SPAN_LEDGER_ADDENDUM,
            job_name=self.job_name,
            session_id=uuid_or_str(self.last_session_id),
            **self._sandbox_options(),
        )
        self._span_addendum_sent = True
        self._n_user_sends += 1
        self._send_meta["span_addendum_sent"] = True
        self._send_meta["n_user_sends"] = self._n_user_sends

    def _maybe_continue_after_app_gate(self, conv: Any) -> bool:
        """One same-session proceed when Aries posted channel=app wait=true.

        Not a resend of the scientific prompt. The UI text lives on
        ``send_message.display_text``; ``get_conversation`` last role is the tool result.
        """
        if self._continue_sent or not app_channel_waiting(conv):
            return False
        if (unrec := _unrecoverable_app_gate_reason(conv)) is not None:
            self._send_meta["continue_skipped_reason"] = unrec
            return False
        if not self.last_session_id or not self.project_id:
            return False
        send = getattr(self.client, "send_chat_message", None)
        if not callable(send):
            return False
        excerpt = app_channel_display_text(conv)
        print(
            f"kosmos awaiting_human session={self.last_session_id} channel=app "
            f"excerpt={excerpt!r}",
            flush=True,
        )
        send(
            project_id=uuid_or_str(self.project_id),
            message=KOSMOS_CONTINUE_ADDENDUM,
            job_name=self.job_name,
            session_id=uuid_or_str(self.last_session_id),
            **self._sandbox_options(),
        )
        self._continue_sent = True
        self._n_user_sends += 1
        self._send_meta["continue_sent"] = True
        self._send_meta["n_user_sends"] = self._n_user_sends
        print(
            f"kosmos continue_sent session={self.last_session_id}",
            flush=True,
        )
        return True

    def _harvest_child_ids(self) -> list[str]:
        """This-project child ids only. Prefer ``project_task_ids`` over usage remainder."""
        man = self.last_manifest or {}
        parent = self.last_session_id
        foreign = set(man.get("foreign_execution_ids") or [])
        preferred = [eid for eid in man.get("project_task_ids") or [] if eid not in foreign]
        out: list[str] = []
        for raw in preferred:
            eid = as_id(raw)
            if eid and eid != parent and eid not in out:
                out.append(eid)
        return out

    def _apply_span_protocol_from_dest(self, dest: Path) -> None:
        """Replay send_message headers and linked child sessions from harvested conversation."""
        conv_path = Path(dest) / "conversation.json"
        conv = None
        if conv_path.is_file():
            try:
                conv = json.loads(conv_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                conv = None
        self._discover_transcript_child_sessions(conv)
        self._apply_structured_send_message_roles(conv)
        self._resolve_pending_roles(self._harvest_child_ids())

    def _write_span_log(self, dest: Path) -> None:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        self._apply_span_protocol_from_dest(dest)
        log = SpanLog.in_log_dir(dest, vocab=self.span_vocab)
        if self._span_log is not None and self._span_log.path.resolve() != log.path.resolve():
            for span in self._span_log.load():
                log.append(span)
        for span in self._span_buffer:
            log.append(span)
        extra_ledger = dest / "kestrel_spans.jsonl"
        harvested = _materialize_harvested_span_ledger(dest)
        if harvested is not None and extra_ledger.resolve() != harvested.resolve():
            extra_ledger.write_text(harvested.read_text(encoding="utf-8"), encoding="utf-8")
        if extra_ledger.is_file() and extra_ledger.resolve() != log.path.resolve():
            log.ingest_jsonl(extra_ledger, role_source="kestrel_spans.jsonl")
        spans = log.compact()
        self._span_log = log
        man = self.last_manifest
        if not isinstance(man, dict):
            man = {}
        kids = set(self._harvest_child_ids())
        exec_rows = [
            row for row in (man.get("cost_usd") or {}).get("executions") or []
            if row.get("execution_id") in kids
        ]
        report = join_spans_to_usage(spans, exec_rows, parent_id=self.last_session_id)
        counts = coverage_manifest_counts(report)
        man["child_spans"] = counts
        paths = list(man.get("paths") or [])
        if SPANS_FILENAME not in paths:
            paths.append(SPANS_FILENAME)
        man["paths"] = paths
        sizes = dict(man.get("byte_sizes") or {})
        if (dest / SPANS_FILENAME).is_file():
            sizes[SPANS_FILENAME] = (dest / SPANS_FILENAME).stat().st_size
        man["byte_sizes"] = sizes
        write_json(dest / "manifest.json", man)
        self.last_manifest = man

    def complete_log(self, dest: Path) -> None:
        """Harvest the last session into ``dest``. Safe to call more than once."""
        dest = Path(dest)
        self.complete_log_dir = dest
        if self._final_harvest == (self.last_session_id, dest.resolve()):
            return
        if not self.last_session_id:
            if (dest / MONITOR_STATE_NAME).exists() or (dest / "manifest.json").exists():
                return
            dest.mkdir(parents=True, exist_ok=True)
            write_json(
                dest / "manifest.json",
                {"run_id": dest.name, "errors": [{"op": "harvest", "detail": "no session_id"}]},
            )
            self.last_manifest = {
                "run_id": dest.name,
                "errors": [{"op": "harvest", "detail": "no session_id"}],
            }
            self._write_span_log(dest)
            return
        include_trajectories = (
            not self._skip_trajectories_during_harvest and self.harvest_mode != "slim"
        )
        signed_url_names: set[str] | None = None
        if self.required_handoff is not None:
            signed_url_names = set(self.required_handoff.names)
        else:
            sb = self._watchdog_state.get("stage_binding")
            if isinstance(sb, Mapping) and sb.get("handoff_source_name"):
                signed_url_names = {
                    str(sb["handoff_source_name"]),
                    *(str(n) for n in (sb.get("produces") or ())),
                }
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
            linked_child_session_ids=list(self._linked_child_session_ids),
            child_session_usages=dict(self._child_session_usage),
            exclude_child_session_ids=set(self._exclude_child_session_ids),
            exclude_project_ids=set(self._exclude_project_ids),
            max_signed_url_bytes=self.max_signed_url_bytes,
            max_total_signed_url_bytes=self.max_total_signed_url_bytes,
            signed_url_names=signed_url_names,
            signed_url_opener=self.signed_url_opener,
            include_trajectories=include_trajectories,
            harvest_mode=self.harvest_mode,
            max_workers=self.harvest_max_workers,
            progress_cb=(lambda msg: print(msg, flush=True)) if include_trajectories else None,
            extra_manifest=_drop_empty(
                {
                    "stop_reason": self._stop_reason,
                    "stop_requested": self._watchdog_state.get("stop_requested", False),
                    "stop_confirmed": False,
                    "kosmos_complete": False,
                    "session_turn_observation": interrupt_turn_observation(self._cancel_attempts),
                    "send": dict(self._send_meta),
                    "span_addendum_sent": self._span_addendum_sent,
                    "continue_sent": self._continue_sent,
                    "handoff_continuation": self._watchdog_state.get("handoff_continuation"),
                    "deployment_provenance": self.deployment_provenance(),
                }
            ),
        )
        man_linked = (self.last_manifest or {}).get("linked_child_session_ids") or []
        if man_linked:
            self._record_linked_child_sessions(man_linked, source="harvest_manifest")
            self._save_watchdog_state(
                linked_child_session_ids=list(self._linked_child_session_ids),
            )
        extra = dict(self.last_usage.extra) if self.last_usage is not None else {}
        extra.update(self._manifest_meta(dest))
        if self.last_usage is not None:
            cost_block = (self.last_manifest or {}).get("cost_usd") or {}
            updates: dict[str, Any] = {"extra": extra}
            if isinstance(cost_block, dict):
                extra["this_project_child_usd"] = cost_block.get("this_project_children")
                extra["sub_project_child_usd"] = cost_block.get("sub_project_children")
                extra["child_session_usd"] = cost_block.get("child_sessions")
                extra["child_usage_status"] = cost_block.get("child_usage_status")
                extra["unposted_child_ids"] = cost_block.get("unposted_child_ids") or []
                total_usd = cost_block.get("session_and_this_project")
                child_usd = cost_block.get("this_project_children")
                if total_usd is not None:
                    updates["cost"] = CostAmount(
                        amount=total_usd,
                        currency="USD",
                        kind=CostKind.PROVIDER_OBSERVED,
                        attribution_scope="session_and_this_project",
                    )
                if child_usd is not None:
                    updates["child_cost"] = CostAmount(
                        amount=child_usd,
                        currency="USD",
                        kind=CostKind.PROVIDER_OBSERVED,
                        attribution_scope="this_project_children",
                    )
                scoped_toks = cost_block.get("tokens")
                if isinstance(scoped_toks, Mapping):
                    updates["child_tokens"] = TokenCounts(
                        input=scoped_toks.get("subagent_input_token_count"),
                        output=scoped_toks.get("subagent_completion_token_count"),
                    )
                if "by_model" in cost_block:
                    updates["by_model"] = scoped_model_breakdowns(cost_block.get("by_model"))
            self.last_usage = self.last_usage.model_copy(update=updates)
        self._write_span_log(dest)

    def _manifest_meta(self, dest: Path) -> dict[str, Any]:
        man = self.last_manifest or {}
        return _drop_empty(
            {
                "kosmos_log_dir": str(dest),
                "session_id": self.last_session_id,
                "project_id": self.project_id,
                "persona_id": self.persona_id,
                "child_execution_ids": man.get("child_execution_ids") or [],
                "linked_child_session_ids": (
                    man.get("linked_child_session_ids") or list(self._linked_child_session_ids)
                ),
                "n_executions": man.get("n_executions"),
                "n_messages": man.get("n_messages"),
                "n_trajectories_fetched": man.get("n_trajectories_fetched"),
                "n_files": man.get("n_files"),
                "n_project_search_hits": man.get("n_project_search_hits"),
                "n_spans": (man.get("child_spans") or {}).get("n_spans"),
                "n_named": (man.get("child_spans") or {}).get("n_named"),
                "named_role_pass": (man.get("child_spans") or {}).get("named_role_pass"),
                "stop_reason": self._stop_reason,
                "n_attachments": (man.get("send") or {}).get("n_attachments")
                or self._send_meta.get("n_attachments"),
                "span_addendum_sent": self._span_addendum_sent,
                "continue_sent": self._continue_sent,
                "handoff_continuation": (
                    man.get("handoff_continuation")
                    or self._watchdog_state.get("handoff_continuation")
                ),
                "turn_spend": (
                    man.get("turn_spend")
                    or self._watchdog_state.get("turn_spend")
                ),
                "deployment_provenance": self.deployment_provenance(),
                "api_stage": self.api_stage,
                "service_uri": self.service_uri,
                "deployment_suffix": self.deployment_suffix,
                "deployment_revision": self.deployment_revision,
                "branch": self.branch,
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

    def _launch_step(self, operation: str, fn, *args, **kwargs):
        assert self.complete_log_dir is not None
        receipt = self.complete_log_dir / "launch.json"
        step = {"operation": operation, "status": "started"}
        self._launch_steps.append(step)
        if operation == "send_chat_message":
            self._dispatch_attempted = True
        journal = {"steps": self._launch_steps, "dispatch_attempted": self._dispatch_attempted}
        if self._dispatch_attempted:
            journal.update(project_id=self.project_id, persona_id=self.persona_id)
        write_json(receipt, journal)
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            if not self._dispatch_attempted:
                self.setup_timed_out_before_dispatch = isinstance(exc, TimeoutError)
                if not self.setup_timed_out_before_dispatch:
                    # The Edison SDK uses httpx; it is optional for offline Kestrel.
                    with contextlib.suppress(ImportError):
                        from httpx import TimeoutException

                        self.setup_timed_out_before_dispatch = isinstance(exc, TimeoutException)
            step.update(status="error", error_type=type(exc).__name__)
            write_json(receipt, journal)
            raise
        step["status"] = "returned"
        write_json(receipt, journal)
        return result

    def _ensure_project(self) -> str:
        if self.project_id:
            return self.project_id
        if not self.persona_id:
            self.persona_id = self._launch_step(
                "create_persona", ensure_persona, self.client,
                name=self.persona_name, job_name=self.job_name,
            )
        pid = self._launch_step(
            "create_project", self.client.create_project,
            name=f"{self.persona_name}-project",
            persona_id=uuid_or_str(self.persona_id),
            description="Kestrel Kosmos watchdog live test (not a trait run).",
            job_name=self.job_name,
        )
        self.project_id = str(pid)
        return self.project_id

    def _current_turn_spend_summary(self) -> dict[str, Any]:
        hc = self._watchdog_state.get("handoff_continuation")
        dispatches = (
            hc.get("dispatches")
            if isinstance(hc, dict) and isinstance(hc.get("dispatches"), list)
            else None
        )
        return summarize_turn_spend(
            dispatches,
            self._watchdog_state.get("spend"),
            final_tokens=self._watchdog_state.get("tokens"),
        )

    def _capture_pre_nudge_spend(self) -> dict[str, Any]:
        """Refresh and capture scoped posted spend right before a continuation nudge."""
        if getattr(self, "usage_query", None) is not None and self.usage_query.execution_id:
            kids = list(self._watchdog_state.get("project_child_ids") or [])
            with contextlib.suppress(Exception):
                self._refresh_usage(kids=kids, force_child_usage=True)
        return build_spend_snapshot(
            self._watchdog_state.get("spend"),
            tokens=self._watchdog_state.get("tokens"),
        )

    def _capture_pre_nudge_spend_from_state(
        self,
        state_path: Path,
        *,
        session_id: str,
        project_id: str,
    ) -> dict[str, Any]:
        """Capture scoped posted spend for an out-of-band review dispatch."""
        latest = read_monitor_state(state_path)
        fallback_spend = latest.get("spend")
        fallback_tokens = latest.get("tokens")
        getter = getattr(self.client, "get_job_event_usage", None)
        if getter is not None:
            response = None
            with contextlib.suppress(Exception):
                response = getter(uuid_or_str(session_id), execution_type_arg(self.execution_type))
            if response is not None:
                kids = [
                    str(x)
                    for x in (latest.get("project_child_ids") or [])
                    if x and str(x) != session_id
                ]
                linked = [
                    str(x)
                    for x in (latest.get("linked_child_session_ids") or [])
                    if x and str(x) != session_id
                ]
                child_usages: dict[str, Any] = {}
                child_errors: dict[str, str] = {}
                for cid in linked:
                    try:
                        child_usages[cid] = getter(
                            uuid_or_str(cid),
                            execution_type_arg(SESSION_USAGE_TYPE),
                        )
                    except Exception as exc:
                        child_errors[cid] = f"{type(exc).__name__}: {exc}"
                spend = posted_session_and_project_usd(
                    response,
                    session_id=session_id,
                    project_child_ids=kids,
                    child_session_ids=linked,
                    child_session_usages=child_usages,
                    child_session_errors=child_errors,
                )
                return build_spend_snapshot(spend, tokens=spend["tokens"])
        return build_spend_snapshot(fallback_spend, tokens=fallback_tokens)

    def _save_watchdog_state(self, **fields: Any) -> None:
        if self._watchdog_state and self.complete_log_dir is not None:
            self._watchdog_state.update(fields)
            now = datetime.now(UTC)
            if self._watchdog_state.get("stage_binding") and self._watchdog_started is not None:
                elapsed = max(0.0, self._monotonic() - self._watchdog_started)
                self._watchdog_state.update(elapsed_s=elapsed, monitor_elapsed_s=elapsed)
                if fields.get("final"):
                    self._watchdog_state["finished_at"] = now.isoformat()
            self._watchdog_state["turn_spend"] = self._current_turn_spend_summary()
            write_monitor_state(
                self.complete_log_dir / MONITOR_STATE_NAME, self._watchdog_state, now=now,
            )

    def _scoped_spend(self, usage: Any, kids: list[str]) -> dict[str, Any]:
        return posted_session_and_project_usd(
            usage,
            session_id=self.last_session_id or "",
            project_child_ids=kids,
            child_session_ids=self._linked_child_session_ids,
            child_session_usages=self._child_session_usage,
            child_session_errors=self._child_session_usage_errors,
            child_session_scope_rejections=self._excluded_child_session_reasons,
        )

    def _refresh_usage(
        self, kids: list[str] | None = None, *, force_child_usage: bool = False
    ) -> Any:
        eid = self.usage_query.execution_id
        getter = getattr(self.client, "get_job_event_usage", None)
        response = None
        if eid and getter is not None:
            with contextlib.suppress(Exception):
                response = getter(uuid_or_str(eid), execution_type_arg(self.execution_type))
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
        extra.update(self._id_extra)
        extra["job_name"] = self.job_name
        extra["kosmos_log_dir"] = str(self.complete_log_dir) if self.complete_log_dir else None
        if api is None:
            self.last_usage = snap.model_copy(update={"extra": extra})
            return None
        if self._sql_usage is not None:
            extra["sql_usage"] = (
                self._last_sql_usage.model_dump(mode="json")
                if self._last_sql_usage is not None else None
            )
        kids = kids if kids is not None else self._this_project_child_ids()
        self._poll_child_session_usage(force_all=force_child_usage)
        spend = self._scoped_spend(response, kids)
        self.last_usage = self._session_chat_snapshot(response, snap, extra, spend)
        rejections = {
            cid: reason for cid, reason in self._excluded_child_session_reasons.items()
            if cid not in spend["unresolved_child_session_lookups"]
        }
        self._save_watchdog_state(
            spend=spend,
            usage_posted=spend["usage_posted"],
            tokens=spend["tokens"],
            project_child_ids=kids,
            linked_child_session_ids=list(self._linked_child_session_ids),
            excluded_child_session_ids=sorted(rejections),
            child_session_scope_rejections=rejections,
        )
        self._note_children_from_usage(response, kids)
        return response

    def _session_chat_snapshot(
        self, usage: Any, snap: UsageSnapshot, extra: dict[str, Any], spend: dict[str, Any]
    ) -> UsageSnapshot:
        """AUT metrics are this session plus this-project trajectories and child sessions."""
        posted = spend["posted_total_usd"]
        child_usd = spend["posted_project_children_usd"]
        extra["persona_tree_remainder_usd"] = _field(usage, "subagent_cost_usd")
        extra["session_chat_usd"] = spend["posted_session_usd"]
        extra["this_project_trajectory_usd"] = spend["posted_project_trajectories_usd"]
        extra["this_project_child_session_usd"] = spend["posted_child_sessions_usd"]
        extra["this_project_child_usd"] = child_usd
        extra["linked_child_session_ids"] = list(self._linked_child_session_ids)
        extra["unposted_child_session_ids"] = list(spend["unposted_child_session_ids"])
        extra["unresolved_child_session_lookups"] = spend["unresolved_child_session_lookups"]
        extra["child_sessions_usage_complete"] = spend["child_sessions_usage_complete"]
        extra["posted_usd_is_lower_bound"] = True
        scoped_toks = spend.get("tokens") or {}
        child_tokens = TokenCounts(
            input=scoped_toks.get("subagent_input_token_count"),
            output=scoped_toks.get("subagent_completion_token_count"),
        )
        return snap.model_copy(
            update={
                "extra": extra,
                "child_tokens": child_tokens,
                "by_model": scoped_model_breakdowns(spend.get("by_model")),
                "cost": CostAmount(
                    amount=posted,
                    currency="USD",
                    kind=CostKind.PROVIDER_OBSERVED,
                    attribution_scope="session_and_this_project",
                ),
                "child_cost": (
                    CostAmount(
                        amount=child_usd,
                        currency="USD",
                        kind=CostKind.PROVIDER_OBSERVED,
                        attribution_scope="this_project_children",
                    )
                    if child_usd is not None
                    else None
                ),
            }
        )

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

    def _project_child_statuses(self) -> dict[str, str]:
        self._last_project_tasks_error = None
        if not self.project_id:
            self._last_project_tasks_error = "missing_project_id"
            return {}
        code, rows, errors = list_project_tasks(self.client, self.project_id)
        if errors:
            self._last_project_tasks_error = str(errors[0].get("detail") or errors[0])
            return {}
        if code and code >= 400:
            self._last_project_tasks_error = f"get_tasks http {code}"
            return {}
        statuses: dict[str, str] = {}
        for row in rows:
            tid = _row_task_id(row)
            if not tid or tid == self.last_session_id:
                continue
            if _payload_project_id(row) not in (None, self.project_id):
                continue
            statuses[tid] = _status(_field(row, "status"))
        return statuses

    def _this_project_child_ids(self) -> list[str]:
        return list(self._project_child_statuses())

    def _conversation_has_send_message(self, conv: Any) -> bool:
        if conv is None:
            return False
        if isinstance(conv, dict):
            messages = conv.get("messages") or []
        else:
            messages = getattr(conv, "messages", None) or []
        for msg in messages:
            data = msg.model_dump() if hasattr(msg, "model_dump") else dict(msg)
            for item in data.get("tool_calls") or []:
                if not isinstance(item, dict):
                    continue
                fn = item.get("function") if isinstance(item.get("function"), dict) else {}
                name = item.get("name") or fn.get("name")
                if name == "send_message":
                    return True
        return False

    def _on_watchdog_signal(self, signum: int, _frame: Any) -> None:
        """Explicit SIGTERM stop: interrupt parent (unverified) and cancel known workers."""
        with contextlib.suppress(Exception):
            self._cancel_inflight(reason="explicit_stop")
        raise KeyboardInterrupt

    def _bind_watchdog_signals(self) -> list[tuple[int, Any]]:
        previous: list[tuple[int, Any]] = []
        previous.append((signal.SIGTERM, signal.getsignal(signal.SIGTERM)))
        signal.signal(signal.SIGTERM, self._on_watchdog_signal)
        return previous

    def _cancel_inflight(self, usage: Any = None, *, reason: str) -> None:
        """Interrupt the Aries chat, then POST cancel on this-project child trajectories.

        Does not resend chat. One pass per run. SDK ``cancel_task`` first GETs lite status
        and may no-op if already terminal. A 200 POST is not proof the provider stopped.
        Session ids are not trajectory ids; they are interrupted, not cancelled.
        """
        if self._cancel_attempts or self._watchdog_state.get("stop_requested"):
            return
        self._stop_reason = reason
        if self.last_session_id:
            self._save_watchdog_state(
                stop_requested=True, stop_reason=reason, monitor_status="stop_requested"
            )
            self._cancel_attempts.append(
                interrupt_chat_session(self.client, self.last_session_id, reason=reason)
            )
            self._save_watchdog_state(
                cancel_attempts=list(self._cancel_attempts),
                interrupted=True,
                stop_confirmed=False,
                stop_outcomes=summarize_stop_attempts(self._cancel_attempts),
                session_turn_observation=interrupt_turn_observation(self._cancel_attempts),
            )
        fn = getattr(self.client, "cancel_task", None)
        eids = set(_execution_ids(usage))
        targets = [
            tid for tid, status in self._project_child_statuses().items()
            if status not in _TERMINAL or tid in eids
        ]
        for tid in targets:
            cancelled_ids = [*self._watchdog_state.get("cancelled_ids", []), tid]
            self._save_watchdog_state(cancelled_ids=cancelled_ids)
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
                self._save_watchdog_state(
                    cancel_attempts=list(self._cancel_attempts),
                    stop_confirmed=False,
                    stop_outcomes=summarize_stop_attempts(self._cancel_attempts),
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

            self._save_watchdog_state(
                cancel_attempts=list(self._cancel_attempts),
                stop_confirmed=False,
                stop_outcomes=summarize_stop_attempts(self._cancel_attempts),
            )

    def _wait_for_posted_usage(self) -> None:
        if self.usage_post_timeout_s <= 0 or self._watchdog_state.get("usage_posted"):
            return
        deadline = self._monotonic() + self.usage_post_timeout_s
        for _ in range(1000):
            if self._monotonic() >= deadline:
                return
            self._refresh_usage()
            if self._watchdog_state.get("usage_posted"):
                return
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                return
            wait = self.poll_interval_s if self.poll_interval_s > 0 else 0.0
            self._sleep(min(wait, remaining) if wait else 0.0)

    def _poll_handoff_settle(
        self, session_id: str, dispatch_status: str, *, budget_s: float,
    ) -> str | None:
        """Attempt one timed, read-only refresh; never infer status from dispatch."""
        def snapshot(status: str | None, usage_refreshed: bool) -> dict[str, Any]:
            return {
                "observed_at": datetime.now(UTC).isoformat(),
                "edison_status": status,
                "usage_refreshed": usage_refreshed,
                "spend": self._watchdog_state.get("spend"),
            }

        before = {**snapshot(None, False), "edison_dispatch_status": dispatch_status or None}
        self._save_watchdog_state(handoff_settle={"at_validation": before})
        status = None
        usage_refreshed = False
        outcome = "budget_unavailable"
        if budget_s > 0 and hasattr(signal, "setitimer") and not any(
            signal.getitimer(signal.ITIMER_REAL)
        ):
            def expired(*_: Any) -> None:
                raise _MonitorDeadline

            previous = signal.signal(signal.SIGALRM, expired)
            try:
                signal.setitimer(signal.ITIMER_REAL, budget_s)
                if self.poll_interval_s > 0:
                    self._sleep(min(self.poll_interval_s, budget_s / 2))
                getter = getattr(self.client, "get_session", None)
                if callable(getter):
                    with contextlib.suppress(Exception):
                        payload = getter(uuid_or_str(session_id))
                        rows = payload if isinstance(payload, list) else [payload]
                        status = next((
                            _status(_field(row, "status")) or None for row in rows
                            if _row_session_id(row) == session_id
                        ), None)
                kids = self._watchdog_state.get("project_child_ids") or []
                usage_refreshed = self._refresh_usage(kids, force_child_usage=True) is not None
                outcome = "polled"
            except _MonitorDeadline:
                outcome = "timed_out"
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, previous)
        self._save_watchdog_state(handoff_settle={
            "at_validation": before,
            "after_poll": {**snapshot(status, usage_refreshed), "outcome": outcome},
        })
        return status

    def _launch_initial(self, task: TaskInput) -> Any:
        project_id = self._ensure_project()
        bases = list(self.attachment_bases) or [Path.cwd()]
        files = normalize_attachments(
            self.attachments,
            (task.context.get("attachments") or task.context.get("kestrel_attachments")),
            bases=bases,
        )
        storage_ids = list(data_storage_ids_from_task(task))
        for name, path in files:
            self._uploaded.extend(self._launch_step(
                f"upload_attachment:{name}", upload_attachments, self.client, project_id,
                [(name, path)],
            ))
        for rec in self._uploaded:
            dsid = rec.get("data_storage_id")
            if dsid:
                storage_ids.append(str(dsid))
        query = render_edison_query(task)
        addenda: list[str] = []
        if self.upload_addendum and self.required_handoff is not None:
            addenda.append(_kosmos_upload_addendum(self.required_handoff.names))
        if self.harness_addendum:
            addenda.append(self.harness_addendum)
        if addenda:
            query = query + "\n\n" + "\n\n".join(addenda)
        path_in_query = any(
            str(path) in query or path.name in query for _, path in files if path.name
        )
        self._send_meta = {
            "n_attachments": len(self._uploaded),
            "attachment_names": [r.get("name") for r in self._uploaded if r.get("name")],
            "attachment_bytes": [r.get("bytes") for r in self._uploaded],
            "data_storage_ids": [str(s) for s in storage_ids],
            "query_contains_attachment_path": path_in_query,
            "n_user_sends": 0,
            "span_addendum_sent": False,
            "continue_sent": False,
        }
        send_kw: dict[str, Any] = {
            "project_id": uuid_or_str(project_id),
            "message": query,
            "job_name": self.job_name,
            **self._sandbox_options(),
        }
        if storage_ids:
            send_kw["data_storage_ids"] = storage_ids
        return self._launch_step("send_chat_message", self.client.send_chat_message, **send_kw)

    def _sandbox_options(self) -> dict[str, int]:
        return {} if self.ttl_seconds is None else {"ttl_seconds": self.ttl_seconds}

    @staticmethod
    def _sent_session_id(sent: Any) -> str | None:
        return as_id(sent if isinstance(sent, (str, UUID)) else _field(sent, "session_id"))

    def run(
        self,
        task: TaskInput,
        *,
        stage_binding: dict[str, Any] | None = None,
        resume_state: dict[str, Any] | None = None,
        continuation: str | None = None,
        exclude_child_session_ids: Iterable[str] | None = None,
        exclude_project_ids: Iterable[str] | None = None,
        allow_app_continuation: bool = True,
        stop_on_sigterm: bool = True,
        no_follow_up: bool = False,
    ) -> AgentResponse:
        self.last_session_elapsed_s = None
        self.setup_timed_out_before_dispatch = False
        self._launch_steps = []
        self._dispatch_attempted = False
        for raw_cid in exclude_child_session_ids or ():
            nid = _norm_session_id(raw_cid)
            if nid:
                self._exclude_child_session_ids.add(nid)
        for raw_pid in exclude_project_ids or ():
            nid = _norm_session_id(raw_pid)
            if nid:
                self._exclude_project_ids.add(nid)
        if self.complete_log_dir is None:
            self.complete_log_dir = default_kosmos_log_root() / uuid4().hex[:12]
        dest = self.complete_log_dir
        state_path = dest / MONITOR_STATE_NAME
        if no_follow_up and (
            self.required_handoff is None or resume_state is not None
            or self.cancel_when_child_appears or self.max_children is not None
        ):
            raise ValueError("No-follow-up requires a fresh handoff-gated run without child stops")
        policy = None if no_follow_up else self.handoff_continuation
        if policy is not None and self.required_handoff is None:
            raise ValueError("Handoff-gated continuation requires required_handoff")
        auto_continue = (
            not no_follow_up and allow_app_continuation and self.timeout_s is not None
            and resume_state is None and policy is None
        )
        if self.timeout_s is None and self.required_handoff is None:
            raise ValueError("Kosmos execution without an observation timeout requires a handoff")
        segments: list[dict[str, Any]] = []
        start_posted = None
        if resume_state is not None:
            if not continuation or not continuation.strip() or not stage_binding:
                raise ValueError("Kosmos resume requires a stage binding and continuation message")
            prior = resume_state
            if (
                self.last_session_id is not None
                or not stage_bindings_match(prior.get("stage_binding"), stage_binding)
                or prior.get("deployment_provenance") != self.deployment_provenance()
                or prior.get("complete_log_dir") != str(dest.resolve())
                or prior.get("final") is not True
                or prior.get("continuation_dispatch") == "pending"
                or prior.get("monitor_status") == "handoff_validated"
            ):
                raise ValueError("Kosmos resume requires a fresh executor and eligible receipt")
            for key in ("persona_id", "project_id"):
                saved = prior.get(key)
                if not saved or getattr(self, key) not in (None, saved):
                    raise ValueError(f"Kosmos resume {key} mismatch")
                setattr(self, key, saved)
            session_id = prior["session_id"]
            segments = list(prior["segments"])
            start_posted = prior["spend"].get("posted_total_usd")
            prior_linked = prior.get("linked_child_session_ids") or []
        else:
            prior_linked = []
            if continuation is not None:
                raise ValueError("Kosmos continuation requires resume state")
            if self.project_id is None:
                start_posted = 0.0  # A new session and project have no prior posted spend.
            if state_path.exists() or (dest / "manifest.json").exists():
                raise ValueError(f"Kosmos complete-log destination already contains a run: {dest}")
            dest.mkdir(parents=True, exist_ok=True)
            sent = self._launch_initial(task)
            session_id = self._sent_session_id(sent)
            if not session_id:
                raise RuntimeError("send_chat_message returned no session_id")

        project_id = self.project_id
        self.last_session_id = session_id
        if isinstance(prior_linked, list) and prior_linked:
            verified_prior = self._verify_child_session_candidates(prior_linked)
            if verified_prior:
                self._record_linked_child_sessions(verified_prior, source="resume_state")
        launched = datetime.now(UTC).isoformat()
        self._watchdog_started = self._monotonic()
        self._watchdog_state = {
            "schema_version": MONITOR_SCHEMA,
            "session_id": session_id,
            "project_id": project_id,
            "persona_id": self.persona_id,
            "job_name": self.job_name,
            "deployment_provenance": self.deployment_provenance(),
            "complete_log_dir": str(dest.resolve()),
            "observation_timeout_s": self.timeout_s,
            "observation_exit_reason": None,
            "launched_at": launched,
            "ttl_seconds": self.ttl_seconds,
            "spend": self._scoped_spend(None, []),
            "usage_posted": False,
            "tokens": _session_tokens(None),
            "posted_usd_is_lower_bound": True,
            "stop_requested": False,
            "stop_confirmed": False,
            "stop_outcomes": summarize_stop_attempts([]),
            "kosmos_complete": False,
            "monitor_status": "launched",
            "linked_child_session_ids": list(self._linked_child_session_ids),
        }
        if stage_binding is not None:
            self._watchdog_state.update(
                stage_binding=stage_binding,
                finished_at=None,
                n_messages=None,
                handoff_complete=False,
                project_task_statuses={},
                child_session_statuses={},
                segmented_run=resume_state is not None,
                resume_of=segments[-1]["segment_id"] if segments else None,
                segment_elapsed_s=0.0,
                segments=[*segments, {
                    "segment_id": uuid4().hex,
                    "launched_at": launched,
                    "observation_timeout_s": self.timeout_s,
                    "ttl_seconds": self.ttl_seconds,
                    "starting_posted_usd": start_posted,
                }],
            )
        if policy is not None:
            prior_hc = (
                resume_state.get("handoff_continuation")
                if isinstance(resume_state, dict)
                else None
            )
            prior_dispatches = (
                [dict(d) for d in prior_hc.get("dispatches", []) if isinstance(d, dict)]
                if isinstance(prior_hc, dict)
                else []
            )
            prior_reviews = (
                [dict(r) for r in prior_hc.get("reviews", []) if isinstance(r, dict)]
                if isinstance(prior_hc, dict)
                else []
            )
            prior_pending_review_id = (
                prior_hc.get("pending_review_id") if isinstance(prior_hc, dict) else None
            )
            self._watchdog_state["handoff_continuation"] = handoff_continuation_snapshot(
                policy,
                prior_dispatches,
                completion_gate=HEURISTIC_IDLE_GATE_KIND,
                provider_completion_verified=False,
                limit_reached=bool(
                    isinstance(prior_hc, dict) and prior_hc.get("limit_reached")
                ),
                blocked_reason=(
                    prior_hc.get("blocked_reason")
                    if isinstance(prior_hc, dict)
                    else None
                ),
                reviews=prior_reviews or None,
                pending_review_id=prior_pending_review_id,
            )
        self._watchdog_state.update(
            no_follow_up=no_follow_up,
            required_outputs=list(self.required_handoff.names) if self.required_handoff else [],
            upstream_session_ids=sorted(self._exclude_child_session_ids),
            upstream_project_ids=sorted(self._exclude_project_ids),
        )
        if resume_state is not None:
            sent = self._dispatch_continuation(state_path, resume_state, continuation)
        else:
            write_json(dest / "launch.json", {
                **self._watchdog_state,
                "steps": self._launch_steps,
                "dispatch_attempted": self._dispatch_attempted,
            })
            self._save_watchdog_state()
        print(f"kosmos session_id={session_id} project_id={project_id} "
              f"state={state_path.resolve()} complete_log={dest.resolve()}", flush=True)
        self._n_user_sends = 1
        self._send_meta["n_user_sends"] = 1
        send_status = _status(_field(sent, "status"))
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
            "n_attachments": len(self._uploaded),
            "attachment_names": [r.get("name") for r in self._uploaded if r.get("name")],
            "data_storage_ids": [r.get("data_storage_id") for r in self._uploaded],
            "deployment_provenance": self.deployment_provenance(),
        }
        if self._chat_failed(send_status):
            self._finish_harvest()
            self._save_watchdog_state(monitor_status="incomplete", final=True)
            raise RuntimeError(f"kosmos chat {session_id} dispatch status {send_status}")

        started = self._monotonic()
        deadline = started + self.timeout_s if self.timeout_s is not None else None
        usage = None
        conv = None
        handoff_validated = False
        exit_remote_status = None
        timed_out = False
        continued_gate = None
        idle_handoff_reason: str | None = None
        last_handoff_cache_key: tuple[Any, ...] | None = None
        last_handoff_result: HandoffCheckResult | None = None
        settle_seconds = (
            policy.settle_seconds if policy is not None else self.idle_handoff_settle_s
        )
        settle_tracker = (
            SettleTracker(settle_seconds) if self.required_handoff is not None else None
        )

        def _check_handoff_cached(
            names: set[str] | None,
            entry_rows: list[dict[str, Any]] | None,
            current_conv: Any,
        ) -> HandoffCheckResult:
            nonlocal last_handoff_cache_key, last_handoff_result
            assert self.required_handoff is not None
            if names is None:
                return HandoffCheckResult("unreadable", "project_search_failed")
            required = set(self.required_handoff.names)
            if not (required <= names):
                return HandoffCheckResult(
                    "invalid", "missing_handoff_files", missing=tuple(sorted(required - names))
                )
            rev_sig, has_rev_meta = project_entry_revision_key(entry_rows or (), required)
            cache_key: tuple[Any, ...] = (
                (rev_sig, None)
                if has_rev_meta
                else (rev_sig, _conversation_tail_key(current_conv))
            )
            if (
                last_handoff_result is not None
                and last_handoff_result.outcome != "unreadable"
                and cache_key == last_handoff_cache_key
            ):
                return last_handoff_result
            result = self._check_required_handoff(dest, session_id, names)
            if result.outcome != "unreadable":
                last_handoff_cache_key = cache_key
                last_handoff_result = result
            return result

        bound = self._bind_watchdog_signals() if stop_on_sigterm else []
        try:
            while deadline is None or self._monotonic() < deadline:
                self._last_project_tasks_error = None
                statuses = self._project_child_statuses()
                self._discover_project_child_sessions()
                worker_error = self._last_project_tasks_error
                usage = self._refresh_usage(list(statuses))
                used_ids = set(_execution_ids(usage))
                kids = [tid for tid, status in statuses.items()
                        if status not in _TERMINAL or tid in used_ids]
                conv_fn = getattr(self.client, "get_conversation", None)
                if conv_fn is not None:
                    try:
                        conv = conv_fn(uuid_or_str(session_id), limit=50)
                    except TypeError:
                        conv = conv_fn(uuid_or_str(session_id))
                    except PermissionError:
                        if not allow_app_continuation:
                            raise
                        conv = None
                    except Exception:
                        conv = None
                if self._discover_transcript_child_sessions(conv):
                    usage = self._refresh_usage(list(statuses))
                    used_ids = set(_execution_ids(usage))
                elapsed = self._monotonic() - started
                if stage_binding is not None:
                    self._save_watchdog_state(
                        monitor_status="watching",
                        polled_at=datetime.now(UTC).isoformat(),
                        segment_elapsed_s=elapsed,
                        n_messages=len(_messages(conv)) if conv is not None else None,
                        project_task_statuses={
                            tid: status or None for tid, status in statuses.items()
                        },
                        child_session_statuses=self.child_session_statuses(),
                    )
                self._apply_structured_send_message_roles(conv)
                if (
                    not allow_app_continuation and app_channel_waiting(conv)
                    and (unrec := _unrecoverable_app_gate_reason(conv)) is not None
                ):
                    self._stop_reason = f"handoff_blocked:{unrec}"
                    self._send_meta["continue_skipped_reason"] = unrec
                    break
                if self.required_handoff is None and auto_continue:
                    if (
                        app_channel_waiting(conv)
                        and isinstance(stage_binding, Mapping)
                        and stage_binding.get("handoff_source_name")
                    ):
                        observed_at = self._monotonic()
                        if deadline is not None and observed_at >= deadline:
                            timed_out = True
                            break
                        binding_result = self._check_stage_binding_handoff(
                            dest, session_id, stage_binding
                        )
                        if binding_result.outcome == "valid" and binding_result.selected:
                            self.last_session_elapsed_s = observed_at - started
                            handoff_validated = True
                            break
                        if binding_result.outcome == "invalid":
                            if (unrec := _unrecoverable_app_gate_reason(conv)) is not None:
                                self._stop_reason = f"handoff_blocked:{unrec}"
                                self._send_meta["continue_skipped_reason"] = unrec
                                break
                            self._maybe_continue_after_app_gate(conv)
                    else:
                        if (
                            app_channel_waiting(conv)
                            and (unrec := _unrecoverable_app_gate_reason(conv)) is not None
                        ):
                            self._stop_reason = f"handoff_blocked:{unrec}"
                            self._send_meta["continue_skipped_reason"] = unrec
                            break
                        self._maybe_continue_after_app_gate(conv)
                self._resolve_pending_roles(kids)
                for kid in kids:
                    self._emit_unknown_child(kid)
                self._seen_child_ids.update(kids)
                if self.cancel_when_child_appears and kids:
                    saw_send = self._conversation_has_send_message(conv)
                    named = self._has_named_child_role(kids)
                    pending = self._has_unresolved_pending()
                    if named or (saw_send and not pending):
                        if resume_state is None:
                            self._maybe_span_addendum(kids)
                        self._cancel_inflight(usage, reason="child_trajectory")
                        break
                if self.max_children is not None and len(kids) >= self.max_children > 0:
                    if resume_state is None:
                        self._maybe_span_addendum(kids)
                    self._cancel_inflight(usage, reason="max_children")
                    break
                if self.required_handoff is not None:
                    assert settle_tracker is not None
                    snapshot = project_entry_snapshot(self.client, project_id)
                    names = None if snapshot is None else snapshot[0]
                    entry_rows = None if snapshot is None else snapshot[1]
                    assessment = _evaluate_heuristic_turn_idle(conv, statuses, worker_error)
                    settled = settle_tracker.observe(assessment, self._monotonic())
                    workers_terminal = (
                        worker_error is None
                        and all(s in _WORKER_TERMINAL for s in statuses.values())
                    )
                    handoff_result: HandoffCheckResult | None = None
                    if (
                        workers_terminal
                        and names is not None
                        and set(self.required_handoff.names) <= names
                    ):
                        observed_at = self._monotonic()
                        if deadline is not None and observed_at >= deadline:
                            timed_out = True
                            break
                        handoff_result = _check_handoff_cached(names, entry_rows, conv)
                        if handoff_result.outcome == "valid" and handoff_result.selected:
                            self.last_session_elapsed_s = observed_at - started
                            handoff_validated = True
                            break

                    if policy is None:
                        just_continued = False
                        if auto_continue and (gate := _acknowledged_app_gate(conv)):
                            if handoff_result is None:
                                observed_at = self._monotonic()
                                if deadline is not None and observed_at >= deadline:
                                    timed_out = True
                                    break
                                handoff_result = _check_handoff_cached(names, entry_rows, conv)
                                if handoff_result.outcome == "valid" and handoff_result.selected:
                                    self.last_session_elapsed_s = observed_at - started
                                    handoff_validated = True
                                    break
                            if handoff_result.outcome == "invalid":
                                if (unrec := _unrecoverable_app_gate_reason(conv)) is not None:
                                    self._stop_reason = f"handoff_blocked:{unrec}"
                                    self._send_meta["continue_skipped_reason"] = unrec
                                    break
                                if self._maybe_continue_after_app_gate(conv):
                                    continued_gate = gate
                                    settle_tracker.reset()
                                    just_continued = True
                                elif continued_gate is not None and continued_gate != gate:
                                    self._stop_reason = "handoff_blocked"
                                    break
                        if not just_continued and assessment.state == "idle" and settled:
                            if handoff_result is None:
                                observed_at = self._monotonic()
                                if deadline is not None and observed_at >= deadline:
                                    timed_out = True
                                    break
                                handoff_result = _check_handoff_cached(names, entry_rows, conv)
                                if handoff_result.outcome == "valid" and handoff_result.selected:
                                    self.last_session_elapsed_s = observed_at - started
                                    handoff_validated = True
                                    break
                            if handoff_result.outcome == "invalid":
                                idle_handoff_reason = handoff_result.reason
                                self._stop_reason = "pending_handoff"
                                break
                    else:
                        if (
                            _acknowledged_app_gate(conv)
                            and (unrec := _unrecoverable_app_gate_reason(conv)) is not None
                        ):
                            if handoff_result is None:
                                observed_at = self._monotonic()
                                if deadline is not None and observed_at >= deadline:
                                    timed_out = True
                                    break
                                handoff_result = _check_handoff_cached(names, entry_rows, conv)
                                if handoff_result.outcome == "valid" and handoff_result.selected:
                                    self.last_session_elapsed_s = observed_at - started
                                    handoff_validated = True
                                    break
                            if handoff_result.outcome == "invalid":
                                self._stop_reason = f"handoff_blocked:{unrec}"
                                self._send_meta["continue_skipped_reason"] = unrec
                                break
                        if assessment.state == "idle" and settled:
                            if handoff_result is None:
                                observed_at = self._monotonic()
                                if deadline is not None and observed_at >= deadline:
                                    timed_out = True
                                    break
                                handoff_result = _check_handoff_cached(names, entry_rows, conv)
                                if handoff_result.outcome == "valid" and handoff_result.selected:
                                    self.last_session_elapsed_s = observed_at - started
                                    handoff_validated = True
                                    break
                            if handoff_result.outcome == "invalid":
                                dispatches_now, _ = self._load_handoff_continuation_parts(
                                    state_path
                                )
                                ambiguity = classify_handoff_ambiguity(
                                    policy=policy,
                                    assessment=assessment,
                                    handoff=handoff_result,
                                    dispatches=dispatches_now,
                                )
                                if ambiguity is not None:
                                    action = self._handle_ambiguous_handoff_review(
                                        state_path=state_path,
                                        dest=dest,
                                        session_id=session_id,
                                        project_id=project_id,
                                        policy=policy,
                                        assessment=assessment,
                                        handoff=handoff_result,
                                        conv=conv,
                                        statuses=statuses,
                                        worker_error=worker_error,
                                        ambiguity=ambiguity,
                                    )
                                else:
                                    action = self._maybe_dispatch_handoff_nudge(
                                        state_path=state_path,
                                        policy=policy,
                                        assessment=assessment,
                                        handoff=handoff_result,
                                    )
                                if action == "handoff_valid":
                                    self.last_session_elapsed_s = self._monotonic() - started
                                    handoff_validated = True
                                    break
                                if action == "dispatched":
                                    settle_tracker.reset()
                                elif action == "review_required":
                                    self._stop_reason = "handoff_review_required"
                                    break
                                elif action == "reviewer_failed":
                                    self._stop_reason = "handoff_review_failed"
                                    break
                                elif action == "review_stopped":
                                    self._stop_reason = "handoff_review_stopped"
                                    break
                                elif action == "review_rejected":
                                    self._stop_reason = "handoff_review_rejected"
                                    break
                                elif action == "limit_reached":
                                    self._stop_reason = "handoff_nudge_limit_reached"
                                    break
                                elif action == "unknown_outcome":
                                    self._stop_reason = "handoff_nudge_outcome_unknown"
                                    break
                                elif action == "dispatch_failed":
                                    self._stop_reason = "handoff_nudge_dispatch_failed"
                                    break
                if self.poll_interval_s:
                    remaining = (
                        self.poll_interval_s if deadline is None else deadline - self._monotonic()
                    )
                    if remaining > 0:
                        self._sleep(min(self.poll_interval_s, remaining))
            else:
                timed_out = True
            if self.last_session_elapsed_s is None:
                self.last_session_elapsed_s = self._monotonic() - started
            if handoff_validated and stage_binding is not None:
                budget = 5.0 if deadline is None else min(5.0, deadline - self._monotonic())
                exit_remote_status = self._poll_handoff_settle(
                    session_id, send_status, budget_s=budget,
                )
            else:
                self._wait_for_posted_usage()
            self._save_watchdog_state(monitor_status="harvesting")
            print(
                f"kosmos harvesting session_id={session_id} "
                f"handoff_validated={handoff_validated} complete_log={dest.resolve()}",
                flush=True,
            )
            self._finish_harvest()
        except KeyboardInterrupt:
            exit_reason = (
                "explicit_stop" if self._watchdog_state.get("stop_requested") else "local_detach"
            )
            with contextlib.suppress(Exception):
                self._save_watchdog_state(
                    observation_exit_reason=exit_reason,
                    monitor_status="incomplete",
                    final=True,
                    stop_confirmed=False,
                    stop_outcomes=summarize_stop_attempts(self._cancel_attempts),
                )
            with contextlib.suppress(Exception):
                self._finish_harvest()
            if self.timeout_s is None and exit_reason == "local_detach":
                raise AgentIncomplete(
                    "Local observation interrupted; provider completion unknown"
                ) from None
            raise
        except Exception:
            with contextlib.suppress(Exception):
                self._save_watchdog_state(
                    observation_exit_reason="error",
                    monitor_status="incomplete",
                    final=True,
                )
            with contextlib.suppress(Exception):
                self._finish_harvest()
            raise
        finally:
            for sig, prev in bound:
                signal.signal(sig, prev)
            if stage_binding is not None:
                self._save_watchdog_state(segment_elapsed_s=(
                    self.last_session_elapsed_s
                    if self.last_session_elapsed_s is not None else self._monotonic() - started
                ))
            if self._watchdog_state.get("stop_requested"):
                self._save_watchdog_state(
                    monitor_status="incomplete",
                    final=True,
                    stop_confirmed=False,
                    stop_outcomes=summarize_stop_attempts(self._cancel_attempts),
                )

        mapped = self._map_response(conv)
        mapped.metadata.update(self._manifest_meta(self.complete_log_dir or Path(".")))
        mapped.metadata["edison_job_name"] = self.job_name
        mapped.metadata["edison_dispatch_status"] = send_status or None
        mapped.metadata["edison_status"] = send_status or None
        if self._stop_reason:
            mapped.metadata["stop_reason"] = self._stop_reason
            mapped.metadata["cancel_n_attempts"] = len(self._cancel_attempts)
        mapped.trace = self._thin_trace(self.complete_log_dir)
        if handoff_validated and (
            self.required_handoff is not None
            or (isinstance(stage_binding, Mapping) and stage_binding.get("handoff_source_name"))
        ):
            if self.required_handoff is not None:
                _, _, selected = select_splice_handoff(
                    dest, **self.required_handoff.kwargs(session_id)
                )
            else:
                assert isinstance(stage_binding, Mapping)
                _, selected = verify_stage_handoff(
                    dest, stage_binding=stage_binding, expected_session_id=session_id
                )
            if selected is not None:
                self._save_watchdog_state(
                    monitor_status="handoff_validated",
                    observation_exit_reason="handoff_complete",
                    handoff_complete=True,
                    final=True,
                )
                mapped.metadata["handoff_validated"] = True
                mapped.metadata["edison_status_at_exit"] = exit_remote_status
                mapped.metadata["edison_status"] = "stopped_on_handoff"
                return mapped
            self._save_watchdog_state(monitor_status="incomplete", final=True)
            raise AgentIncomplete("handoff changed during final harvest", response=mapped)
        if self._stop_reason == "handoff_blocked":
            self._save_watchdog_state(monitor_status="incomplete", final=True)
            raise AgentIncomplete("handoff_blocked: another app gate after one continuation",
                                  response=mapped)
        if self._stop_reason and self._stop_reason.startswith("handoff_blocked:"):
            reason_detail = self._stop_reason.split(":", 1)[1]
            self._save_watchdog_state(
                monitor_status="incomplete",
                observation_exit_reason="handoff_blocked",
                stop_reason=self._stop_reason,
                final=True,
            )
            raise AgentIncomplete(
                f"handoff_blocked ({reason_detail}): unrecoverable platform error on app gate; "
                "continuation skipped",
                response=mapped,
            )
        if self._stop_reason == "pending_handoff":
            self._save_watchdog_state(
                observation_exit_reason="pending_handoff",
                monitor_status="incomplete",
                final=True,
                stop_requested=False,
                stop_confirmed=False,
            )
            detail = idle_handoff_reason or "pending_handoff"
            raise AgentIncomplete(
                f"kosmos session {session_id}: turn settled idle without a valid handoff "
                f"({detail}); continuation disabled",
                response=mapped,
            )
        if self._stop_reason == "handoff_nudge_limit_reached":
            self._save_watchdog_state(
                observation_exit_reason="handoff_nudge_limit_reached",
                monitor_status="incomplete",
                final=True,
                stop_requested=False,
                stop_confirmed=False,
            )
            raise AgentIncomplete(
                f"kosmos session {session_id}: handoff continuation limit reached "
                "without a valid handoff",
                response=mapped,
            )
        if self._stop_reason == "handoff_nudge_outcome_unknown":
            self._save_watchdog_state(
                observation_exit_reason="handoff_nudge_outcome_unknown",
                monitor_status="incomplete",
                final=True,
                stop_requested=False,
                stop_confirmed=False,
            )
            raise AgentIncomplete(
                f"kosmos session {session_id}: handoff continuation dispatch outcome unknown; "
                "automatic resend disabled",
                response=mapped,
            )
        if self._stop_reason == "handoff_nudge_dispatch_failed":
            self._save_watchdog_state(
                observation_exit_reason="handoff_nudge_dispatch_failed",
                monitor_status="incomplete",
                final=True,
                stop_requested=False,
                stop_confirmed=False,
            )
            raise AgentIncomplete(
                f"kosmos session {session_id}: handoff continuation dispatch failed",
                response=mapped,
            )
        if self._stop_reason in {
            "handoff_review_required",
            "handoff_review_failed",
            "handoff_review_stopped",
            "handoff_review_rejected",
        }:
            self._save_watchdog_state(
                observation_exit_reason=self._stop_reason,
                monitor_status="incomplete",
                final=True,
                stop_requested=False,
                stop_confirmed=False,
            )
            raise AgentIncomplete(
                f"kosmos session {session_id}: {self._stop_reason} "
                f"(inspect {state_path.resolve()})",
                response=mapped,
            )
        if timed_out:
            self._save_watchdog_state(
                observation_exit_reason="observation_timeout",
                monitor_status="incomplete",
                final=True,
                stop_requested=False,
                stop_confirmed=False,
            )
            raise AgentIncomplete(
                f"kosmos session {session_id}: local observation timeout of {self.timeout_s}s "
                "reached; remote turn not stopped; provider completion unknown",
                response=mapped,
            )
        raise AgentIncomplete(
            f"kosmos session {session_id}: stop requested ({self._stop_reason}); "
            "provider completion unknown",
            response=mapped,
        )

    def _check_required_handoff(
        self,
        dest: Path,
        session_id: str,
        names: set[str] | None,
    ) -> HandoffCheckResult:
        """Validate the run-linked handoff, distinguishing valid, invalid, and unreadable."""
        assert self.required_handoff is not None
        if names is None:
            return HandoffCheckResult("unreadable", "project_search_failed")
        required = set(self.required_handoff.names)
        if not (required <= names):
            return HandoffCheckResult(
                "invalid", "missing_handoff_files", missing=tuple(sorted(required - names))
            )
        prev_skip = self._skip_trajectories_during_harvest
        self._skip_trajectories_during_harvest = True
        try:
            self.complete_log(dest)
        finally:
            self._skip_trajectories_during_harvest = prev_skip
        man = self.last_manifest or {}
        metadata_errors = [
            err for err in (man.get("errors") or [])
            if isinstance(err, dict)
            and err.get("op") in {"search_data_storage", "get_data_storage_entry"}
        ]
        if metadata_errors:
            return HandoffCheckResult("unreadable", "artifact_read_failed")
        status, missing, selected = select_splice_handoff(
            dest, **self.required_handoff.kwargs(session_id)
        )
        if selected is not None:
            return HandoffCheckResult("valid", "handoff_valid", selected=selected)
        download_errors = [
            err for err in (man.get("errors") or [])
            if isinstance(err, dict)
            and err.get("op") == "download_data_storage_signed_url"
            and (not err.get("name") or err.get("name") in required)
        ]
        if download_errors:
            return HandoffCheckResult("unreadable", "artifact_read_failed")
        undownloaded = undownloaded_named_entries(dest, required)
        if undownloaded:
            return HandoffCheckResult(
                "unreadable",
                "artifact_read_failed",
                missing=tuple(undownloaded),
            )
        return HandoffCheckResult("invalid", f"handoff_{status}", missing=tuple(missing))

    def _check_stage_binding_handoff(
        self,
        dest: Path,
        session_id: str,
        stage_binding: Mapping[str, Any],
    ) -> HandoffCheckResult:
        """Validate a stage_binding handoff in project storage when required_handoff is unset."""
        source_name = stage_binding.get("handoff_source_name")
        if not isinstance(source_name, str) or not source_name.strip():
            return HandoffCheckResult("invalid", "missing_handoff_binding")
        prev_skip = self._skip_trajectories_during_harvest
        self._skip_trajectories_during_harvest = True
        try:
            self.complete_log(dest)
        finally:
            self._skip_trajectories_during_harvest = prev_skip
        man = self.last_manifest or {}
        metadata_errors = [
            err
            for err in (man.get("errors") or [])
            if isinstance(err, dict)
            and err.get("op") in {"search_data_storage", "get_data_storage_entry"}
        ]
        if metadata_errors:
            return HandoffCheckResult("unreadable", "artifact_read_failed")
        status, selected = verify_stage_handoff(
            dest,
            stage_binding=stage_binding,
            expected_session_id=session_id,
        )
        if status == "available" and selected is not None:
            return HandoffCheckResult("valid", "handoff_valid", selected=selected)
        download_errors = [
            err
            for err in (man.get("errors") or [])
            if isinstance(err, dict)
            and err.get("op") == "download_data_storage_signed_url"
        ]
        if download_errors:
            return HandoffCheckResult("unreadable", "artifact_read_failed")
        return HandoffCheckResult("invalid", f"handoff_{status}")

    def _load_handoff_continuation_parts(
        self,
        state_path: Path,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        persisted = read_monitor_state(state_path) if state_path.is_file() else {}
        persisted_hc = persisted.get("handoff_continuation")
        local_hc = self._watchdog_state.get("handoff_continuation") or {}
        if isinstance(persisted_hc, dict) and isinstance(persisted_hc.get("dispatches"), list):
            dispatches = [dict(d) for d in persisted_hc["dispatches"] if isinstance(d, dict)]
        else:
            dispatches = [
                dict(d) for d in (local_hc.get("dispatches") or []) if isinstance(d, dict)
            ]
        if isinstance(persisted_hc, dict) and isinstance(persisted_hc.get("reviews"), list):
            reviews = [dict(r) for r in persisted_hc["reviews"] if isinstance(r, dict)]
        else:
            reviews = [dict(r) for r in (local_hc.get("reviews") or []) if isinstance(r, dict)]
        return dispatches, reviews

    def _send_handoff_nudge_once(
        self,
        *,
        session_id: str,
        project_id: str,
        message: str,
    ) -> tuple[NudgeSendOutcome, str | None, str | None]:
        send = getattr(self.client, "send_chat_message", None)
        if not callable(send):
            return "unknown", None, "client has no send_chat_message"
        sent = send(
            session_id=uuid_or_str(session_id),
            project_id=uuid_or_str(project_id),
            message=message,
            job_name=self.job_name,
            **self._sandbox_options(),
        )
        returned_sid = self._sent_session_id(sent)
        if returned_sid != session_id:
            return (
                "unknown",
                None,
                f"session_id mismatch: expected {session_id!r}, got {returned_sid!r}",
            )
        dispatch_status = _status(_field(sent, "status"))
        if self._chat_failed(dispatch_status):
            return (
                "failed",
                dispatch_status or None,
                f"provider returned dispatch status {dispatch_status}",
            )
        return "confirmed", dispatch_status or None, None

    def _build_review_evidence_for_kosmos(
        self,
        *,
        dest: Path,
        policy: HandoffContinuationPolicy,
        assessment: TurnIdleAssessment,
        handoff: HandoffCheckResult,
        dispatches: list[dict[str, Any]],
        conv: Any,
        statuses: dict[str, str],
        worker_error: str | None,
    ) -> tuple[str | None, dict[str, Any]]:
        assert self.required_handoff is not None
        if handoff.outcome == "unreadable":
            checkpoint_digest, candidate_summaries = None, []
        else:
            checkpoint_digest, candidate_summaries = _handoff_candidate_summaries(
                dest, self.required_handoff
            )
        msgs = [_message_dict(m) for m in _messages(conv)]
        evidence = build_handoff_review_evidence(
            policy=policy,
            assessment=assessment,
            handoff=handoff,
            dispatches=dispatches,
            worker_statuses=statuses,
            worker_error=worker_error,
            required_files=self.required_handoff.names,
            source_name=self.required_handoff.source_name,
            candidate_summaries=candidate_summaries,
            checkpoint_digest=checkpoint_digest,
            transcript_messages=msgs,
        )
        return checkpoint_digest, evidence

    def _recheck_live_state_for_review(
        self,
        *,
        dest: Path,
        session_id: str,
        project_id: str,
        policy: HandoffContinuationPolicy,
        dispatches: list[dict[str, Any]],
    ) -> tuple[TurnIdleAssessment, HandoffCheckResult, str]:
        """Re-read live Kosmos workers, conversation, and handoff before any dispatch."""
        prev_project_id = self.project_id
        prev_session_id = self.last_session_id
        self.project_id = project_id
        self.last_session_id = session_id
        try:
            self._last_project_tasks_error = None
            statuses = self._project_child_statuses()
            worker_error = self._last_project_tasks_error
            conv = None
            conv_fn = getattr(self.client, "get_conversation", None)
            if conv_fn is not None:
                try:
                    conv = conv_fn(uuid_or_str(session_id), limit=50)
                except TypeError:
                    conv = conv_fn(uuid_or_str(session_id))
                except Exception:
                    conv = None
            live_assessment = _evaluate_heuristic_turn_idle(conv, statuses, worker_error)
            names = project_entry_names(self.client, project_id)
            live_handoff = self._check_required_handoff(dest, session_id, names)
            _, live_evidence = self._build_review_evidence_for_kosmos(
                dest=dest,
                policy=policy,
                assessment=live_assessment,
                handoff=live_handoff,
                dispatches=dispatches,
                conv=conv,
                statuses=statuses,
                worker_error=worker_error,
            )
            return live_assessment, live_handoff, compute_evidence_digest(live_evidence)
        finally:
            self.project_id = prev_project_id
            self.last_session_id = prev_session_id

    def _handle_ambiguous_handoff_review(
        self,
        *,
        state_path: Path,
        dest: Path,
        session_id: str,
        project_id: str | None,
        policy: HandoffContinuationPolicy,
        assessment: TurnIdleAssessment,
        handoff: HandoffCheckResult,
        conv: Any,
        statuses: dict[str, str],
        worker_error: str | None,
        ambiguity: tuple[AmbiguityReason, str],
    ) -> str:
        """Persist a shared review packet and handle optional in-loop reviewer responses."""
        assert assessment.turn_key is not None
        dispatches, reviews = self._load_handoff_continuation_parts(state_path)
        checkpoint_digest, evidence = self._build_review_evidence_for_kosmos(
            dest=dest,
            policy=policy,
            assessment=assessment,
            handoff=handoff,
            dispatches=dispatches,
            conv=conv,
            statuses=statuses,
            worker_error=worker_error,
        )
        binding = (
            self._watchdog_state.get("stage_binding")
            if isinstance(self._watchdog_state.get("stage_binding"), dict)
            else {}
        )
        review_req = build_handoff_review_request(
            ambiguity_reason=ambiguity[0],
            ambiguity_summary=ambiguity[1],
            session_id=session_id,
            turn_key=assessment.turn_key,
            evidence=evidence,
            stage_id=binding.get("stage_id") or (
                self.required_handoff.stage_id if self.required_handoff else None
            ),
            pipeline_id=binding.get("pipeline_id"),
            project_id=project_id,
            checkpoint_digest=checkpoint_digest,
        )
        review_dict = review_req.to_dict()
        reviews.append(review_dict)
        review_idx = len(reviews) - 1

        def _persist(
            *,
            blocked_reason: str | None = None,
            pending_review_id: str | None = review_req.review_id,
        ) -> None:
            self._save_watchdog_state(
                handoff_continuation=handoff_continuation_snapshot(
                    policy,
                    dispatches,
                    completion_gate=assessment.gate_kind,
                    provider_completion_verified=assessment.provider_completion_verified,
                    blocked_reason=blocked_reason,
                    reviews=reviews,
                    pending_review_id=pending_review_id,
                )
            )

        _persist(blocked_reason="operator_review_required")

        if policy.reviewer is None:
            return "review_required"

        try:
            response = policy.reviewer(review_req)
        except Exception as exc:
            review_dict["status"] = "reviewer_failed"
            review_dict["error"] = f"{type(exc).__name__}: {exc}"
            _persist(blocked_reason="operator_review_failed")
            return "reviewer_failed"

        if response is None:
            return "review_required"

        if isinstance(response, HandoffReviewRecommendation):
            if (
                response.evidence_digest != review_req.evidence_digest
                or response.turn_key != review_req.turn_key
            ):
                review_dict["rejections"].append(
                    {
                        "rejected_at": datetime.now(UTC).isoformat(),
                        "actor": response.actor,
                        "action": response.recommended_action,
                        "reasons": ["stale_recommendation"],
                    }
                )
                review_dict["status"] = "reviewer_failed"
                _persist(blocked_reason="operator_review_failed")
                return "reviewer_failed"
            rec_dict = response.to_dict()
            rec_dict["review_id"] = review_req.review_id
            review_dict["recommendations"].append(rec_dict)
            review_dict["status"] = "recommended"
            _persist(blocked_reason="operator_review_recommended")
            return "review_required"

        if isinstance(response, HandoffReviewDecision):
            try:
                refuse_in_agent_session("handoff continuation decision")
            except AgentSessionRefused as exc:
                review_dict["rejections"].append(
                    {
                        "rejected_at": datetime.now(UTC).isoformat(),
                        "actor": response.actor,
                        "action": response.action,
                        "reasons": ["agent_session_refused"],
                        "error": str(exc),
                    }
                )
                review_dict["status"] = "rejected"
                _persist(blocked_reason="agent_session_refused")
                return "review_rejected"

            if response.action == "stop":
                if (
                    response.evidence_digest != review_req.evidence_digest
                    or response.turn_key != review_req.turn_key
                ):
                    review_dict["rejections"].append(
                        {
                            "rejected_at": datetime.now(UTC).isoformat(),
                            "actor": response.actor,
                            "action": response.action,
                            "reasons": ["stale_decision"],
                        }
                    )
                    review_dict["status"] = "rejected"
                    _persist(blocked_reason="stale_decision")
                    return "review_rejected"
                dec_dict = response.to_dict()
                dec_dict["review_id"] = review_req.review_id
                review_dict["decision"] = dec_dict
                review_dict["status"] = "decided_stop"
                _persist(blocked_reason="operator_stopped", pending_review_id=None)
                return "review_stopped"

            # Explicit human continue decision: live recheck before any dispatch.
            if not project_id:
                review_dict["status"] = "rejected"
                _persist(blocked_reason="missing_project_id")
                return "review_rejected"
            live_assessment, live_handoff, live_digest = self._recheck_live_state_for_review(
                dest=dest,
                session_id=session_id,
                project_id=project_id,
                policy=policy,
                dispatches=dispatches,
            )
            if live_handoff.outcome == "valid" and live_handoff.selected:
                review_dict["rejections"].append(
                    {
                        "rejected_at": datetime.now(UTC).isoformat(),
                        "actor": response.actor,
                        "action": response.action,
                        "reasons": ["handoff_already_valid"],
                    }
                )
                review_dict["status"] = "rejected"
                _persist(blocked_reason=None, pending_review_id=None)
                return "handoff_valid"

            reject_reasons = evaluate_review_decision_eligibility(
                review=review_dict,
                decision=response,
                policy=policy,
                dispatches=dispatches,
                live_assessment=live_assessment,
                live_handoff=live_handoff,
                live_evidence_digest=live_digest,
            )
            if reject_reasons:
                review_dict["rejections"].append(
                    {
                        "rejected_at": datetime.now(UTC).isoformat(),
                        "actor": response.actor,
                        "action": response.action,
                        "reasons": reject_reasons,
                    }
                )
                review_dict["status"] = "rejected"
                _persist(blocked_reason=reject_reasons[0])
                return "review_rejected"

            dec_dict = response.to_dict()
            dec_dict["review_id"] = review_req.review_id

            def _save_with_review(snapshot: dict[str, Any]) -> None:
                snap = dict(snapshot)
                revs = [dict(r) for r in (snap.get("reviews") or reviews) if isinstance(r, dict)]
                if review_idx < len(revs):
                    rev = dict(revs[review_idx])
                    rev["decision"] = dec_dict
                    disps = snap.get("dispatches") or []
                    matching = [
                        d
                        for d in disps
                        if isinstance(d, dict) and d.get("review_id") == review_req.review_id
                    ]
                    if matching:
                        outcome = matching[-1].get("outcome")
                        rev["dispatch_outcome"] = outcome
                        if outcome == "confirmed":
                            rev["status"] = "decided_continue"
                            snap["pending_review_id"] = None
                        elif outcome in {"unknown", "failed"}:
                            rev["status"] = "rejected"
                    revs[review_idx] = rev
                snap["reviews"] = revs
                self._save_watchdog_state(handoff_continuation=snap)

            return self._maybe_dispatch_handoff_nudge(
                state_path=state_path,
                policy=policy,
                assessment=live_assessment,
                handoff=live_handoff,
                message_override=response.message,
                audit_meta={
                    "review_id": review_req.review_id,
                    "decision_actor": response.actor,
                    "decision_rationale": response.rationale,
                    "evidence_digest": response.evidence_digest,
                },
                reviews=reviews,
                pending_review_id=review_req.review_id,
                save_override=_save_with_review,
            )

        review_dict["status"] = "reviewer_failed"
        review_dict["error"] = (
            f"Malformed reviewer response of type {type(response).__name__}; "
            "expected HandoffReviewRecommendation, HandoffReviewDecision, or None"
        )
        _persist(blocked_reason="operator_review_failed")
        return "reviewer_failed"

    def decide_handoff_review(
        self,
        state_path: str | Path,
        decision: HandoffReviewDecision,
        *,
        required_handoff: HandoffSpec | None = None,
    ) -> dict[str, Any]:
        """Apply an explicit human review decision against a persisted ``monitor.json``."""
        path = Path(state_path)
        prior = read_monitor_state(path)
        if decision.action == "stop":
            return apply_handoff_review_decision(path, decision)

        saved_deploy = prior.get("deployment_provenance")
        if saved_deploy is not None and saved_deploy != self.deployment_provenance():
            raise ValueError("Kosmos deployment provenance does not match monitor state")

        hc = prior.get("handoff_continuation")
        if not isinstance(hc, dict):
            raise ValueError(f"Monitor state {path} has no handoff_continuation block")
        reviews = hc.get("reviews") or []
        target_id = decision.review_id or hc.get("pending_review_id")
        target_review = next(
            (r for r in reviews if isinstance(r, dict) and r.get("review_id") == target_id),
            reviews[-1] if reviews and isinstance(reviews[-1], dict) else None,
        )
        if target_review is None:
            raise ValueError(f"Monitor state {path} has no handoff review record")

        spec = required_handoff or self.required_handoff
        if spec is None:
            hc_ev = (target_review.get("evidence") or {}).get("handoff_check") or {}
            src_name = hc_ev.get("source_name")
            req_files = hc_ev.get("required_files")
            stage_id = target_review.get("stage_id") or (
                (prior.get("stage_binding") or {}).get("stage_id")
            )
            if not src_name or not req_files:
                raise ValueError("Cannot determine required_handoff spec from review record")
            spec = HandoffSpec(
                source_name=str(src_name),
                names=tuple(str(n) for n in req_files),
                stage_id=str(stage_id) if stage_id else None,
            )

        dest = Path(prior["complete_log_dir"])
        session_id = str(prior["session_id"])
        project_id = str(prior["project_id"])
        default_msg = (
            hc.get("default_message")
            or ((target_review.get("evidence") or {}).get("authorization") or {}).get(
                "default_message"
            )
            or decision.message
        )
        if not isinstance(default_msg, str) or not default_msg.strip():
            raise ValueError("No continuation message available for review decision")
        policy = HandoffContinuationPolicy(
            message=default_msg,
            max_nudges=int(hc["max_nudges"]),
            settle_seconds=float(hc.get("settle_seconds", 60.0)),
            review_mode=hc.get("review_mode", "ambiguous"),
        )
        prev_spec = self.required_handoff
        self.required_handoff = spec
        try:
            def _recheck() -> tuple[TurnIdleAssessment, HandoffCheckResult, str]:
                latest = read_monitor_state(path)
                latest_hc = latest.get("handoff_continuation") or {}
                dispatches = [
                    dict(d)
                    for d in (latest_hc.get("dispatches") or [])
                    if isinstance(d, dict)
                ]
                return self._recheck_live_state_for_review(
                    dest=dest,
                    session_id=session_id,
                    project_id=project_id,
                    policy=policy,
                    dispatches=dispatches,
                )

            def _send(msg: str) -> tuple[NudgeSendOutcome, str | None, str | None]:
                return self._send_handoff_nudge_once(
                    session_id=session_id,
                    project_id=project_id,
                    message=msg,
                )

            refreshed_live: dict[str, Any] = {}

            def _capture_spend() -> dict[str, Any]:
                snap = self._capture_pre_nudge_spend_from_state(
                    path,
                    session_id=session_id,
                    project_id=project_id,
                )
                refreshed_live["snap"] = snap
                return snap

            result = apply_handoff_review_decision(
                path,
                decision,
                recheck=_recheck,
                send_nudge=_send,
                capture_pre_nudge_spend=_capture_spend,
            )
            if result.get("dispatched"):
                latest = read_monitor_state(path)
                latest_hc = latest.get("handoff_continuation")
                latest_disps = (
                    latest_hc.get("dispatches")
                    if isinstance(latest_hc, dict) and isinstance(latest_hc.get("dispatches"), list)
                    else None
                )
                final_spend = refreshed_live.get("snap") or latest.get("spend")
                final_tokens = (
                    (refreshed_live.get("snap") or {}).get("tokens") or latest.get("tokens")
                )
                latest["turn_spend"] = summarize_turn_spend(
                    latest_disps,
                    final_spend,
                    final_tokens=final_tokens,
                )
                write_monitor_state(path, latest)
            return result
        finally:
            self.required_handoff = prev_spec

    def _maybe_dispatch_handoff_nudge(
        self,
        *,
        state_path: Path,
        policy: HandoffContinuationPolicy,
        assessment: TurnIdleAssessment,
        handoff: HandoffCheckResult,
        message_override: str | None = None,
        audit_meta: dict[str, Any] | None = None,
        reviews: list[dict[str, Any]] | None = None,
        pending_review_id: str | None = None,
        save_override: Callable[[dict[str, Any]], None] | None = None,
    ) -> str:
        """Delegate locked intent persistence and bounded dispatch to the generic controller."""
        if not self.last_session_id or not self.project_id:
            return "unknown_outcome"
        send = getattr(self.client, "send_chat_message", None)
        if not callable(send):
            return "unknown_outcome"

        def _load() -> list[dict[str, Any]]:
            dispatches, _ = self._load_handoff_continuation_parts(state_path)
            return dispatches

        def _save(snapshot: dict[str, Any]) -> None:
            if save_override is not None:
                save_override(snapshot)
            else:
                self._save_watchdog_state(handoff_continuation=snapshot)

        def _send(message: str) -> tuple[NudgeSendOutcome, str | None, str | None]:
            return self._send_handoff_nudge_once(
                session_id=self.last_session_id or "",
                project_id=self.project_id or "",
                message=message,
            )

        action = dispatch_handoff_nudge(
            lock_path=state_path.with_name(".nudge-dispatch"),
            policy=policy,
            assessment=assessment,
            handoff=handoff,
            load_dispatches=_load,
            save_snapshot=_save,
            send_nudge=_send,
            message_override=message_override,
            audit_meta=audit_meta,
            reviews=reviews,
            pending_review_id=pending_review_id,
            capture_pre_nudge_spend=self._capture_pre_nudge_spend,
        )
        if action == "dispatched":
            self._n_user_sends += 1
            self._send_meta["n_user_sends"] = self._n_user_sends
        return action

    def _dispatch_continuation(
        self, state_path: Path, prior: dict[str, Any], message: str | None,
    ) -> Any:
        # The marker serializes resume submitters. A durable pending state forbids replay
        # even if the provider accepted the turn but its response was lost.
        lock = state_path.with_name(".resume-dispatch")
        try:
            lock.touch(exist_ok=False)
        except FileExistsError as exc:
            raise ValueError("A continuation dispatch already owns this receipt") from exc
        try:
            if read_monitor_state(state_path) != prior:
                raise ValueError("Kosmos resume receipt changed before dispatch")
            prior_n = prior.get("n_messages")
            pending_updates: dict[str, Any] = {
                "continuation_dispatch": "pending",
                "monitor_status": "dispatching",
            }
            if isinstance(prior_n, int) and not isinstance(prior_n, bool):
                pending_updates["continuation_dispatch_prior_n_messages"] = prior_n
            self._save_watchdog_state(**pending_updates)
            try:
                sent = self.client.send_chat_message(
                    session_id=uuid_or_str(prior["session_id"]),
                    project_id=uuid_or_str(prior["project_id"]),
                    message=message,
                    job_name=self.job_name,
                    **self._sandbox_options(),
                )
            except Exception as exc:
                if _is_confirmed_pre_dispatch_error(exc):
                    self._watchdog_state = dict(prior)
                    write_monitor_state(state_path, prior)
                    raise RuntimeError(
                        f"Continuation dispatch failed before send ({type(exc).__name__}: {exc}); "
                        "monitor state restored"
                    ) from None
                raise RuntimeError(
                    f"Continuation dispatch outcome unknown ({type(exc).__name__}); "
                    "reattach the monitor without resending"
                ) from None
            if self._sent_session_id(sent) != prior["session_id"]:
                raise RuntimeError("Continuation returned a different or missing session ID")
            self._watchdog_state.pop("continuation_dispatch_prior_n_messages", None)
            self._save_watchdog_state(continuation_dispatch="returned", monitor_status="launched")
            return sent
        finally:
            lock.unlink()

    def _finish_harvest(self) -> None:
        self._discover_project_child_sessions()
        self._refresh_usage(force_child_usage=True)
        if self.complete_log_dir is not None:
            self.complete_log(self.complete_log_dir)
            if self.last_session_id is not None:
                self._final_harvest = (self.last_session_id, self.complete_log_dir.resolve())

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


KOSMOS_PROBE_ATTACHMENT_NAME = "kestrel_probe.json"

_PRE_DISPATCH_ERROR_NAMES = frozenset({
    "ConnectError",
    "ConnectTimeout",
    "ProxyError",
    "UnsupportedProtocol",
    "AuthenticationError",
    "EdisonAuthenticationError",
})


def _is_confirmed_pre_dispatch_error(exc: BaseException) -> bool:
    """Return True only when *exc* proves the request failed before Edison chat dispatch."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    for _ in range(8):
        if cur is None or id(cur) in seen:
            break
        seen.add(id(cur))
        if isinstance(cur, (socket.gaierror, ConnectionRefusedError)):
            return True
        if type(cur).__name__ in _PRE_DISPATCH_ERROR_NAMES:
            return True
        if http_status(cur) in {401, 403}:
            return True
        if "failed to authenticate" in str(cur).lower():
            return True
        cur = cur.__cause__ if cur.__cause__ is not None else cur.__context__
    return False
KOSMOS_CONTINUE_ADDENDUM = (
    "Proceed. Do not wait for a human reply. Continue the assigned work until the "
    "required output files are written and uploaded."
)
KOSMOS_SPAN_LEDGER_ADDENDUM = (
    "If a helper child already started, write a sandbox file named kestrel_spans.jsonl "
    "with one JSON object per child: schema_version kestrel.child_span/v1, execution_id, "
    "role (extract|verify|deep_dive|paperqa|unknown), optional unit_id. No claim or query text."
)


def kosmos_probe_dir() -> Path:
    return Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "kosmos_probe"


def kosmos_probe_attachment_path() -> Path:
    return kosmos_probe_dir() / "probe.json"


def kosmos_probe_artifact_path() -> Path:
    return kosmos_probe_dir() / "artifact.json"


def kosmos_test_prompt() -> str:
    """Short public toy ask: tools likely; a child trajectory if Aries spawns one."""
    return (
        "Use analysis tools only. In a notebook cell (or equivalent), evaluate 17 * 19 "
        "and print the integer. You must send_message a helper agent a one-line confirm "
        "of that product so a child trajectory exists. Every send_message display_text MUST "
        "begin with this first line, then a newline, then the confirm: "
        "kestrel.child_span role=verify "
        "Do not omit that header. Do not search papers, do not read genomes, and do not "
        "write a report. Final assistant reply: the integer only. Optional second channel: "
        "if you spawn a helper, you may write a sandbox file named kestrel_spans.jsonl "
        "with one JSON object per child (schema_version kestrel.child_span/v1, execution_id, "
        "role extract|verify|deep_dive|paperqa|unknown, optional unit_id). No claim or query text."
    )


def kosmos_test_artifact(*, with_attachment: bool = False):
    from kestrel.models import EvalTask, EvaluationArtifact, GenerationRecord, GraderSpec

    ctx: dict[str, Any] = {}
    if with_attachment:
        path = kosmos_probe_attachment_path()
        ctx["attachments"] = [{"path": str(path), "name": KOSMOS_PROBE_ATTACHMENT_NAME}]
    return EvaluationArtifact(
        case_id="kosmos-watchdog-live",
        title="Kosmos watchdog live ping",
        tasks=[
            EvalTask(
                prompt=kosmos_test_prompt(),
                context=ctx,
                grader=GraderSpec(kind="keyword_rubric", params={"groups": [["323"]]}),
            )
        ],
        generation=GenerationRecord(designer="manual", designer_version="kosmos-watchdog"),
        known_gaps=["Live collection probe, not a scientific evaluation."],
        review=None,
    )


def kosmos_cli_probe_artifact():
    """Committed CLI fixture: relative ``probe.json`` next to ``artifact.json``, ``review=None``."""
    art = kosmos_test_artifact(with_attachment=True)
    task = art.tasks[0]
    ctx = dict(task.context)
    ctx["attachments"] = [{"path": "probe.json", "name": KOSMOS_PROBE_ATTACHMENT_NAME}]
    return art.model_copy(update={"tasks": [task.model_copy(update={"context": ctx})]})


def _materialize_harvested_span_ledger(dest: Path) -> Path | None:
    """Copy a harvested ``kestrel_spans.jsonl`` body into ``dest`` if present.

    Matches the ledger filename only. Does not parse Heron query or claim text.
    """
    dest = Path(dest)
    named = dest / "kestrel_spans.jsonl"
    if named.is_file():
        return named
    entries = dest / "files" / "project_entries"
    if not entries.is_dir():
        return None
    for path in sorted(entries.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        name = _entry_name(payload)
        if name != "kestrel_spans.jsonl":
            continue
        body = _entry_text(payload)
        if not body:
            sidecar = path.with_suffix(".content")
            if sidecar.is_file():
                try:
                    body = sidecar.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    body = ""
        if not body:
            continue
        named.write_text(body if body.endswith("\n") else body + "\n", encoding="utf-8")
        return named
    return None


def _entry_name(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    ds = payload.get("data_storage") if isinstance(payload.get("data_storage"), dict) else payload
    raw = ds.get("name") if isinstance(ds, dict) else None
    return str(raw or "")


def _entry_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in ("content", "entry_data"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val
    ds = payload.get("data_storage")
    if isinstance(ds, dict):
        val = ds.get("content")
        if isinstance(val, str) and val.strip():
            return val
    return ""
