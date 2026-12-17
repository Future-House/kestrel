"""Raw complete-log sink for a Kosmos/Aries chat session.

Writes whatever the Edison GET-family returns as JSON. Does not invent pipeline stages,
DTO pass labels, child-span roles, or traces. Child ``kestrel.child_span/v1`` records are
emitted by the AUT (``spans.jsonl``), then counted on the manifest after harvest. A
403/404 is recorded in ``manifest.json``; nothing is synthesized from artifacts. Unit
tests pass a fake client (no ``edison-client`` import).
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from kestrel import __version__
from kestrel.integrations.edison_usage import execution_type_arg
from kestrel.usage.spans import unique_executions, unique_known_usd

_STATUS_RE = re.compile(r"\b([45]\d\d)\b")
_UUID_PATTERN = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_UUID_EXACT_RE = re.compile(rf"^{_UUID_PATTERN}$", re.IGNORECASE)
_CHAT_HANDLE_RE = re.compile(rf"\bchat:({_UUID_PATTERN})\b", re.IGNORECASE)
_SUBAGENT_PATH_RE = re.compile(rf"/subagents/({_UUID_PATTERN})\b", re.IGNORECASE)
_PROJECT_SUBAGENT_PATH_RE = re.compile(
    rf"(?:/projects/({_UUID_PATTERN}))?/subagents/({_UUID_PATTERN})\b",
    re.IGNORECASE,
)
_EXPLICIT_CHILD_SESSION_KEYS = frozenset(
    {
        "child_session_id",
        "worker_session_id",
        "subagent_session_id",
        "linked_session_id",
    }
)
_GENERIC_SESSION_KEYS = frozenset({"session_id"})
_CHILD_SESSION_KEYS = _EXPLICIT_CHILD_SESSION_KEYS | _GENERIC_SESSION_KEYS
_EXPLICIT_CHILD_SESSION_KEY_TEXT_RE = re.compile(
    rf"""["'](?:child_session_id|worker_session_id|subagent_session_id|linked_session_id)["']\s*[:=]\s*["']({_UUID_PATTERN})["']""",
    re.IGNORECASE,
)
_GENERIC_SESSION_KEY_TEXT_RE = re.compile(
    rf"""["']session_id["']\s*[:=]\s*["']({_UUID_PATTERN})["']""",
    re.IGNORECASE,
)
_CHILD_SESSION_TOOL_NAME_RE = re.compile(
    r"(?:^|[_.:/-])(?:subagent|delegate|spawn|worker|child_session|chat_session|send_chat|create_chat|start_chat|invoke_agent|run_agent|launch_agent)(?:$|[_.:/-])",
    re.IGNORECASE,
)
_CHILD_SESSION_CLOCK_SKEW = timedelta(seconds=5)

DEFAULT_KOSMOS_LOG_ROOT = Path("data/kosmos_logs")
SESSION_USAGE_TYPE = "session"
GET_TASKS_PAGE = 200
SEARCH_PAGE = 100
MAX_PAGES = 50
DEFAULT_MAX_SIGNED_URL_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_TOTAL_SIGNED_URL_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_SIGNED_URL_TIMEOUT_S = 120.0
_SIGNED_URL_CHUNK_BYTES = 64 * 1024

_PROVENANCE_PATH = "/v0.1/data-storage/provenance/data-entries"
_BODY_KEYS = frozenset({"content", "entry_data", "file_bytes", "bytes"})


def dump_jsonable(obj: Any) -> Any:
    """Serialize a GET payload. Prefer pydantic ``model_dump``; do not reshape fields."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if hasattr(obj, "model_dump"):
        return dump_jsonable(obj.model_dump(mode="json"))
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): dump_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [dump_jsonable(v) for v in obj]
    if hasattr(obj, "value") and not isinstance(obj, type):
        return dump_jsonable(obj.value)
    return str(obj)


def write_json(path: Path, obj: Any) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(dump_jsonable(obj), indent=2, default=str)
    # Keep the last complete file if a monitor deadline interrupts the write.
    # Replacing the inode also preserves existing history readers' mappings.
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(text)
            temp.close()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)
    return path.stat().st_size


def as_id(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "value"):
        value = value.value
    text = str(value).strip()
    return text or None


def uuid_or_str(value: str) -> Any:
    try:
        return UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return value


def http_status(exc: BaseException) -> int | None:
    resp = getattr(exc, "response", None)
    code = getattr(resp, "status_code", None) if resp is not None else None
    if isinstance(code, int):
        return code
    code = getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    match = _STATUS_RE.search(str(exc))
    return int(match.group(1)) if match else None


DEFAULT_HARVEST_MAX_WORKERS = 8
HARVEST_MODES = frozenset({"full", "slim"})
_RETRYABLE_HTTP_STATUSES = frozenset({429, 503})
DEFAULT_HARVEST_RETRY_ATTEMPTS = 3
DEFAULT_HARVEST_RETRY_BACKOFF_S = 0.5


def validate_harvest_mode(mode: str | None) -> str:
    """Validate Kosmos harvest mode ('full' or 'slim')."""
    if mode is None:
        return "full"
    normalized = str(mode).strip().lower()
    if normalized not in HARVEST_MODES:
        raise ValueError(
            f"Unsupported harvest_mode {mode!r}; expected one of {sorted(HARVEST_MODES)}"
        )
    return normalized


def _call_with_retry(
    op: str,
    fn: Any,
    *args: Any,
    max_retries: int = DEFAULT_HARVEST_RETRY_ATTEMPTS,
    backoff_s: float = DEFAULT_HARVEST_RETRY_BACKOFF_S,
    **kwargs: Any,
) -> tuple[int, Any, str | None]:
    attempt = 0
    while True:
        code, result, err = _call(op, fn, *args, **kwargs)
        if not err or code not in _RETRYABLE_HTTP_STATUSES or attempt >= max_retries:
            return code, result, err
        if backoff_s > 0:
            time.sleep(backoff_s * (2**attempt))
        attempt += 1


def _call(op: str, fn: Any, *args: Any, **kwargs: Any) -> tuple[int, Any, str | None]:
    if fn is None:
        return 0, None, f"{op} not implemented on client"
    try:
        return 200, fn(*args, **kwargs), None
    except Exception as exc:
        return http_status(exc) or 0, None, f"{type(exc).__name__}: {exc}"


def _field(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _execution_by_model(ex: Any) -> list[dict[str, Any]]:
    raw = ex.get("by_model") if isinstance(ex, dict) else getattr(ex, "by_model", None)
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[dict[str, Any]] = []
    for mu in raw:
        if isinstance(mu, dict):
            model = str(mu.get("model") or "").strip()
            if not model:
                continue
            out.append(
                {
                    "model": model,
                    "input_token_count": _int_or_none(mu.get("input_token_count")),
                    "completion_token_count": _int_or_none(mu.get("completion_token_count")),
                    "cost_usd": _finite_float(mu.get("cost_usd")),
                }
            )
        else:
            model = str(getattr(mu, "model", "") or "").strip()
            if not model:
                continue
            out.append(
                {
                    "model": model,
                    "input_token_count": _int_or_none(getattr(mu, "input_token_count", None)),
                    "completion_token_count": _int_or_none(
                        getattr(mu, "completion_token_count", None)
                    ),
                    "cost_usd": _finite_float(getattr(mu, "cost_usd", None)),
                }
            )
    return out


def _executions(usage: Any) -> list[dict[str, Any]]:
    rows = []
    for ex in _field(usage, "executions") or []:
        if isinstance(ex, dict):
            eid = as_id(ex.get("execution_id"))
            rows.append(
                {
                    "execution_id": eid,
                    "execution_type": as_id(ex.get("execution_type")),
                    "agent": ex.get("agent"),
                    "cost_usd": ex.get("cost_usd"),
                    "input_token_count": ex.get("input_token_count"),
                    "completion_token_count": ex.get("completion_token_count"),
                    "by_model": _execution_by_model(ex),
                }
            )
            continue
        rows.append(
            {
                "execution_id": as_id(getattr(ex, "execution_id", None)),
                "execution_type": as_id(getattr(ex, "execution_type", None)),
                "agent": getattr(ex, "agent", None),
                "cost_usd": getattr(ex, "cost_usd", None),
                "input_token_count": getattr(ex, "input_token_count", None),
                "completion_token_count": getattr(ex, "completion_token_count", None),
                "by_model": _execution_by_model(ex),
            }
        )
    return rows


def usage_has_posted(usage: Any) -> bool:
    """True when SESSION usage is past mid-run zeros (not an invoice)."""
    if usage is None:
        return False
    def field(name: str) -> Any:
        return usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)

    parent = field("cost_usd")
    child = field("subagent_cost_usd")
    if isinstance(parent, (int, float)) and parent != 0:
        return True
    if isinstance(child, (int, float)) and child != 0:
        return True
    raw_rows = field("executions")
    rows = raw_rows if isinstance(raw_rows, (list, tuple)) else []
    if len(rows) > 1:
        return True
    for ex in rows:
        usd = ex.get("cost_usd") if isinstance(ex, dict) else getattr(ex, "cost_usd", None)
        if isinstance(usd, (int, float)) and usd != 0:
            return True
    return False


def _own_session_usage(
    usage: Any, session_id: str, fallback_row: Mapping[str, Any] | None = None
) -> tuple[float | None, bool]:
    """Return ``(cost_usd, posted)`` for ``session_id`` alone, ignoring sibling tree rows."""
    rows = unique_executions(usage)
    requested = as_id(_field(usage, "execution_id"))
    raw_cost = _field(usage, "cost_usd") if requested in (None, session_id) else None
    if raw_cost is None:
        raw_cost = rows.get(session_id, {}).get("cost_usd")
    if raw_cost is None and fallback_row is not None:
        raw_cost = fallback_row.get("cost_usd")
    cost = float(raw_cost) if raw_cost is not None else None
    has_tokens = False
    if requested in (None, session_id) and usage is not None:
        has_tokens = any(
            _field(usage, f) for f in ("input_token_count", "completion_token_count")
        )
    if not has_tokens:
        for row in _executions(usage):
            if row.get("execution_id") == session_id and (
                row.get("input_token_count") or row.get("completion_token_count")
            ):
                has_tokens = True
                break
    posted = bool((cost is not None and cost > 0) or has_tokens)
    return cost, posted


UNRESOLVED_CHILD_SCOPE_REASONS = frozenset({
    "get_session_error", "get_session_unavailable", "missing_project_id",
})


def posted_session_and_project_usd(
    usage: Any,
    *,
    session_id: str,
    project_child_ids: list[str] | set[str],
    sub_project_child_ids: Iterable[str] = (),
    child_session_ids: Iterable[str] | None = None,
    child_usages: Iterable[Any] = (),
    child_session_usages: Mapping[str, Any] | None = None,
    child_session_errors: Mapping[str, str] | None = None,
    child_session_scope_rejections: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Count only the requested session, unique project/sub-project trajectories, and children.

    Deduplicates strictly by ``execution_id`` across parent usage, project and sub-project
    trajectories, and linked child chat sessions. Missing or unposted child usage is tracked
    explicitly rather than assumed to be zero.
    """
    rows = dict(unique_executions(usage))
    rejected = set(child_session_scope_rejections or ())
    rejected.add(session_id)
    # A project task or a usage-tree row cannot establish a rejected chat handle's scope.
    direct_kids = {eid for eid in project_child_ids if eid and eid not in rejected}
    sub_proj_kids = {eid for eid in sub_project_child_ids if eid and eid not in rejected}

    ordered_child_sessions: list[str] = []
    seen_child_sess = rejected.copy()
    for raw_cid in child_session_ids or ():
        cid = as_id(raw_cid)
        if not cid or cid in seen_child_sess or cid in direct_kids or cid in sub_proj_kids:
            continue
        seen_child_sess.add(cid)
        ordered_child_sessions.append(cid)
    child_sess_kids = set(ordered_child_sessions)

    traj_kids = direct_kids | sub_proj_kids
    all_kids = traj_kids | child_sess_kids

    tokens_by_id: dict[str, tuple[int | None, int | None]] = {}
    by_model_by_id: dict[str, list[dict[str, Any]]] = {}
    for raw_row in _executions(usage):
        eid = raw_row.get("execution_id")
        if not eid:
            continue
        if eid not in tokens_by_id:
            tokens_by_id[eid] = (
                _int_or_none(raw_row.get("input_token_count")),
                _int_or_none(raw_row.get("completion_token_count")),
            )
        if raw_row.get("by_model") and eid not in by_model_by_id:
            by_model_by_id[eid] = list(raw_row["by_model"])

    usages_by_id: dict[str, Any] = dict(child_session_usages or {})
    all_child_usage_payloads: list[Any] = list(child_usages or ())
    for _cid, payload in usages_by_id.items():
        if payload is not None:
            all_child_usage_payloads.append(payload)

    for c_usage in all_child_usage_payloads:
        if c_usage is None:
            continue
        for raw_row in _executions(c_usage):
            eid = raw_row.get("execution_id")
            if eid and eid in all_kids:
                if eid not in tokens_by_id or tokens_by_id[eid] == (None, None):
                    tokens_by_id[eid] = (
                        _int_or_none(raw_row.get("input_token_count")),
                        _int_or_none(raw_row.get("completion_token_count")),
                    )
                if raw_row.get("by_model") and eid not in by_model_by_id:
                    by_model_by_id[eid] = list(raw_row["by_model"])
        for eid, row in unique_executions(c_usage).items():
            if eid not in all_kids:
                continue
            if eid not in rows or (
                rows[eid].get("cost_usd") is None and row.get("cost_usd") is not None
            ):
                rows[eid] = row
        c_req = as_id(_field(c_usage, "execution_id"))
        if c_req and c_req in child_sess_kids:
            usages_by_id.setdefault(c_req, c_usage)
            c_cost = _field(c_usage, "cost_usd")
            c_in = _int_or_none(_field(c_usage, "input_token_count"))
            c_out = _int_or_none(_field(c_usage, "completion_token_count"))
            if c_req not in tokens_by_id or tokens_by_id[c_req] in ((None, None), (0, 0)):
                tokens_by_id[c_req] = (c_in, c_out)
            if c_req not in rows and (c_cost is not None or c_in or c_out):
                rows[c_req] = {
                    "execution_id": c_req,
                    "execution_type": as_id(_field(c_usage, "execution_type"))
                    or SESSION_USAGE_TYPE,
                    "cost_usd": c_cost,
                    "agent": _field(c_usage, "agent"),
                }
            elif c_req in rows and rows[c_req].get("cost_usd") is None and c_cost is not None:
                rows[c_req] = {**rows[c_req], "cost_usd": c_cost}

    scoped_by_id: dict[str, dict[str, Any]] = {}
    for eid, row in rows.items():
        if eid in child_sess_kids or (
            eid in traj_kids and (row.get("execution_type") or "").lower() != SESSION_USAGE_TYPE
        ):
            scoped_by_id[eid] = row

    session_usd, parent_posted = _own_session_usage(usage, session_id)
    direct_traj_rows = [
        r for eid, r in scoped_by_id.items() if eid in direct_kids
    ]
    traj_usd = unique_known_usd(direct_traj_rows)
    sub_proj_only = sub_proj_kids - direct_kids - child_sess_kids
    sub_proj_usd = unique_known_usd(
        [r for eid, r in scoped_by_id.items() if eid in sub_proj_only]
    )

    errors_out = {
        cid: str(err)
        for cid, err in (child_session_errors or {}).items()
        if cid in child_sess_kids and err
    }
    unresolved = {
        cid: reason for cid, reason in (child_session_scope_rejections or {}).items()
        if reason in UNRESOLVED_CHILD_SCOPE_REASONS
    }
    unresolved.update({cid: "get_job_event_usage_error" for cid in errors_out})
    child_sessions_usd = 0.0
    posted_child_session_ids: list[str] = []
    unposted_child_session_ids: list[str] = []
    for cid in ordered_child_sessions:
        cid_cost, cid_posted = _own_session_usage(
            usages_by_id.get(cid), cid, fallback_row=rows.get(cid)
        )
        if cid_posted:
            child_sessions_usd += cid_cost or 0.0
            posted_child_session_ids.append(cid)
        elif cid not in unresolved:
            unposted_child_session_ids.append(cid)

    unposted_child_ids: list[str] = []
    for eid in sorted(all_kids - unresolved.keys()):
        if eid in child_sess_kids:
            if eid in unposted_child_session_ids:
                unposted_child_ids.append(eid)
            continue
        row = scoped_by_id.get(eid)
        if row is None or row.get("cost_usd") is None:
            unposted_child_ids.append(eid)

    child_usd = unique_known_usd(list(scoped_by_id.values()))
    # Persona-tree activity alone does not show that scoped spend has posted.
    posted = bool(parent_posted or child_usd > 0 or posted_child_session_ids)
    if not ordered_child_sessions:
        posted_child_sessions_usd: float | None = 0.0 if posted else None
    elif posted_child_session_ids:
        posted_child_sessions_usd = child_sessions_usd
    else:
        posted_child_sessions_usd = None

    if not posted:
        posted_children_usd: float | None = None
    elif not ordered_child_sessions:
        posted_children_usd = child_usd
    elif posted_child_session_ids or traj_usd > 0 or sub_proj_usd > 0:
        posted_children_usd = traj_usd + sub_proj_usd + child_sessions_usd
    else:
        posted_children_usd = None

    total = (session_usd or 0.0) + traj_usd + sub_proj_usd + child_sessions_usd if posted else None
    child_usage_status = "unknown" if (not posted or unposted_child_ids or unresolved) else "known"

    requested = as_id(_field(usage, "execution_id"))
    own_in = (
        _int_or_none(_field(usage, "input_token_count"))
        if usage is not None and requested in (None, session_id)
        else None
    )
    own_out = (
        _int_or_none(_field(usage, "completion_token_count"))
        if usage is not None and requested in (None, session_id)
        else None
    )
    if session_id and session_id in tokens_by_id:
        if own_in is None:
            own_in = tokens_by_id[session_id][0]
        if own_out is None:
            own_out = tokens_by_id[session_id][1]

    if not posted:
        scoped_child_in: int | None = None
        scoped_child_out: int | None = None
    elif not scoped_by_id:
        scoped_child_in = 0
        scoped_child_out = 0
    else:
        sum_in = 0
        sum_out = 0
        saw_in = False
        saw_out = False
        for eid in scoped_by_id:
            tok_pair = tokens_by_id.get(eid)
            if tok_pair is None:
                continue
            if tok_pair[0] is not None:
                sum_in += tok_pair[0]
                saw_in = True
            if tok_pair[1] is not None:
                sum_out += tok_pair[1]
                saw_out = True
        scoped_child_in = sum_in if saw_in else None
        scoped_child_out = sum_out if saw_out else None

    scoped_tokens: dict[str, int | None] = {
        "input_token_count": own_in,
        "completion_token_count": own_out,
        "subagent_input_token_count": scoped_child_in,
        "subagent_completion_token_count": scoped_child_out,
    }

    model_agg: dict[str, dict[str, Any]] = {}
    attributed_exec_ids: list[str] = []
    if session_id:
        attributed_exec_ids.append(session_id)
    attributed_exec_ids.extend(sorted(scoped_by_id))
    for eid in attributed_exec_ids:
        for mu in by_model_by_id.get(eid) or ():
            model = mu["model"]
            bucket = model_agg.setdefault(
                model,
                {
                    "model": model,
                    "input_token_count": None,
                    "completion_token_count": None,
                    "cost_usd": None,
                },
            )
            if mu["input_token_count"] is not None:
                bucket["input_token_count"] = (
                    (bucket["input_token_count"] or 0) + mu["input_token_count"]
                )
            if mu["completion_token_count"] is not None:
                bucket["completion_token_count"] = (
                    (bucket["completion_token_count"] or 0) + mu["completion_token_count"]
                )
            if mu["cost_usd"] is not None:
                bucket["cost_usd"] = (bucket["cost_usd"] or 0.0) + mu["cost_usd"]
    scoped_by_model = [model_agg[m] for m in sorted(model_agg)]

    return {
        "usage_posted": posted,
        "posted_session_usd": session_usd if posted else None,
        "posted_project_trajectories_usd": traj_usd if posted else None,
        "posted_sub_project_children_usd": sub_proj_usd if posted else None,
        "posted_child_sessions_usd": posted_child_sessions_usd,
        "posted_project_children_usd": posted_children_usd,
        "posted_total_usd": total,
        "posted_usd_is_lower_bound": True,
        "current_spend": total,
        "tokens": scoped_tokens,
        "by_model": scoped_by_model,
        "attributed_child_ids": sorted(scoped_by_id),
        "unposted_child_ids": unposted_child_ids,
        "unposted_child_session_ids": unposted_child_session_ids,
        "unresolved_child_session_lookups": dict(sorted(unresolved.items())),
        "child_sessions_usage_complete": not unposted_child_session_ids and not unresolved,
        "child_session_usage_errors": errors_out,
        "child_usage_status": child_usage_status,
        "note": (
            "Posted USD is a lower bound on provider-observed cost. "
            "subagent_* is excluded; trajectories and linked child sessions are deduplicated "
            "by execution_id."
        ),
    }


_SPEND_USD_FIELDS: tuple[str, ...] = (
    "posted_session_usd",
    "posted_project_trajectories_usd",
    "posted_sub_project_children_usd",
    "posted_child_sessions_usd",
    "posted_project_children_usd",
    "posted_total_usd",
)
_TOKEN_FIELDS: tuple[str, ...] = (
    "input_token_count",
    "completion_token_count",
    "subagent_input_token_count",
    "subagent_completion_token_count",
)
TURN_SPEND_EVENTUAL_CONSISTENCY_NOTE = (
    "Edison get_job_event_usage is eventually consistent: late-posting Turn-k events "
    "can land after Turn k+1 starts, so per-turn deltas are approximate posted-spend "
    "snapshots (lower bounds), not provider-invoiced turn ledgers."
)


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if isfinite(f) else None


def _session_tokens_from_usage(usage: Any) -> dict[str, Any]:
    return {name: _field(usage, name) for name in _TOKEN_FIELDS}


def build_spend_snapshot(
    spend: Mapping[str, Any] | None,
    *,
    tokens: Mapping[str, Any] | None = None,
    captured_at: str | None = None,
) -> dict[str, Any]:
    """Build a canonical scoped posted-spend snapshot at a turn boundary or exit."""
    posted = bool(spend.get("usage_posted")) if isinstance(spend, Mapping) else False
    snap: dict[str, Any] = {
        "captured_at": captured_at or datetime.now(UTC).isoformat(),
        "usage_posted": posted,
    }
    for field in _SPEND_USD_FIELDS:
        snap[field] = (
            _finite_float(spend.get(field)) if (posted and isinstance(spend, Mapping)) else None
        )
    snap["tokens"] = (
        {name: tokens.get(name) for name in _TOKEN_FIELDS}
        if isinstance(tokens, Mapping)
        else {name: None for name in _TOKEN_FIELDS}
    )
    snap["child_usage_status"] = (
        str(spend.get("child_usage_status"))
        if (isinstance(spend, Mapping) and spend.get("child_usage_status"))
        else "unknown"
    )
    snap["unposted_child_ids"] = (
        [str(x) for x in (spend.get("unposted_child_ids") or [])]
        if isinstance(spend, Mapping)
        else []
    )
    snap["posted_usd_is_lower_bound"] = True
    return snap


def _normalize_boundary_snapshot(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    tokens = raw.get("tokens")
    captured_at = raw.get("captured_at")
    return build_spend_snapshot(
        raw,
        tokens=tokens if isinstance(tokens, Mapping) else None,
        captured_at=str(captured_at) if captured_at else None,
    )


def summarize_turn_spend(
    dispatches: Sequence[Mapping[str, Any]] | None,
    final_spend: Mapping[str, Any] | None,
    *,
    final_tokens: Mapping[str, Any] | None = None,
    final_captured_at: str | None = None,
) -> dict[str, Any]:
    """Derive per-turn posted-spend snapshots and deltas from pre-nudge and final spend.

    Only confirmed dispatches (``outcome == "confirmed"``) partition turns:
    - 0 nudges: Turn 1 covers ``session_start`` -> ``final``.
    - M nudges: Turn 1 covers ``session_start`` -> ``pre_nudge_1``, Turn k covers
      ``pre_nudge_{k-1}`` -> ``pre_nudge_k``, and Turn M+1 covers ``pre_nudge_M`` -> ``final``.
    Missing, unposted, or non-monotonic endpoints are marked null/unknown rather than
    coerced or clamped to 0.0.
    """
    confirmed = [
        d for d in (dispatches or ()) if isinstance(d, Mapping) and d.get("outcome") == "confirmed"
    ]
    snapshots: list[dict[str, Any]] = []
    for idx, dispatch in enumerate(confirmed, start=1):
        raw_ordinal = dispatch.get("ordinal")
        ordinal = (
            raw_ordinal
            if isinstance(raw_ordinal, int) and not isinstance(raw_ordinal, bool)
            else idx
        )
        snapshots.append(
            {
                "boundary": f"pre_nudge_{ordinal}",
                "turn": idx,
                "nudge_ordinal": ordinal,
                "trigger_turn_key": dispatch.get("trigger_turn_key"),
                "spend": _normalize_boundary_snapshot(dispatch.get("pre_nudge_spend")),
            }
        )
    final_snap = build_spend_snapshot(
        final_spend,
        tokens=final_tokens,
        captured_at=final_captured_at,
    )
    snapshots.append(
        {
            "boundary": "final",
            "turn": len(confirmed) + 1,
            "nudge_ordinal": None,
            "trigger_turn_key": None,
            "spend": final_snap,
        }
    )

    deltas: list[dict[str, Any]] = []
    for i, end_entry in enumerate(snapshots):
        turn_num = i + 1
        end_boundary = end_entry["boundary"]
        end_snap = end_entry["spend"]
        nudge_ordinal = end_entry["nudge_ordinal"]
        usd_deltas: dict[str, float | None] = {field: None for field in _SPEND_USD_FIELDS}
        non_monotonic: list[str] = []
        child_status = "unknown"

        if i == 0:
            start_boundary = "session_start"
            if end_snap is None:
                delta_status, delta_reason = "unknown", "missing_end_snapshot"
            elif not end_snap.get("usage_posted"):
                delta_status, delta_reason = "unknown", "unposted_end_spend"
            else:
                for field in _SPEND_USD_FIELDS:
                    ev = _finite_float(end_snap.get(field))
                    if ev is None:
                        usd_deltas[field] = None
                    elif ev < 0.0:
                        usd_deltas[field] = None
                        non_monotonic.append(field)
                    else:
                        usd_deltas[field] = round(ev, 10)
                child_status = (
                    "known" if end_snap.get("child_usage_status") == "known" else "unknown"
                )
                if non_monotonic:
                    delta_status, delta_reason = "unknown", "non_monotonic_spend"
                elif usd_deltas["posted_total_usd"] is None:
                    delta_status, delta_reason = "unknown", "missing_total_spend"
                else:
                    delta_status, delta_reason = "known", None
        else:
            start_entry = snapshots[i - 1]
            start_boundary = start_entry["boundary"]
            start_snap = start_entry["spend"]
            if start_snap is None:
                delta_status, delta_reason = "unknown", "missing_start_snapshot"
            elif end_snap is None:
                delta_status, delta_reason = "unknown", "missing_end_snapshot"
            elif not start_snap.get("usage_posted"):
                delta_status, delta_reason = "unknown", "unposted_start_spend"
            elif not end_snap.get("usage_posted"):
                delta_status, delta_reason = "unknown", "unposted_end_spend"
            else:
                for field in _SPEND_USD_FIELDS:
                    sv = _finite_float(start_snap.get(field))
                    ev = _finite_float(end_snap.get(field))
                    if sv is None or ev is None:
                        usd_deltas[field] = None
                    elif ev < sv:
                        usd_deltas[field] = None
                        non_monotonic.append(field)
                    else:
                        usd_deltas[field] = round(ev - sv, 10)
                child_status = (
                    "known"
                    if (
                        start_snap.get("child_usage_status") == "known"
                        and end_snap.get("child_usage_status") == "known"
                    )
                    else "unknown"
                )
                if non_monotonic:
                    delta_status, delta_reason = "unknown", "non_monotonic_spend"
                elif usd_deltas["posted_total_usd"] is None:
                    delta_status, delta_reason = "unknown", "missing_total_spend"
                else:
                    delta_status, delta_reason = "known", None

        deltas.append(
            {
                "turn": turn_num,
                "start_boundary": start_boundary,
                "end_boundary": end_boundary,
                "nudge_ordinal": nudge_ordinal,
                "delta_status": delta_status,
                "delta_reason": delta_reason,
                "child_usage_status": child_status,
                "non_monotonic_fields": non_monotonic,
                **usd_deltas,
            }
        )

    return {
        "n_turns": len(snapshots),
        "n_confirmed_nudges": len(confirmed),
        "eventual_consistency_approximate": True,
        "posted_usd_is_lower_bound": True,
        "note": TURN_SPEND_EVENTUAL_CONSISTENCY_NOTE,
        "turn_spend_snapshots": snapshots,
        "turn_spend_deltas": deltas,
    }


def _messages(conv: Any) -> list[Any]:
    if conv is None:
        return []
    if isinstance(conv, dict):
        return list(conv.get("messages") or [])
    return list(getattr(conv, "messages", None) or [])


def _full_conversation(client: Any, session_id: Any) -> dict[str, Any]:
    # SDKs may resolve continuation/offset pages internally. Follow any cursor
    # still present on the returned page using Edison's wire parameter names.
    getter = client.get_conversation
    try:
        first = dump_jsonable(getter(session_id, limit=None))
    except TypeError as exc:
        if "unexpected" not in str(exc) or "limit" not in str(exc):
            raise
        first = dump_jsonable(getter(session_id))
    page = first
    pages = [_messages(page)]
    seen_cursors = set()
    while page.get("has_more") or page.get("continuation_cursor"):
        cursor = page.get("continuation_cursor")
        if cursor:
            key = (cursor["message_id"], cursor["block_index"])
            if key in seen_cursors:
                raise ValueError("Edison repeated a conversation continuation cursor")
            seen_cursors.add(key)
            factory = getattr(client, "get_client", None)
            http = factory() if callable(factory) else client.client
            resp = http.get(
                f"/v0.1/conversations/{session_id}",
                params={"continuation_message_id": key[0], "continuation_block_index": key[1]},
            )
            resp.raise_for_status()
            page = dump_jsonable(resp.json())
        else:
            page = dump_jsonable(getter(session_id, limit=50, offset=sum(map(len, pages))))
        messages = _messages(page)
        if not messages or (not cursor and messages == pages[-1]):
            raise ValueError("Edison conversation pagination did not advance")
        pages.append(messages)
    # Edison returns its newest page first, with messages in chronological order on each page.
    messages = []
    by_id: dict[str, dict[str, Any]] = {}
    for batch in reversed(pages):
        for message in batch:
            mid = as_id(_field(message, "message_id"))
            prior = by_id.get(mid) if mid else None
            if prior is None:
                messages.append(message)
                if mid:
                    by_id[mid] = message
            elif (
                isinstance(prior.get("content"), list)
                and isinstance(message.get("content"), list)
                and prior.get("content_block_end") is not None
                and prior["content_block_end"] == message.get("content_block_start")
            ):
                # A continuation can split one message across content-block ranges.
                prior["content"].extend(message["content"])
                prior["content_block_end"] = message.get("content_block_end")
    return {**first, "messages": messages, "has_more": False, "continuation_cursor": None}


_CHILD_DISPATCH_TOOLS = frozenset({"send_message", "wait_for_subagents"})


def tool_name_counts(conv: Any) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for msg in _messages(conv):
        data = msg.model_dump() if hasattr(msg, "model_dump") else dict(msg)
        name = data.get("name")
        if data.get("role") == "tool" and name:
            counts[str(name)] += 1
        raw = data.get("tool_calls") or []
        for item in raw:
            if not isinstance(item, dict):
                continue
            fn = item.get("function") if isinstance(item.get("function"), dict) else {}
            tname = item.get("name") or fn.get("name")
            if tname:
                counts[str(tname)] += 1
    return dict(counts)


def unanswered_child_dispatch(conv: Any) -> bool:
    """True when send_message / wait_for_subagents still lack a tool result."""
    pending: Counter[str] = Counter()
    for msg in _messages(conv):
        data = msg.model_dump() if hasattr(msg, "model_dump") else dict(msg)
        raw = data.get("tool_calls") or []
        for item in raw:
            if not isinstance(item, dict):
                continue
            fn = item.get("function") if isinstance(item.get("function"), dict) else {}
            tname = item.get("name") or fn.get("name")
            if tname in _CHILD_DISPATCH_TOOLS:
                pending[str(tname)] += 1
        name = data.get("name")
        if data.get("role") == "tool" and name in _CHILD_DISPATCH_TOOLS and pending[str(name)]:
            pending[str(name)] -= 1
    return any(pending.values())


def assistant_turn_stopped(conv: Any) -> bool:
    """True when the last message is assistant text with no pending tool_calls."""
    msgs = _messages(conv)
    if not msgs:
        return False
    last = msgs[-1]
    data = last.model_dump() if hasattr(last, "model_dump") else dict(last)
    if data.get("role") != "assistant":
        return False
    return not (data.get("tool_calls") or [])


def file_name_prefixes(payload: Any, *, n: int = 40) -> list[str]:
    names: list[str] = []

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            for key in ("name", "filename", "display_name"):
                val = obj.get(key)
                if isinstance(val, str) and val:
                    names.append(val[:n])
            for val in obj.values():
                walk(val)
        elif isinstance(obj, list):
            for val in obj:
                walk(val)

    walk(dump_jsonable(payload))
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def strip_entry_bodies(obj: Any) -> Any:
    """Index-only copy: drop content/body keys. Does not invent fields."""
    dumped = dump_jsonable(obj)
    if isinstance(dumped, dict):
        return {k: strip_entry_bodies(v) for k, v in dumped.items() if k not in _BODY_KEYS}
    if isinstance(dumped, list):
        return [strip_entry_bodies(v) for v in dumped]
    return dumped


def agent_state_len(task: Any) -> int | None:
    state = None
    if isinstance(task, dict):
        state = task.get("agent_state")
    elif task is not None:
        state = getattr(task, "agent_state", None)
    if state is None:
        return None
    if isinstance(state, list):
        return len(state)
    return 1


def project_search_criteria(project_id: str) -> list[dict[str, str]]:
    """Duck-typed SearchCriterion; operator value matches edison-client ``equals``."""
    return [{"field": "project_id", "operator": "equals", "value": str(project_id)}]


def select_history_sample(
    exec_rows: list[dict[str, Any]],
    session_id: str,
    *,
    n: int,
) -> set[str]:
    """Up to ``n`` highest-USD children plus the p90-USD child. Never the full tree by default."""
    if n <= 0:
        return set()
    children = [r for r in exec_rows if r.get("execution_id") and r["execution_id"] != session_id]
    if not children:
        return set()
    ranked = sorted(children, key=lambda r: float(r.get("cost_usd") or 0), reverse=True)
    picked = {r["execution_id"] for r in ranked[:n] if r.get("execution_id")}
    by_usd = sorted(children, key=lambda r: float(r.get("cost_usd") or 0))
    idx = min(len(by_usd) - 1, max(0, round(0.9 * (len(by_usd) - 1))))
    p90 = by_usd[idx].get("execution_id")
    if p90:
        picked.add(p90)
    return picked


def _list_files(client: Any, trajectory_id: str) -> tuple[int, Any, str | None, bool]:
    """Prefer a raw GET with ``include_entry_data=false``; else SDK ``list_files`` (bodies)."""
    raw_factory = getattr(client, "get_client", None)
    if callable(raw_factory):
        try:
            http = raw_factory()
            getter = getattr(http, "get", None)
            if callable(getter):
                resp = getter(
                    _PROVENANCE_PATH,
                    params={
                        "actor_id": [trajectory_id],
                        "operation": ["create"],
                        "include_entry_data": False,
                    },
                )
                code = int(getattr(resp, "status_code", 200) or 200)
                if code >= 400:
                    raise RuntimeError(f"{code} listing files")
                payload = resp.json() if hasattr(resp, "json") else resp
                return 200, payload, None, False
        except Exception as exc:
            fallback_err = f"{type(exc).__name__}: {exc}"
        else:
            fallback_err = None
    else:
        fallback_err = None
    getter = getattr(client, "list_files", None)
    code, payload, err = _call("list_files", getter, trajectory_id)
    if err and fallback_err:
        err = f"{err}; raw include_entry_data=false: {fallback_err}"
    return code, payload, err, True


def _get_project(client: Any, project_id: str) -> tuple[int, Any, str | None]:
    """Sync ``get_project`` if present; else raw GET ``/v0.1/projects/{id}`` (0.18.0)."""
    getter = getattr(client, "get_project", None)
    if callable(getter):
        return _call("get_project", getter, uuid_or_str(project_id))
    raw_factory = getattr(client, "get_client", None)
    if not callable(raw_factory):
        return 0, None, "get_project not implemented on client"
    try:
        http = raw_factory()
        resp = http.get(f"/v0.1/projects/{project_id}")
        code = int(getattr(resp, "status_code", 200) or 200)
        if code >= 400:
            text = getattr(resp, "text", "") or str(resp)
            return code, None, f"{code} {text}"
        payload = resp.json() if hasattr(resp, "json") else resp
        return 200, payload, None
    except Exception as exc:
        return http_status(exc) or 0, None, f"{type(exc).__name__}: {exc}"


def _payload_project_id(obj: Any) -> str | None:
    dumped = dump_jsonable(obj)
    if isinstance(dumped, dict):
        return as_id(dumped.get("project_id"))
    return as_id(getattr(obj, "project_id", None))


def _row_task_id(row: Any) -> str | None:
    if isinstance(row, dict):
        return as_id(row.get("id") or row.get("task_id") or row.get("trajectory_id"))
    return as_id(
        getattr(row, "id", None)
        or getattr(row, "task_id", None)
        or getattr(row, "trajectory_id", None)
    )


def _row_task_status(row: Any) -> str | None:
    if isinstance(row, Mapping):
        return _norm_status(row.get("status"))
    return _norm_status(getattr(row, "status", None))


def _load_cached_json(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_bytes())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _load_cached_terminal_trajectory(
    path: Path,
    *,
    known_status: str | None = None,
) -> dict[str, Any] | None:
    """Return a cached terminal trajectory payload from disk, or ``None`` if re-fetch is needed."""
    if known_status is not None and known_status not in _WORKER_TERMINAL:
        return None
    payload = _load_cached_json(path)
    if not isinstance(payload, dict):
        return None
    if _norm_status(payload.get("status")) not in _WORKER_TERMINAL:
        return None
    return payload


def _norm_session_id(raw: Any) -> str | None:
    cid = as_id(raw)
    if not cid:
        return None
    return cid.lower() if _UUID_EXACT_RE.match(cid) else cid


def _is_child_session_tool_name(name: str | None) -> bool:
    if not name:
        return False
    stripped = str(name).strip()
    return stripped in _CHILD_DISPATCH_TOOLS or bool(_CHILD_SESSION_TOOL_NAME_RE.search(stripped))


def _mapping_foreign_project(obj: Mapping[Any, Any], project_id: str | None) -> bool:
    if not project_id:
        return False
    target = _norm_session_id(project_id)
    pid = _norm_session_id(obj.get("project_id"))
    if pid and pid != target:
        return True
    if obj.get("type") == "project":
        tid = _norm_session_id(obj.get("type_id"))
        if tid and tid != target:
            return True
    return False


def _extract_session_ids_from_value(
    value: Any,
    out: list[str],
    seen: set[str],
    *,
    project_id: str | None = None,
    allow_generic_session_id: bool = False,
) -> None:
    """Extract linked child session IDs from structured tool-call args or tool outputs.

    Generic ``session_id`` fields are only extracted when ``allow_generic_session_id`` is True
    (for child/subagent/chat-spawn tool calls and their results), preventing arbitrary file
    reads containing a ``session_id`` field from being misattributed as spawned child sessions.
    """
    norm_project = _norm_session_id(project_id) if project_id else None
    allowed_keys = (
        _CHILD_SESSION_KEYS if allow_generic_session_id else _EXPLICIT_CHILD_SESSION_KEYS
    )

    def add(raw: Any) -> None:
        norm = _norm_session_id(raw)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)

    def scan_handles_and_paths(text: str) -> None:
        for match in _CHAT_HANDLE_RE.findall(text):
            add(match)
        for path_pid, cid in _PROJECT_SUBAGENT_PATH_RE.findall(text):
            if path_pid and norm_project and path_pid.lower() != norm_project:
                continue
            add(cid)

    def scan_text(text: str, *, include_key_regex: bool = True) -> None:
        scan_handles_and_paths(text)
        if not include_key_regex:
            return
        for match in _EXPLICIT_CHILD_SESSION_KEY_TEXT_RE.findall(text):
            add(match)
        if allow_generic_session_id:
            for match in _GENERIC_SESSION_KEY_TEXT_RE.findall(text):
                add(match)

    def walk(obj: Any) -> None:
        if obj is None:
            return
        if isinstance(obj, str):
            stripped = obj.strip()
            if stripped.startswith(("{", "[")):
                try:
                    parsed = json.loads(stripped)
                except ValueError:
                    scan_text(obj, include_key_regex=True)
                    return
                scan_handles_and_paths(obj)
                walk(parsed)
                return
            scan_text(obj, include_key_regex=True)
            return
        if isinstance(obj, Mapping):
            foreign_mapping = _mapping_foreign_project(obj, norm_project)
            for key, val in obj.items():
                key_s = str(key)
                if key_s in allowed_keys and isinstance(val, str):
                    if foreign_mapping:
                        continue
                    val_s = val.strip()
                    if val_s.lower().startswith("chat:"):
                        val_s = val_s[5:].strip()
                    if val_s:
                        add(val_s)
                elif key_s in {"handle", "worker_handle", "chat_handle"} and isinstance(val, str):
                    scan_handles_and_paths(val)
                elif isinstance(val, (Mapping, list, tuple)):
                    walk(val)
                elif isinstance(val, str):
                    scan_handles_and_paths(val)
                    if not foreign_mapping:
                        stripped = val.strip()
                        if stripped.startswith(("{", "[")):
                            try:
                                parsed = json.loads(stripped)
                            except ValueError:
                                pass
                            else:
                                walk(parsed)
            return
        if isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item)

    walk(value)


# Bump when harvested manifest fields change, so readers can tell which ledgers a capture has.
# v2: ``linked_child_session_ids`` is always derived from the parent conversation.
CAPTURE_SCHEMA = "kestrel.kosmos_capture/v2"


def audit_child_session_ledger(log_dir: Path) -> dict[str, Any]:
    """Compare a saved capture's child-session ledger with handles in its saved conversation.

    Reads ``manifest.json`` and ``conversation.json`` from ``log_dir`` and makes no requests.
    ``status`` is ``complete`` when every discovered handle is in the ledger or was rejected
    for scope, ``incomplete`` when some are missing, and ``ledger_not_captured`` when the
    manifest predates the ``linked_child_session_ids`` field. Missing IDs still need their
    own usage reads; this check does not establish their spend.
    """
    manifest = json.loads((log_dir / "manifest.json").read_text(encoding="utf-8"))
    conv = json.loads((log_dir / "conversation.json").read_text(encoding="utf-8"))
    session_id = manifest.get("session_id")
    found = extract_linked_child_session_ids(
        conv, parent_session_id=session_id, project_id=manifest.get("project_id")
    )
    captured = "linked_child_session_ids" in manifest
    ledger = {_norm_session_id(x) for x in manifest.get("linked_child_session_ids") or ()}
    excluded = {_norm_session_id(x) for x in manifest.get("excluded_child_session_ids") or ()}
    missing = [x for x in found if x not in ledger and x not in excluded]
    status = "ledger_not_captured" if not captured else "incomplete" if missing else "complete"
    return {
        "log_dir": str(log_dir),
        "session_id": session_id,
        "capture_schema": manifest.get("capture_schema"),
        "kestrel_version": manifest.get("kestrel_version"),
        "status": status,
        "n_conversation_handles": len(found),
        "n_ledger": len(ledger) if captured else None,
        "n_excluded": len(excluded),
        "missing_child_session_ids": missing,
    }


def extract_linked_child_session_ids(
    conv: Any,
    *,
    parent_session_id: str | None = None,
    project_id: str | None = None,
    exclude_ids: Iterable[str] | None = None,
) -> list[str]:
    """Discover linked child chat session IDs from conversation tool-call payloads and results.

    Scans ``tool_calls`` arguments and tool-result message bodies for explicit ``chat:<uuid>``
    handles, project-compatible ``/subagents/<uuid>`` workspace paths, explicit child-session
    keys, and (only for child/subagent/chat-spawn or child-dispatch tools) generic
    ``session_id`` fields without duplicating IDs or returning excluded/parent session IDs.
    """
    excluded: set[str] = set()
    if parent_session_id:
        pid = _norm_session_id(parent_session_id)
        if pid:
            excluded.add(pid)
    for raw in exclude_ids or ():
        eid = _norm_session_id(raw)
        if eid:
            excluded.add(eid)

    found: list[str] = []
    seen: set[str] = set(excluded)
    tool_name_by_call_id: dict[str, str] = {}
    for msg in _messages(conv):
        data = msg.model_dump() if hasattr(msg, "model_dump") else dict(msg)
        for item in data.get("tool_calls") or []:
            if not isinstance(item, Mapping):
                continue
            fn = item.get("function") if isinstance(item.get("function"), Mapping) else {}
            tool_name = as_id(fn.get("name") if isinstance(fn, Mapping) else None) or as_id(
                item.get("name")
            )
            call_id = as_id(item.get("id"))
            if call_id and tool_name:
                tool_name_by_call_id[call_id] = tool_name
            args = item.get("arguments")
            if args is None and isinstance(fn, Mapping):
                args = fn.get("arguments")
            if args is not None:
                _extract_session_ids_from_value(
                    args,
                    found,
                    seen,
                    project_id=project_id,
                    allow_generic_session_id=_is_child_session_tool_name(tool_name),
                )
        if data.get("role") == "tool" or data.get("tool_call_id"):
            call_id = as_id(data.get("tool_call_id"))
            tool_name = as_id(data.get("name")) or (
                tool_name_by_call_id.get(call_id) if call_id else None
            )
            _extract_session_ids_from_value(
                data.get("content"),
                found,
                seen,
                project_id=project_id,
                allow_generic_session_id=_is_child_session_tool_name(tool_name),
            )
    return found


def _row_session_id(row: Any) -> str | None:
    if isinstance(row, Mapping):
        return as_id(row.get("session_id") or row.get("id"))
    return as_id(getattr(row, "session_id", None) or getattr(row, "id", None))


def list_project_sessions(
    client: Any, project_id: str
) -> tuple[int, list[Any], list[dict[str, Any]]]:
    """Call a project-scoped ``list_sessions(project_id=)`` endpoint when the client supports it.

    Returns ``(0, [], [])`` without error when ``list_sessions`` is not implemented on the client
    (as in ``edison-client`` 0.18.x/0.19.x). Never performs an unscoped org-wide listing.
    """
    if not project_id:
        raise ValueError("project_id is required for list_sessions")
    getter = getattr(client, "list_sessions", None)
    if not callable(getter):
        return 0, [], []
    errors: list[dict[str, Any]] = []
    rows: list[Any] = []
    last_code = 0
    pid = uuid_or_str(project_id)
    for page in range(MAX_PAGES):
        offset = page * GET_TASKS_PAGE
        try:
            payload = getter(project_id=pid, limit=GET_TASKS_PAGE, offset=offset)
            code, err = 200, None
        except TypeError as exc:
            if page > 0 or ("limit" not in str(exc) and "offset" not in str(exc)):
                code, payload, err = 0, None, f"{type(exc).__name__}: {exc}"
            else:
                code, payload, err = _call("list_sessions", getter, project_id=pid)
                last_code = code or last_code
                if err:
                    errors.append(
                        {
                            "op": "list_sessions",
                            "id": project_id,
                            "status": code or None,
                            "detail": err,
                            "offset": 0,
                        }
                    )
                else:
                    if isinstance(payload, Mapping):
                        chunk = list(payload.get("sessions") or payload.get("items") or [])
                    else:
                        chunk = list(payload or [])
                    rows.extend(
                        r for r in chunk if _payload_project_id(r) in (None, str(project_id))
                    )
                break
        except Exception as exc:
            code, payload, err = http_status(exc) or 0, None, f"{type(exc).__name__}: {exc}"
        last_code = code or last_code
        if err:
            errors.append(
                {
                    "op": "list_sessions",
                    "id": project_id,
                    "status": code or None,
                    "detail": err,
                    "offset": offset,
                }
            )
            break
        if isinstance(payload, Mapping):
            chunk = list(payload.get("sessions") or payload.get("items") or [])
        else:
            chunk = list(payload or [])
        rows.extend(r for r in chunk if _payload_project_id(r) in (None, str(project_id)))
        if len(chunk) < GET_TASKS_PAGE:
            break
    return last_code or 200, rows, errors


def child_session_activity_state(
    child_session_statuses: Mapping[str, str | None],
) -> tuple[str, str | None]:
    """Classify linked child-session liveness for idle-proxy guards.

    Returns ``(state, reason)`` where ``state`` is ``"none"``, ``"terminal"``, ``"active"``, or
    ``"unknown"``. Callers implementing a heuristic idle proxy must not treat a project as idle
    when this returns ``"active"`` or ``"unknown"`` even if ``GET /v0.1/trajectories`` reports
    zero active trajectories.
    """
    if not child_session_statuses:
        return "none", None
    has_unknown = False
    for raw_status in child_session_statuses.values():
        norm = _norm_status(raw_status)
        if not norm:
            has_unknown = True
            continue
        if norm not in _WORKER_TERMINAL:
            return "active", "child_session_active"
    if has_unknown:
        return "unknown", "child_session_status_unknown"
    return "terminal", None


def list_project_tasks(
    client: Any, project_id: str
) -> tuple[int, list[Any], list[dict[str, Any]]]:
    """Paginated ``get_tasks(project_id=)``. This project only; never org-wide."""
    if not project_id:
        raise ValueError("project_id is required for get_tasks")
    return _page_get_tasks(client, project_id)


def _page_get_tasks(client: Any, project_id: str) -> tuple[int, list[Any], list[dict[str, Any]]]:
    getter = getattr(client, "get_tasks", None)
    errors: list[dict[str, Any]] = []
    rows: list[Any] = []
    last_code = 0
    pid = uuid_or_str(project_id)
    for page in range(MAX_PAGES):
        offset = page * GET_TASKS_PAGE
        code, payload, err = _call(
            "get_tasks",
            getter,
            project_id=pid,
            limit=GET_TASKS_PAGE,
            offset=offset,
        )
        last_code = code or last_code
        if err:
            errors.append(
                {
                    "op": "get_tasks",
                    "id": project_id,
                    "status": code or None,
                    "detail": err,
                    "offset": offset,
                }
            )
            break
        chunk = list(payload or [])
        rows.extend(chunk)
        if len(chunk) < GET_TASKS_PAGE:
            break
    return last_code or 200, rows, errors


def _page_project_search(
    client: Any, project_id: str
) -> tuple[int, list[Any], list[dict[str, Any]]]:
    getter = getattr(client, "search_data_storage", None)
    errors: list[dict[str, Any]] = []
    rows: list[Any] = []
    last_code = 0
    criteria = project_search_criteria(project_id)
    for page in range(MAX_PAGES):
        offset = page * SEARCH_PAGE
        code, payload, err = _call(
            "search_data_storage",
            getter,
            criteria=criteria,
            limit=SEARCH_PAGE,
            offset=offset,
            filter_logic="AND",
        )
        last_code = code or last_code
        if err:
            errors.append(
                {
                    "op": "search_data_storage",
                    "id": project_id,
                    "status": code or None,
                    "detail": err,
                    "offset": offset,
                }
            )
            break
        if isinstance(payload, dict):
            chunk = list(
                payload.get("results") or payload.get("entries") or payload.get("items") or []
            )
        else:
            chunk = list(payload or [])
        rows.extend(chunk)
        if len(chunk) < SEARCH_PAGE:
            break
    return last_code or 200, rows, errors


def project_entry_snapshot(
    client: Any, project_id: str
) -> tuple[set[str], list[dict[str, Any]]] | None:
    """Return ``(visible_names, raw_rows)`` for one project, or None if discovery failed."""
    _, rows, errors = _page_project_search(client, project_id)
    if errors:
        return None
    dumped = [r for r in (dump_jsonable(row) for row in rows) if isinstance(r, dict)]
    return set(file_name_prefixes(dumped, n=256)), dumped


def project_entry_names(client: Any, project_id: str) -> set[str] | None:
    """Return visible names for one project, or None if discovery failed."""
    snap = project_entry_snapshot(client, project_id)
    return None if snap is None else snap[0]


def project_entry_revision_key(
    rows: Sequence[Mapping[str, Any]],
    names: Collection[str],
) -> tuple[tuple[tuple[Any, ...], ...], bool]:
    """Return ``(sorted_revision_tuples, has_revision_metadata)`` for matching entries.

    Inspects entry ids, revision generations, timestamps, sizes, dataset/label ids,
    and checksums from ``search_data_storage`` rows so polling loops can skip full
    ``complete_log`` downloads when required handoff and companion entries are unchanged.
    """
    wanted = {str(n) for n in names}
    entries: list[tuple[Any, ...]] = []
    has_revision_metadata = False
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        ds = row.get("data_storage") if isinstance(row.get("data_storage"), Mapping) else row
        name = str(ds.get("name") or row.get("name") or "")
        if name not in wanted:
            continue
        entry_id = _search_entry_id(row)
        rev_gen = (
            ds.get("revision_generation")
            if ds.get("revision_generation") is not None
            else row.get("revision_generation")
        )
        modified_at = (
            ds.get("modified_at")
            or ds.get("updated_at")
            or row.get("modified_at")
            or row.get("updated_at")
        )
        created_at = ds.get("created_at") or row.get("created_at")
        dataset_id = ds.get("dataset_id") or row.get("dataset_id")
        label = ds.get("label") or row.get("label")
        status = ds.get("status") or row.get("status")
        ds_meta = ds.get("metadata") if isinstance(ds.get("metadata"), Mapping) else {}
        row_meta = row.get("metadata") if isinstance(row.get("metadata"), Mapping) else {}
        size = (
            ds_meta.get("size")
            if ds_meta.get("size") is not None
            else (
                row_meta.get("size")
                if row_meta.get("size") is not None
                else (ds.get("size") if ds.get("size") is not None else row.get("size"))
            )
        )
        checksum = (
            ds.get("sha256")
            or ds.get("checksum")
            or ds.get("etag")
            or row.get("sha256")
            or row.get("checksum")
            or row.get("etag")
        )
        if any(
            val is not None
            for val in (rev_gen, modified_at, created_at, dataset_id, label, size, checksum)
        ):
            has_revision_metadata = True
        entries.append(
            (
                name,
                entry_id or "",
                "" if rev_gen is None else str(rev_gen),
                "" if modified_at is None else str(modified_at),
                "" if created_at is None else str(created_at),
                "" if dataset_id is None else str(dataset_id),
                "" if label is None else str(label),
                "" if status is None else str(status),
                "" if size is None else str(size),
                "" if checksum is None else str(checksum),
            )
        )
    entries.sort()
    return tuple(entries), has_revision_metadata


def _search_entry_id(row: Any) -> str | None:
    dumped = dump_jsonable(row)
    if not isinstance(dumped, dict):
        return None
    ds = dumped.get("data_storage")
    if isinstance(ds, dict):
        return as_id(ds.get("id") or ds.get("data_storage_id"))
    return as_id(dumped.get("id") or dumped.get("data_storage_id") or dumped.get("entry_id"))


def _entry_name(entry: Any) -> str:
    dumped = dump_jsonable(entry)
    if not isinstance(dumped, dict):
        return ""
    ds = dumped.get("data_storage") if isinstance(dumped.get("data_storage"), dict) else dumped
    raw = ds.get("name") if isinstance(ds, dict) else None
    return str(raw or "")


def _search_entry_name(row: Any) -> str:
    name = _entry_name(row)
    if name:
        return name
    dumped = dump_jsonable(row)
    if not isinstance(dumped, dict):
        return ""
    ds = dumped.get("data_storage") if isinstance(dumped.get("data_storage"), dict) else dumped
    file_path = ds.get("file_path") if isinstance(ds, dict) else None
    if isinstance(file_path, str) and file_path.strip():
        return Path(file_path.strip()).name
    return ""


def _entry_is_collection(entry: Any) -> bool:
    dumped = dump_jsonable(entry)
    if not isinstance(dumped, dict):
        return False
    ds = dumped.get("data_storage") if isinstance(dumped.get("data_storage"), dict) else dumped
    return bool(ds.get("is_collection")) if isinstance(ds, dict) else False


def _entry_has_inline_content(entry: Any) -> bool:
    dumped = dump_jsonable(entry)
    if not isinstance(dumped, dict):
        return False
    for key in ("content", "entry_data"):
        val = dumped.get(key)
        if isinstance(val, str) and val.strip():
            return True
    ds = dumped.get("data_storage")
    if isinstance(ds, dict):
        val = ds.get("content")
        if isinstance(val, str) and val.strip():
            return True
    return False


def _entry_content_is_null(entry: Any) -> bool:
    dumped = dump_jsonable(entry)
    if not isinstance(dumped, dict):
        return False
    if "content" in dumped and dumped.get("content") is None:
        return True
    ds = dumped.get("data_storage")
    return isinstance(ds, dict) and "content" in ds and ds.get("content") is None


def _entry_signed_url(entry: Any) -> str | None:
    dumped = dump_jsonable(entry)
    if not isinstance(dumped, dict):
        return None
    locations = dumped.get("storage_locations")
    if not isinstance(locations, list):
        return None
    fallback: str | None = None
    for loc in locations:
        if not isinstance(loc, dict):
            continue
        cfg = loc.get("storage_config")
        if not isinstance(cfg, dict):
            continue
        url = cfg.get("signed_url")
        if not isinstance(url, str) or not url.strip():
            continue
        cleaned = url.strip()
        if str(cfg.get("storage_type") or "").lower() == "gcs":
            return cleaned
        if fallback is None:
            fallback = cleaned
    return fallback


def _entry_storage_location(entry: Any) -> str | None:
    dumped = dump_jsonable(entry)
    if not isinstance(dumped, dict):
        return None
    locations = dumped.get("storage_locations")
    if not isinstance(locations, list):
        return None
    fallback: str | None = None
    for loc in locations:
        if not isinstance(loc, dict):
            continue
        cfg = loc.get("storage_config")
        if not isinstance(cfg, dict):
            continue
        raw = cfg.get("location")
        if not isinstance(raw, str) or not raw.strip():
            continue
        cleaned = raw.strip()
        if str(cfg.get("storage_type") or "").lower() == "gcs":
            return cleaned
        if fallback is None:
            fallback = cleaned
    return fallback


def _entry_revision_fingerprint(entry: Any) -> tuple[str, ...] | None:
    """Return a stable revision identity for ``entry`` (excluding ephemeral signed URLs)."""
    dumped = dump_jsonable(entry)
    if not isinstance(dumped, dict):
        return None
    ds = dumped.get("data_storage") if isinstance(dumped.get("data_storage"), dict) else dumped
    rev_id = dumped.get("revision_id") or ds.get("revision_id")
    cur_rev_id = dumped.get("current_revision_id") or ds.get("current_revision_id")
    rev_gen = (
        dumped.get("revision_generation")
        if dumped.get("revision_generation") is not None
        else ds.get("revision_generation")
    )
    version = dumped.get("version") if dumped.get("version") is not None else ds.get("version")
    modified_at = (
        ds.get("modified_at")
        or ds.get("updated_at")
        or dumped.get("modified_at")
        or dumped.get("updated_at")
    )
    location = _entry_storage_location(dumped)
    parts = (
        "" if rev_id is None else str(rev_id),
        "" if cur_rev_id is None else str(cur_rev_id),
        "" if rev_gen is None else str(rev_gen),
        "" if version is None else str(version),
        "" if modified_at is None else str(modified_at),
        "" if location is None else str(location),
    )
    if not any(parts):
        return None
    return parts


def _entry_recency_key(entry: Any) -> tuple[int, int, str, str] | None:
    """Return a sortable recency key when revision/timestamp metadata is present."""
    dumped = dump_jsonable(entry)
    if not isinstance(dumped, dict):
        return None
    ds = dumped.get("data_storage") if isinstance(dumped.get("data_storage"), dict) else dumped
    rev_gen = (
        dumped.get("revision_generation")
        if dumped.get("revision_generation") is not None
        else ds.get("revision_generation")
    )
    version = dumped.get("version") if dumped.get("version") is not None else ds.get("version")
    modified_at = (
        ds.get("modified_at")
        or ds.get("updated_at")
        or dumped.get("modified_at")
        or dumped.get("updated_at")
    )
    created_at = ds.get("created_at") or dumped.get("created_at")
    if all(v is None for v in (rev_gen, version, modified_at, created_at)):
        return None
    try:
        rev_int = int(rev_gen) if rev_gen is not None else -1
    except (TypeError, ValueError):
        rev_int = -1
    try:
        ver_int = int(version) if version is not None else -1
    except (TypeError, ValueError):
        ver_int = -1
    return (
        rev_int,
        ver_int,
        "" if modified_at is None else str(modified_at),
        "" if created_at is None else str(created_at),
    )


def _read_prior_entry_fingerprint(path: Path) -> tuple[str, ...] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_bytes())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return _entry_revision_fingerprint(payload)


_SignedUrlCandidate = tuple[
    str, Any, str | None, str | None, tuple[str, ...] | None, tuple[str, ...] | None
]


def _select_signed_url_candidates(
    candidates: Sequence[_SignedUrlCandidate],
    *,
    signed_url_names: Collection[str] | None,
    all_signed_url_revisions: bool = False,
) -> list[_SignedUrlCandidate]:
    """Filter non-inlined entries by name and, by default, prefer latest revisions."""
    wanted = {str(n) for n in signed_url_names} if signed_url_names is not None else None
    filtered = [
        item
        for item in candidates
        if wanted is None or (item[2] is not None and item[2] in wanted)
    ]
    if all_signed_url_revisions:
        return filtered
    by_name: dict[str, list[_SignedUrlCandidate]] = {}
    ordered_names: list[str] = []
    unnamed: list[_SignedUrlCandidate] = []
    for item in filtered:
        name = item[2]
        if not name:
            unnamed.append(item)
            continue
        if name not in by_name:
            ordered_names.append(name)
            by_name[name] = []
        by_name[name].append(item)

    selected: list[_SignedUrlCandidate] = []
    seen_locations: set[tuple[str, str]] = set()
    for name in ordered_names:
        group = by_name[name]
        with_recency = [
            (key, item) for item in group if (key := _entry_recency_key(item[1])) is not None
        ]
        if with_recency:
            # Keep only the newest revision for this filename when revision metadata exists.
            best = max(with_recency, key=lambda pair: (pair[0], pair[1][0]))[1]
            chosen = [best]
        else:
            chosen = group
        for item in chosen:
            loc = _entry_storage_location(item[1])
            if loc:
                loc_key = (name, loc)
                if loc_key in seen_locations:
                    continue
                seen_locations.add(loc_key)
            selected.append(item)
    selected.extend(unnamed)
    return selected


def _redact_url_error(detail: str, url: str) -> str:
    if "?" in url:
        base = url.split("?", 1)[0]
        detail = detail.replace(url, f"{base}?<redacted>")
    return detail


def _download_signed_url(
    url: str,
    target: Path,
    *,
    max_bytes: int | None,
    timeout_s: float = DEFAULT_SIGNED_URL_TIMEOUT_S,
    opener: Any = None,
) -> tuple[int, int, str | None, str | None]:
    """Stream a GCS signed_url into ``target`` atomically while enforcing ``max_bytes``."""
    if max_bytes is not None and max_bytes <= 0:
        return 0, 0, "signed_url download skipped (max_signed_url_bytes <= 0)", "skipped"
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        return 0, 0, f"unsupported signed_url scheme: {parsed.scheme or 'none'}", "invalid_url"
    open_fn = opener if opener is not None else urllib.request.urlopen
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        try:
            resp = open_fn(url, timeout=timeout_s)
        except TypeError as exc:
            if opener is None or "timeout" not in str(exc):
                raise
            resp = open_fn(url)
        with resp:
            code = int(getattr(resp, "status", None) or getattr(resp, "code", None) or 200)
            if code >= 400:
                return code, 0, f"signed_url HTTP {code}", "download_failed"
            headers = getattr(resp, "headers", None)
            raw_len = headers.get("Content-Length") if headers is not None else None
            if raw_len is not None and max_bytes is not None:
                try:
                    content_len = int(raw_len)
                except (TypeError, ValueError):
                    content_len = None
                if content_len is not None and content_len > max_bytes:
                    return (
                        code,
                        0,
                        f"signed_url content-length {content_len} exceeds "
                        f"max_signed_url_bytes ({max_bytes})",
                        "size_cap_exceeded",
                    )
            total = 0
            with NamedTemporaryFile(mode="wb", dir=target.parent, delete=False) as temp:
                staged = Path(temp.name)
                try:
                    while True:
                        chunk = resp.read(_SIGNED_URL_CHUNK_BYTES)
                        if not chunk:
                            break
                        if isinstance(chunk, str):
                            chunk = chunk.encode("utf-8")
                        total += len(chunk)
                        if max_bytes is not None and total > max_bytes:
                            temp.close()
                            staged.unlink(missing_ok=True)
                            return (
                                code,
                                total,
                                f"signed_url body exceeds max_signed_url_bytes ({max_bytes})",
                                "size_cap_exceeded",
                            )
                        temp.write(chunk)
                    temp.close()
                    staged.replace(target)
                finally:
                    staged.unlink(missing_ok=True)
            return code, total, None, None
    except urllib.error.HTTPError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        detail = _redact_url_error(f"HTTPError: {code} {getattr(exc, 'reason', '')}".strip(), url)
        return code, 0, detail, "download_failed"
    except Exception as exc:
        detail = _redact_url_error(f"{type(exc).__name__}: {exc}", url)
        return http_status(exc) or 0, 0, detail, "download_failed"


def extract_child_session_ids(
    conv: Any,
    *,
    session_id: str | None = None,
    project_id: str | None = None,
) -> list[str]:
    """Extract child chat session UUIDs from parent conversation handles and subagent paths."""
    subagent_re = (
        re.compile(rf"/projects/{re.escape(str(project_id))}/subagents/({_UUID_PATTERN})\b")
        if project_id
        else None
    )
    exclude = str(session_id).lower() if session_id else ""
    seen: set[str] = set()
    out: list[str] = []
    for msg in _messages(conv):
        dumped = dump_jsonable(msg)
        if isinstance(dumped, dict):
            chunks = [
                json.dumps(dumped.get("content"), default=str),
                json.dumps(dumped.get("tool_calls"), default=str),
            ]
        else:
            chunks = [json.dumps(dumped, default=str)]
        for text in chunks:
            for match in _CHAT_HANDLE_RE.finditer(text):
                cid = match.group(1).lower()
                if cid != exclude and cid not in seen:
                    seen.add(cid)
                    out.append(cid)
            if subagent_re is not None:
                for match in subagent_re.finditer(text):
                    cid = match.group(1).lower()
                    if cid != exclude and cid not in seen:
                        seen.add(cid)
                        out.append(cid)
    return out


def _session_project_id(session_payload: Any) -> str | None:
    dumped = dump_jsonable(session_payload)
    items = dumped if isinstance(dumped, list) else [dumped]
    for item in items:
        if not isinstance(item, dict):
            continue
        pid = as_id(item.get("project_id"))
        if pid:
            return pid
        if item.get("type") in (None, "project"):
            tid = as_id(item.get("type_id"))
            if tid:
                return tid
    return None


def _parse_iso_datetime(raw: Any) -> datetime | None:
    text = as_id(raw)
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _session_created_at(session_payload: Any) -> datetime | None:
    dumped = dump_jsonable(session_payload)
    items = dumped if isinstance(dumped, list) else [dumped]
    for item in items:
        if not isinstance(item, dict):
            continue
        parsed = _parse_iso_datetime(item.get("created_at"))
        if parsed is not None:
            return parsed
    return None


def verify_child_session_scope(
    client: Any,
    candidate_id: str,
    *,
    project_id: str | None,
    parent_session_id: str | None = None,
    allowed_sub_project_ids: Collection[str] = (),
    exclude_ids: Collection[str] = (),
    exclude_project_ids: Collection[str] = (),
    parent_created_at: datetime | None = None,
    explicit_handle: bool = False,
    session_payload: Any = None,
    session_fetched: bool = False,
    session_status_code: int | None = None,
    session_error: str | None = None,
) -> dict[str, Any]:
    """Verify that a candidate linked child session belongs to this run's project scope.

    Excludes IDs in ``exclude_ids``, sessions belonging to ``exclude_project_ids`` or foreign
    projects, sessions created before the parent session, and unverified candidates when
    ``get_session`` fails or is unavailable under a known ``project_id``. Explicit runtime
    handles (``chat:<uuid>`` or ``/projects/{project_id}/subagents/<uuid>``) that spawn their
    own sub-project are accepted as linked sub-projects unless excluded or predating the parent.
    """
    cid = _norm_session_id(candidate_id)
    norm_parent = _norm_session_id(parent_session_id) if parent_session_id else None
    norm_project = _norm_session_id(project_id) if project_id else None
    norm_excludes = {nid for raw in exclude_ids if (nid := _norm_session_id(raw))}
    norm_exclude_projects = {
        nid for raw in exclude_project_ids if (nid := _norm_session_id(raw))
    }
    norm_allowed_sub = {
        nid for raw in allowed_sub_project_ids if (nid := _norm_session_id(raw))
    }

    def result(
        allowed: bool,
        reason: str,
        *,
        cand_pid: str | None = None,
        sub_pid: str | None = None,
        payload: Any = None,
        status_code: int | None = None,
        error: str | None = None,
        cacheable: bool = True,
    ) -> dict[str, Any]:
        return {
            "allowed": allowed,
            "reason": reason,
            "project_id": cand_pid,
            "sub_project_id": sub_pid,
            "session": payload,
            "status_code": status_code,
            "error": error,
            "cacheable": cacheable,
        }

    if not cid or (norm_parent and cid == norm_parent) or cid in norm_excludes:
        return result(False, "excluded_session_id")

    code = session_status_code
    payload = session_payload
    err = session_error
    if not session_fetched:
        getter = getattr(client, "get_session", None)
        if callable(getter):
            code, payload, err = _call("get_session", getter, uuid_or_str(cid))
        else:
            code, payload, err = 0, None, "get_session not implemented on client"

    if err:
        unavailable = "not implemented" in str(err).lower()
        return result(
            False,
            "get_session_unavailable" if unavailable else "get_session_error",
            status_code=code or None,
            error=str(err),
            cacheable=unavailable,
        )

    cand_pid = _session_project_id(payload)
    norm_cand_pid = _norm_session_id(cand_pid) if cand_pid else None
    cand_created = _session_created_at(payload)

    if norm_cand_pid and norm_cand_pid in norm_exclude_projects:
        return result(
            False,
            "excluded_project_id",
            cand_pid=cand_pid,
            payload=payload,
            status_code=code or None,
        )
    if (
        parent_created_at is not None
        and cand_created is not None
        and cand_created < parent_created_at - _CHILD_SESSION_CLOCK_SKEW
    ):
        return result(
            False,
            "predates_parent_session",
            cand_pid=cand_pid,
            payload=payload,
            status_code=code or None,
        )

    if not norm_project:
        return result(
            True,
            "no_project_scope",
            cand_pid=cand_pid,
            payload=payload,
            status_code=code or None,
        )

    if not norm_cand_pid:
        if explicit_handle:
            return result(
                True,
                "explicit_handle_unscoped_metadata",
                payload=payload,
                status_code=code or None,
            )
        return result(
            False,
            "missing_project_id",
            payload=payload,
            status_code=code or None,
        )

    if norm_cand_pid == norm_project:
        return result(
            True,
            "project_match",
            cand_pid=cand_pid,
            payload=payload,
            status_code=code or None,
        )
    if norm_cand_pid in norm_allowed_sub:
        return result(
            True,
            "sub_project_match",
            cand_pid=cand_pid,
            sub_pid=cand_pid,
            payload=payload,
            status_code=code or None,
        )
    if explicit_handle:
        return result(
            True,
            "explicit_sub_project",
            cand_pid=cand_pid,
            sub_pid=cand_pid,
            payload=payload,
            status_code=code or None,
        )
    return result(
        False,
        "foreign_project",
        cand_pid=cand_pid,
        payload=payload,
        status_code=code or None,
    )


def _task_references_project_subagents(task: Any, project_id: str) -> bool:
    if not project_id or task is None:
        return False
    marker = f"/projects/{project_id}/subagents/"
    return marker in json.dumps(dump_jsonable(task), default=str)


_WORKER_TERMINAL = frozenset(
    {"success", "fail", "failed", "cancelled", "truncated", "interrupted"}
)


def _attempt_looks_stopped(attempt: dict[str, Any]) -> bool:
    return attempt.get("op") == "cancel_task" and str(
        attempt.get("status_after") or ""
    ).lower() in {"cancelled", "interrupted"}


def _norm_status(value: Any) -> str | None:
    if hasattr(value, "value"):
        value = value.value
    cleaned = str(value or "").strip().lower()
    return cleaned or None


def summarize_stop_attempts(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    """Separate unverified parent chat interrupts from per-worker cancel_task outcomes."""
    parent_attempts = [
        a for a in attempts if isinstance(a, dict) and a.get("op") == "chat_interrupt"
    ]
    last_parent = parent_attempts[-1] if parent_attempts else {}
    requested_ids: list[str] = []
    worker_outcomes: dict[str, str | None] = {}
    for attempt in attempts:
        if not isinstance(attempt, dict) or attempt.get("op") != "cancel_task":
            continue
        tid = str(attempt.get("id") or "").strip()
        if not tid:
            continue
        if tid not in requested_ids:
            requested_ids.append(tid)
        after = _norm_status(attempt.get("status_after"))
        if after is not None or tid not in worker_outcomes:
            worker_outcomes[tid] = after
    observed_terminal = [
        tid for tid in requested_ids if worker_outcomes.get(tid) in _WORKER_TERMINAL
    ]
    unconfirmed = [tid for tid in requested_ids if tid not in observed_terminal]
    return {
        "parent_interrupt": {
            "requested": bool(parent_attempts),
            "n_attempts": len(parent_attempts),
            "http_status": last_parent.get("status"),
            "response_status": _norm_status(last_parent.get("status_after")),
            "termination_verified": False,
        },
        "worker_cancellations": {
            "requested_ids": requested_ids,
            "observed_terminal_ids": observed_terminal,
            "unconfirmed_ids": unconfirmed,
            "outcomes": worker_outcomes,
        },
    }


def harvest_kosmos_session(
    client: Any,
    dest: Path,
    *,
    session_id: str,
    project_id: str | None = None,
    persona_id: str | None = None,
    job_name: str | None = None,
    run_id: str | None = None,
    execution_type: Any = SESSION_USAGE_TYPE,
    history: bool = False,
    history_sample_n: int = 0,
    cancel_attempts: list[dict[str, Any]] | None = None,
    extra_manifest: dict[str, Any] | None = None,
    get_only: bool = False,
    linked_child_session_ids: Iterable[str] | None = None,
    child_session_usages: Mapping[str, Any] | None = None,
    exclude_child_session_ids: Iterable[str] | None = None,
    exclude_project_ids: Iterable[str] | None = None,
    max_signed_url_bytes: int | None = DEFAULT_MAX_SIGNED_URL_BYTES,
    max_total_signed_url_bytes: int | None = DEFAULT_MAX_TOTAL_SIGNED_URL_BYTES,
    signed_url_names: Collection[str] | None = None,
    all_signed_url_revisions: bool = False,
    signed_url_opener: Any = None,
    include_trajectories: bool = True,
    harvest_mode: str = "full",
    max_workers: int = DEFAULT_HARVEST_MAX_WORKERS,
    retry_backoff_s: float = DEFAULT_HARVEST_RETRY_BACKOFF_S,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """GET session/usage/conversation/tasks/files and write verbatim JSON under ``dest``.

    Child ``get_task`` defaults to last state (``history=False``, ``verbose=True``).
    ``history=True`` for every child is opt-in and must not be used on 346-heron trees.
    ``get_only`` requires a project and omits the POST-backed project storage search
    and trajectory lookups for IDs not returned by the project task list.
    ``harvest_mode="slim"`` skips trajectory bodies and limits project entry downloads
    to ``signed_url_names`` when provided, preserving usage and handoff freeze data.
    """
    harvest_mode = validate_harvest_mode(harvest_mode)
    if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
        raise ValueError(f"max_workers must be a positive integer, got {max_workers!r}")
    if get_only and not project_id:
        raise ValueError("GET-only Kosmos harvest requires a project_id")
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    errors: list[dict[str, Any]] = []
    status_codes: dict[str, Any] = {}
    byte_sizes: dict[str, int] = {}
    rel_paths: list[str] = []
    state_lens: dict[str, int] = {}

    def record(rel: str, obj: Any) -> None:
        size = write_json(dest / rel, obj)
        byte_sizes[rel] = size
        rel_paths.append(rel)

    def note_err(op: str, target: str | None, code: int, detail: str | None, **extra: Any) -> None:
        row = {"op": op, "id": target, "status": code or None, "detail": detail}
        row.update({k: v for k, v in extra.items() if v is not None})
        errors.append(row)

    sid = uuid_or_str(session_id)
    code, session, err = _call("get_session", getattr(client, "get_session", None), sid)
    status_codes["session"] = code or None
    if err:
        note_err("get_session", session_id, code, err)
    else:
        record("session.json", session)

    if project_id:
        pcode, project, perr = _get_project(client, project_id)
        status_codes["project"] = pcode or None
        if perr:
            note_err("get_project", project_id, pcode, perr)
        else:
            record("project.json", project)

    usage_fn = getattr(client, "get_job_event_usage", None)
    code, usage, err = _call(
        "get_job_event_usage", usage_fn, sid, execution_type_arg(execution_type)
    )
    status_codes["usage_session"] = code or None
    if err:
        note_err("get_job_event_usage", session_id, code, err)
        usage = None
    else:
        record("usage_session.json", usage)

    code, conv, err = _call("get_conversation", _full_conversation, client, sid)
    status_codes["conversation"] = code or None
    if err:
        note_err("get_conversation", session_id, code, err)
        conv = None
    else:
        record("conversation.json", conv)

    claim_fn = getattr(client, "get_chat_sandbox_claim", None)
    code, claim, err = _call("get_chat_sandbox_claim", claim_fn, sid)
    status_codes["sandbox_claim"] = code or None
    if err:
        note_err("get_chat_sandbox_claim", session_id, code, err)
    elif claim is not None:
        record("sandbox_claim.json", claim)

    exec_rows = _executions(usage)
    seen_ids: dict[str, None] = {}

    project_task_ids: list[str] = []
    sub_project_ids: list[str] = []
    sub_project_task_ids: list[str] = []
    parent_created_at = _session_created_at(session)
    excluded_session_ids: set[str] = {
        nid for raw in (exclude_child_session_ids or ()) if (nid := _norm_session_id(raw))
    }
    excluded_proj_ids: set[str] = {
        nid for raw in (exclude_project_ids or ()) if (nid := _norm_session_id(raw))
    }
    excluded_child_session_reasons = dict.fromkeys(excluded_session_ids, "excluded_session_id")
    verified_child_cache: dict[str, dict[str, Any]] = {}
    explicit_handle_ids = extract_child_session_ids(
        conv, session_id=session_id, project_id=project_id
    )
    explicit_handle_set = set(explicit_handle_ids)
    child_session_ids: list[str] = []
    harvested_child_usages: dict[str, Any] = {}
    for cid in explicit_handle_ids:
        ver = verify_child_session_scope(
            client,
            cid,
            project_id=project_id,
            parent_session_id=session_id,
            allowed_sub_project_ids=sub_project_ids,
            exclude_ids=excluded_session_ids,
            exclude_project_ids=excluded_proj_ids,
            parent_created_at=parent_created_at,
            explicit_handle=True,
        )
        verified_child_cache[cid] = ver
        if ver["status_code"] is not None or ver["error"]:
            status_codes.setdefault("child_sessions", {})[cid] = ver["status_code"]
        if ver["error"]:
            note_err(
                "get_session",
                cid,
                ver["status_code"] or 0,
                ver["error"],
                scope="child_session",
            )
        if not ver["allowed"]:
            excluded_child_session_reasons[cid] = ver["reason"]
            continue
        child_session_ids.append(cid)
        if ver["session"] is not None:
            record(f"child_sessions/{cid}.json", ver["session"])
        sub_pid = ver["sub_project_id"]
        if sub_pid and sub_pid != str(project_id) and sub_pid not in sub_project_ids:
            sub_project_ids.append(sub_pid)
        if callable(usage_fn):
            csid = uuid_or_str(cid)
            cucode, cusage, cuerr = _call(
                "get_job_event_usage", usage_fn, csid, execution_type_arg(execution_type)
            )
            status_codes.setdefault("child_session_usage", {})[cid] = cucode or None
            if cuerr:
                note_err("get_job_event_usage", cid, cucode, cuerr, scope="child_session")
            else:
                record(f"child_sessions/{cid}.usage.json", cusage)
                harvested_child_usages[cid] = cusage

    known_task_statuses: dict[str, str] = {}
    project_tasks_scoped = False
    if project_id:
        tcode, trows, terrs = _page_get_tasks(client, project_id)
        status_codes["get_tasks"] = tcode or None
        errors.extend(terrs)
        if not terrs:
            record("project_tasks.json", trows)
        for trow in trows:
            tid = _row_task_id(trow)
            if tid and _payload_project_id(trow) in (None, project_id):
                project_task_ids.append(tid)
                tstatus = _row_task_status(trow)
                if tstatus:
                    known_task_statuses[tid] = tstatus
                if not get_only or tid != session_id:
                    seen_ids.setdefault(tid, None)
        sub_project_tasks_ok = True
        for sub_pid in list(sub_project_ids):
            stcode, strows, sterrs = _page_get_tasks(client, sub_pid)
            status_codes.setdefault("sub_project_get_tasks", {})[sub_pid] = stcode or None
            errors.extend(sterrs)
            if sterrs:
                sub_project_tasks_ok = False
            else:
                record(f"sub_projects/{sub_pid}/tasks.json", strows)
            for strow in strows:
                tid = _row_task_id(strow)
                if tid and tid != session_id and _payload_project_id(strow) in (None, sub_pid):
                    if tid not in sub_project_task_ids:
                        sub_project_task_ids.append(tid)
                    tstatus = _row_task_status(strow)
                    if tstatus:
                        known_task_statuses[tid] = tstatus
                    seen_ids.setdefault(tid, None)
        project_tasks_scoped = (not terrs) and sub_project_tasks_ok
        disc_fn = getattr(client, "list_discoveries_for_project", None)
        dcode, discs, derr = _call("list_discoveries_for_project", disc_fn, uuid_or_str(project_id))
        status_codes["discoveries"] = dcode or None
        if derr:
            note_err("list_discoveries_for_project", project_id, dcode, derr)
        elif discs is not None:
            record("discoveries.json", discs)

    foreign_ids: list[str] = []
    foreign_set: set[str] = set()
    if project_tasks_scoped:
        scoped_task_ids = set(project_task_ids) | set(sub_project_task_ids)
        child_session_set = set(child_session_ids)
        for row in exec_rows:
            eid = row.get("execution_id")
            if (
                eid
                and eid != session_id
                and eid not in scoped_task_ids
                and eid not in child_session_set
                and eid not in foreign_set
            ):
                foreign_set.add(eid)
                foreign_ids.append(eid)
    elif not get_only:
        for row in exec_rows:
            eid = row.get("execution_id")
            if eid:
                seen_ids.setdefault(eid, None)

    exec_child_ids = [
        row["execution_id"]
        for row in exec_rows
        if row.get("execution_id") and row["execution_id"] != session_id
    ]
    history_exec_rows = (
        [r for r in exec_rows if r.get("execution_id") not in foreign_set]
        if project_tasks_scoped
        else exec_rows
    )
    history_ids: set[str] = set()
    if history:
        history_ids = {eid for eid in exec_child_ids if eid not in foreign_set}
    else:
        history_ids = select_history_sample(history_exec_rows, session_id, n=history_sample_n)

    traj_status: dict[str, int | None] = {}
    n_traj_ok = 0
    n_traj_cache_hits = 0
    n_files = 0
    n_history = 0
    prefixes: list[str] = []
    get_task = getattr(client, "get_task", None)
    fetch_trajectories = include_trajectories and harvest_mode != "slim"
    if fetch_trajectories and seen_ids:
        ordered_eids = list(seen_ids)
        total_trajs = len(ordered_eids)
        known_sub_pids = frozenset(sub_project_ids)

        def _fetch_one_trajectory(eid: str) -> dict[str, Any]:
            rel = f"trajectories/{eid}.json"
            traj_path = dest / rel
            cached_task = _load_cached_terminal_trajectory(
                traj_path, known_status=known_task_statuses.get(eid)
            )
            if cached_task is not None:
                task = cached_task
                from_cache = True
                tcode: int | None = None
            else:
                from_cache = False
                tcode_raw, task, terr = _call_with_retry(
                    "get_task",
                    get_task,
                    eid,
                    history=False,
                    verbose=True,
                    backoff_s=retry_backoff_s,
                )
                tcode = tcode_raw or None
                if terr:
                    return {
                        "eid": eid,
                        "tcode": tcode,
                        "task_err": (tcode_raw, terr),
                    }
            pid = _payload_project_id(task)
            sub_pid_hit: str | None = None
            if project_id and pid and pid != str(project_id):
                if pid in known_sub_pids or _task_references_project_subagents(task, project_id):
                    sub_pid_hit = pid
                else:
                    return {
                        "eid": eid,
                        "tcode": tcode,
                        "foreign": True,
                    }
            if from_cache:
                try:
                    cached_size = traj_path.stat().st_size
                except OSError:
                    cached_size = 0
            else:
                cached_size = write_json(traj_path, task)

            frel = f"files/{eid}.json"
            fpath = dest / frel
            cached_files = _load_cached_json(fpath) if from_cache else None
            if cached_files is not None:
                try:
                    fsize = fpath.stat().st_size
                except OSError:
                    fsize = 0
                files_res: dict[str, Any] = {
                    "ok": True,
                    "size": fsize,
                    "prefixes": file_name_prefixes(cached_files),
                    "code": None,
                }
            else:
                attempt = 0
                while True:
                    fcode, files, ferr, _bodies = _list_files(client, eid)
                    if (
                        not ferr
                        or fcode not in _RETRYABLE_HTTP_STATUSES
                        or attempt >= DEFAULT_HARVEST_RETRY_ATTEMPTS
                    ):
                        break
                    if retry_backoff_s > 0:
                        time.sleep(retry_backoff_s * (2**attempt))
                    attempt += 1
                if ferr:
                    files_res = {"ok": False, "code": fcode, "err": ferr}
                else:
                    fsize = write_json(fpath, files)
                    files_res = {
                        "ok": True,
                        "size": fsize,
                        "prefixes": file_name_prefixes(files),
                        "code": fcode or None,
                    }

            hist_res: dict[str, Any] | None = None
            if eid in history_ids:
                hrel = f"trajectories/{eid}.history.json"
                hpath = dest / hrel
                cached_htask = _load_cached_json(hpath) if from_cache else None
                if isinstance(cached_htask, dict):
                    try:
                        hsize = hpath.stat().st_size
                    except OSError:
                        hsize = 0
                    hist_res = {
                        "ok": True,
                        "size": hsize,
                        "slen": agent_state_len(cached_htask),
                        "code": None,
                        "cached": True,
                    }
                else:
                    hcode, htask, herr = _call_with_retry(
                        "get_task",
                        get_task,
                        eid,
                        history=True,
                        verbose=True,
                        backoff_s=retry_backoff_s,
                    )
                    if herr:
                        hist_res = {"ok": False, "code": hcode, "err": herr}
                    else:
                        hsize = write_json(hpath, htask)
                        hist_res = {
                            "ok": True,
                            "size": hsize,
                            "slen": agent_state_len(htask),
                            "code": hcode or None,
                            "cached": False,
                        }

            return {
                "eid": eid,
                "tcode": tcode,
                "from_cache": from_cache,
                "size": cached_size,
                "slen": agent_state_len(task),
                "sub_pid_hit": sub_pid_hit,
                "files": files_res,
                "history": hist_res,
            }

        eff_workers = min(max_workers, total_trajs)
        if eff_workers <= 1:
            traj_results = [_fetch_one_trajectory(eid) for eid in ordered_eids]
        else:
            with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                traj_results = list(pool.map(_fetch_one_trajectory, ordered_eids))

        for idx, res in enumerate(traj_results, 1):
            eid = res["eid"]
            if res.get("tcode") is not None or res.get("task_err") is not None:
                traj_status[eid] = res["tcode"]
            if res.get("task_err") is not None:
                tcode_raw, terr = res["task_err"]
                note_err("get_task", eid, tcode_raw, terr, history=False)
                continue
            if res.get("foreign"):
                foreign_ids.append(eid)
                continue
            sub_pid_hit = res.get("sub_pid_hit")
            if sub_pid_hit is not None:
                if eid != session_id and eid not in sub_project_task_ids:
                    sub_project_task_ids.append(eid)
                if sub_pid_hit not in sub_project_ids:
                    sub_project_ids.append(sub_pid_hit)
            rel = f"trajectories/{eid}.json"
            cached_size = res["size"]
            byte_sizes[rel] = cached_size
            rel_paths.append(rel)
            if res["from_cache"]:
                n_traj_cache_hits += 1
            n_traj_ok += 1
            if callable(progress_cb):
                src = "cached" if res["from_cache"] else "fetched"
                progress_cb(
                    f"kosmos harvest trajectory {idx}/{total_trajs} id={eid} "
                    f"source={src} bytes={cached_size}"
                )
            if res["slen"] is not None:
                state_lens[eid] = res["slen"]
            frel = f"files/{eid}.json"
            fres = res["files"]
            if fres["code"] is not None or not fres["ok"]:
                status_codes.setdefault("files", {})[eid] = fres["code"] or None
            if not fres["ok"]:
                note_err("list_files", eid, fres["code"], fres["err"])
            else:
                byte_sizes[frel] = fres["size"]
                rel_paths.append(frel)
                n_files += 1
                prefixes.extend(fres["prefixes"])
            hres = res["history"]
            if hres is not None:
                hrel = f"trajectories/{eid}.history.json"
                if not hres.get("cached"):
                    status_codes.setdefault("trajectories_history", {})[eid] = hres["code"] or None
                if not hres["ok"]:
                    note_err("get_task", eid, hres["code"], hres["err"], history=True)
                else:
                    byte_sizes[hrel] = hres["size"]
                    rel_paths.append(hrel)
                    n_history += 1
                    if hres["slen"] is not None:
                        state_lens[f"{eid}#history"] = hres["slen"]

    child_ids = [
        eid for eid in exec_child_ids
        if eid not in foreign_ids and (not get_only or eid in seen_ids)
    ]
    union_ids = [eid for eid in seen_ids if eid != session_id and eid not in foreign_ids]
    status_codes["trajectories"] = traj_status

    n_project_files = 0
    n_project_bodies = 0
    n_project_signed_url_downloads = 0
    n_project_signed_url_cache_hits = 0
    undownloaded_entries: list[dict[str, Any]] = []
    if project_id and not get_only:
        scode, srows, serrs = _page_project_search(client, project_id)
        status_codes["project_search"] = scode or None
        errors.extend(serrs)
        if not serrs:
            record("files/project_search.json", strip_entry_bodies(srows))
            n_project_files = len(srows)
            prefixes.extend(file_name_prefixes(srows))
            getter = getattr(client, "get_data_storage_entry", None)
            non_inlined: list[_SignedUrlCandidate] = []
            wanted_entry_names = (
                {str(n) for n in signed_url_names}
                if (harvest_mode == "slim" and signed_url_names is not None)
                else None
            )
            entry_ids_to_fetch: list[str] = []
            for srow in srows:
                eid = _search_entry_id(srow)
                if not eid:
                    continue
                if wanted_entry_names is not None:
                    sname = _search_entry_name(srow)
                    if sname not in wanted_entry_names:
                        continue
                entry_ids_to_fetch.append(eid)

            def _fetch_one_entry(eid: str) -> tuple[str, int, Any, str | None]:
                ecode, entry, eerr = _call_with_retry(
                    "get_data_storage_entry",
                    getter,
                    uuid_or_str(eid),
                    backoff_s=retry_backoff_s,
                )
                return eid, ecode, entry, eerr

            if entry_ids_to_fetch:
                eff_entry_workers = min(max_workers, len(entry_ids_to_fetch))
                if eff_entry_workers <= 1:
                    entry_results = [_fetch_one_entry(eid) for eid in entry_ids_to_fetch]
                else:
                    with ThreadPoolExecutor(max_workers=eff_entry_workers) as pool:
                        entry_results = list(pool.map(_fetch_one_entry, entry_ids_to_fetch))
            else:
                entry_results = []

            for eid, ecode, entry, eerr in entry_results:
                status_codes.setdefault("project_entries", {})[eid] = ecode or None
                if eerr:
                    note_err("get_data_storage_entry", eid, ecode, eerr)
                    continue
                entry_rel = f"files/project_entries/{eid}.json"
                content_rel = f"files/project_entries/{eid}.content"
                prior_fp = _read_prior_entry_fingerprint(dest / entry_rel)
                new_fp = _entry_revision_fingerprint(entry)
                if prior_fp is None or new_fp is None or prior_fp != new_fp:
                    (dest / content_rel).unlink(missing_ok=True)
                record(entry_rel, entry)
                n_project_bodies += 1
                if not _entry_has_inline_content(entry) and not _entry_is_collection(entry):
                    entry_name = _entry_name(entry) or None
                    signed_url = _entry_signed_url(entry)
                    non_inlined.append((eid, entry, entry_name, signed_url, prior_fp, new_fp))

            total_signed_bytes = 0
            selected_signed = _select_signed_url_candidates(
                non_inlined,
                signed_url_names=signed_url_names,
                all_signed_url_revisions=all_signed_url_revisions,
            )

            # Pre-download uncached signed_url targets concurrently (bounded) when safe,
            # then enforce cumulative max_total_signed_url_bytes in deterministic order.
            prefetched_downloads: dict[str, tuple[int, int, str | None, str | None]] = {}
            if (
                max_workers > 1
                and len(selected_signed) > 1
                and (max_total_signed_url_bytes is None or max_total_signed_url_bytes > 0)
            ):
                to_download: list[tuple[str, str, Path]] = []
                for eid, _entry, _ename, signed_url, prior_fp, new_fp in selected_signed:
                    if not signed_url:
                        continue
                    cpath = dest / f"files/project_entries/{eid}.content"
                    if prior_fp is not None and prior_fp == new_fp and cpath.is_file():
                        continue
                    to_download.append((eid, signed_url, cpath))
                if len(to_download) > 1:
                    if max_signed_url_bytes is not None and max_total_signed_url_bytes is not None:
                        per_dl_cap: int | None = min(
                            max_signed_url_bytes, max_total_signed_url_bytes
                        )
                    elif max_signed_url_bytes is not None:
                        per_dl_cap = max_signed_url_bytes
                    else:
                        per_dl_cap = max_total_signed_url_bytes

                    def _dl_one(
                        item: tuple[str, str, Path],
                    ) -> tuple[str, tuple[int, int, str | None, str | None]]:
                        dl_eid, dl_url, dl_path = item
                        attempt = 0
                        while True:
                            res = _download_signed_url(
                                dl_url,
                                dl_path,
                                max_bytes=per_dl_cap,
                                opener=signed_url_opener,
                            )
                            if (
                                res[2] is None
                                or res[0] not in _RETRYABLE_HTTP_STATUSES
                                or attempt >= DEFAULT_HARVEST_RETRY_ATTEMPTS
                            ):
                                return dl_eid, res
                            if retry_backoff_s > 0:
                                time.sleep(retry_backoff_s * (2**attempt))
                            attempt += 1

                    with ThreadPoolExecutor(
                        max_workers=min(max_workers, len(to_download))
                    ) as pool:
                        for dl_eid, dl_res in pool.map(_dl_one, to_download):
                            prefetched_downloads[dl_eid] = dl_res

            for eid, entry, entry_name, signed_url, prior_fp, new_fp in selected_signed:
                content_rel = f"files/project_entries/{eid}.content"
                content_path = dest / content_rel
                if signed_url:
                    if (
                        prior_fp is not None
                        and prior_fp == new_fp
                        and content_path.is_file()
                    ):
                        try:
                            cached_size = content_path.stat().st_size
                        except OSError:
                            cached_size = 0
                        fits_obj = (
                            max_signed_url_bytes is None
                            or (max_signed_url_bytes > 0 and cached_size <= max_signed_url_bytes)
                        )
                        fits_total = (
                            max_total_signed_url_bytes is None
                            or (
                                max_total_signed_url_bytes > 0
                                and total_signed_bytes + cached_size <= max_total_signed_url_bytes
                            )
                        )
                        if cached_size > 0 and fits_obj and fits_total:
                            byte_sizes[content_rel] = cached_size
                            rel_paths.append(content_rel)
                            total_signed_bytes += cached_size
                            n_project_signed_url_cache_hits += 1
                            continue

                    if max_total_signed_url_bytes is not None:
                        if max_total_signed_url_bytes <= 0:
                            content_path.unlink(missing_ok=True)
                            note_err(
                                "download_data_storage_signed_url",
                                eid,
                                0,
                                "signed_url download skipped (max_total_signed_url_bytes <= 0)",
                                name=entry_name,
                                reason="skipped",
                            )
                            undownloaded_entries.append(
                                {"id": eid, "name": entry_name, "reason": "skipped"}
                            )
                            continue
                        remaining_total = max_total_signed_url_bytes - total_signed_bytes
                        if remaining_total <= 0:
                            content_path.unlink(missing_ok=True)
                            note_err(
                                "download_data_storage_signed_url",
                                eid,
                                0,
                                f"signed_url total download cap exceeded "
                                f"({max_total_signed_url_bytes})",
                                name=entry_name,
                                reason="total_size_cap_exceeded",
                            )
                            undownloaded_entries.append(
                                {"id": eid, "name": entry_name, "reason": "total_size_cap_exceeded"}
                            )
                            continue
                        if max_signed_url_bytes is None:
                            effective_max: int | None = remaining_total
                            total_bound_tighter = True
                        else:
                            effective_max = min(max_signed_url_bytes, remaining_total)
                            total_bound_tighter = remaining_total < max_signed_url_bytes
                    else:
                        effective_max = max_signed_url_bytes
                        total_bound_tighter = False

                    if eid in prefetched_downloads:
                        dl_code, dl_bytes, dl_err, dl_reason = prefetched_downloads[eid]
                        if (
                            dl_err is None
                            and effective_max is not None
                            and dl_bytes > effective_max
                        ):
                            dl_err = (
                                f"signed_url body exceeds remaining max_total_signed_url_bytes "
                                f"({max_total_signed_url_bytes})"
                                if total_bound_tighter
                                else (
                                    f"signed_url body exceeds max_signed_url_bytes "
                                    f"({effective_max})"
                                )
                            )
                            dl_reason = (
                                "total_size_cap_exceeded"
                                if total_bound_tighter
                                else "size_cap_exceeded"
                            )
                    else:
                        dl_code, dl_bytes, dl_err, dl_reason = _download_signed_url(
                            signed_url,
                            content_path,
                            max_bytes=effective_max,
                            opener=signed_url_opener,
                        )
                    status_codes.setdefault("project_entry_downloads", {})[eid] = dl_code or None
                    if dl_err:
                        if dl_reason == "size_cap_exceeded" and total_bound_tighter:
                            dl_reason = "total_size_cap_exceeded"
                            dl_err = (
                                f"signed_url body exceeds remaining max_total_signed_url_bytes "
                                f"({max_total_signed_url_bytes})"
                            )
                        content_path.unlink(missing_ok=True)
                        note_err(
                            "download_data_storage_signed_url",
                            eid,
                            dl_code,
                            dl_err,
                            name=entry_name,
                            reason=dl_reason,
                        )
                        undownloaded_entries.append(
                            {"id": eid, "name": entry_name, "reason": dl_reason}
                        )
                    else:
                        byte_sizes[content_rel] = dl_bytes
                        rel_paths.append(content_rel)
                        total_signed_bytes += dl_bytes
                        n_project_signed_url_downloads += 1
                elif _entry_content_is_null(entry):
                    note_err(
                        "download_data_storage_signed_url",
                        eid,
                        0,
                        "data storage entry has content: null and no signed_url",
                        name=entry_name,
                        reason="missing_signed_url",
                    )
                    undownloaded_entries.append(
                        {"id": eid, "name": entry_name, "reason": "missing_signed_url"}
                    )

    usd_parent = _field(usage, "cost_usd")
    usd_child = _field(usage, "subagent_cost_usd")
    this_project = [
        eid
        for eid in project_task_ids
        if eid and eid != session_id and eid not in foreign_ids
    ]
    discovered_child_sessions: list[str] = list(child_session_ids)
    seen_child_sessions: set[str] = {
        nid
        for raw in (session_id, *foreign_ids, *discovered_child_sessions)
        if (nid := _norm_session_id(raw))
    }
    if project_id:
        scode_sess, srows_sess, serrs_sess = list_project_sessions(client, project_id)
        if scode_sess:
            status_codes["list_sessions"] = scode_sess
        errors.extend(serrs_sess)
        if scode_sess and not serrs_sess:
            record("project_sessions.json", srows_sess)
        for srow in srows_sess:
            csid = _norm_session_id(_row_session_id(srow))
            if not csid or csid in seen_child_sessions:
                continue
            if csid in excluded_session_ids:
                excluded_child_session_reasons[csid] = "excluded_session_id"
                continue
            seen_child_sessions.add(csid)
            discovered_child_sessions.append(csid)

    all_exclude_ids = excluded_session_ids | {
        nid for raw in foreign_ids if (nid := _norm_session_id(raw))
    }

    def _consider_candidate_child_session(raw_csid: Any) -> None:
        csid = _norm_session_id(raw_csid)
        if not csid or csid in seen_child_sessions:
            return
        if csid in verified_child_cache:
            ver = verified_child_cache[csid]
        else:
            ver = verify_child_session_scope(
                client,
                csid,
                project_id=project_id,
                parent_session_id=session_id,
                allowed_sub_project_ids=sub_project_ids,
                exclude_ids=all_exclude_ids,
                exclude_project_ids=excluded_proj_ids,
                parent_created_at=parent_created_at,
                explicit_handle=csid in explicit_handle_set,
            )
            verified_child_cache[csid] = ver
            if ver["status_code"] is not None or ver["error"]:
                status_codes.setdefault("child_sessions", {})[csid] = ver["status_code"]
            if ver["error"]:
                note_err(
                    "get_session",
                    csid,
                    ver["status_code"] or 0,
                    ver["error"],
                    scope="child_session",
                )
        if not ver["allowed"]:
            excluded_child_session_reasons[csid] = ver["reason"]
            return
        if ver["session"] is not None and f"child_sessions/{csid}.json" not in byte_sizes:
            record(f"child_sessions/{csid}.json", ver["session"])
        sub_pid = ver["sub_project_id"]
        if sub_pid and sub_pid != str(project_id) and sub_pid not in sub_project_ids:
            sub_project_ids.append(sub_pid)
        seen_child_sessions.add(csid)
        discovered_child_sessions.append(csid)

    for csid in extract_linked_child_session_ids(
        conv,
        parent_session_id=session_id,
        project_id=project_id,
        exclude_ids=all_exclude_ids,
    ):
        _consider_candidate_child_session(csid)
    for raw_csid in linked_child_session_ids or ():
        _consider_candidate_child_session(raw_csid)

    verified_child_set = set(discovered_child_sessions)
    fetched_child_usages: dict[str, Any] = {
        k: v
        for k, v in (child_session_usages or {}).items()
        if (nk := _norm_session_id(k)) and nk in verified_child_set and v is not None
    }
    fetched_child_usages.update(harvested_child_usages)
    child_usage_errors: dict[str, str] = {}
    child_usage_status: dict[str, int | None] = {}
    for csid in discovered_child_sessions:
        if csid in fetched_child_usages and fetched_child_usages[csid] is not None:
            continue
        ccode, cusage, cerr = _call(
            "get_job_event_usage",
            usage_fn,
            uuid_or_str(csid),
            execution_type_arg(SESSION_USAGE_TYPE),
        )
        child_usage_status[csid] = ccode or None
        if cerr:
            note_err("get_job_event_usage", csid, ccode, cerr, execution_type=SESSION_USAGE_TYPE)
            child_usage_errors[csid] = cerr
        else:
            fetched_child_usages[csid] = cusage
            record(f"child_sessions/{csid}.usage.json", cusage)
    if child_usage_status:
        status_codes["child_session_usage"] = child_usage_status

    sub_project_children = [
        eid
        for eid in sub_project_task_ids
        if eid and eid != session_id and eid not in foreign_ids
    ]
    spend = posted_session_and_project_usd(
        usage,
        session_id=session_id,
        project_child_ids=this_project,
        sub_project_child_ids=sub_project_children,
        child_session_ids=discovered_child_sessions,
        child_session_usages=fetched_child_usages,
        child_session_errors=child_usage_errors,
        child_session_scope_rejections=excluded_child_session_reasons,
    )
    excluded_child_session_reasons = {
        cid: reason for cid, reason in excluded_child_session_reasons.items()
        if reason not in UNRESOLVED_CHILD_SCOPE_REASONS
    }
    msgs = _messages(conv)
    seen_pref: set[str] = set()
    pref_out: list[str] = []
    for p in prefixes:
        if p not in seen_pref:
            seen_pref.add(p)
            pref_out.append(p)

    stop_outcomes = summarize_stop_attempts(cancel_attempts or [])
    cancel_block = {
        "attempts": cancel_attempts or [],
        "n_attempts": len(cancel_attempts or []),
        "observed_stop": any(_attempt_looks_stopped(a) for a in (cancel_attempts or [])),
        "parent_interrupt": stop_outcomes["parent_interrupt"],
        "worker_cancellations": stop_outcomes["worker_cancellations"],
        "note": (
            "Parent stop is POST /v0.1/chat/{session_id}/interrupt; parent termination is "
            "not independently verifiable via Edison public APIs and does not stop workers. "
            "Worker cancellation is a separate POST /v0.1/trajectories/{id}/cancel for "
            "this-project workers, checked per worker via get_task. Session-id cancel_task "
            "404s and is not used. observed_stop denotes a worker trajectory reported as "
            "cancelled or interrupted; it does not confirm parent session termination."
        ),
    }

    hc_extra = (extra_manifest or {}).get("handoff_continuation")
    hc_dispatches = (
        hc_extra.get("dispatches")
        if isinstance(hc_extra, Mapping) and isinstance(hc_extra.get("dispatches"), list)
        else None
    )
    turn_spend = summarize_turn_spend(
        hc_dispatches,
        spend,
        final_tokens=spend["tokens"],
    )

    manifest = {
        "capture_schema": CAPTURE_SCHEMA,
        "kestrel_version": __version__,
        "run_id": run_id,
        "session_id": session_id,
        "project_id": project_id,
        "persona_id": persona_id,
        "job_name": job_name,
        "status_codes": status_codes,
        "get_only": get_only,
        "harvest_mode": harvest_mode,
        "n_messages": len(msgs),
        "n_executions": len(exec_rows),
        "n_trajectories_fetched": n_traj_ok,
        "n_trajectories_cache_hits": n_traj_cache_hits,
        "n_trajectories_history": n_history,
        "n_files": n_files,
        "n_project_search_hits": n_project_files,
        "n_project_entry_bodies": n_project_bodies,
        "n_project_signed_url_downloads": n_project_signed_url_downloads,
        "n_project_signed_url_cache_hits": n_project_signed_url_cache_hits,
        "undownloaded_project_entries": undownloaded_entries,
        "n_child_execution_ids": len(child_ids),
        "child_execution_ids": child_ids,
        "child_session_ids": child_session_ids,
        "sub_project_ids": sub_project_ids,
        "sub_project_task_ids": sub_project_task_ids,
        "foreign_execution_ids": foreign_ids,
        "union_task_ids": union_ids,
        "project_task_ids": project_task_ids,
        "linked_child_session_ids": discovered_child_sessions,
        "n_linked_child_sessions": len(discovered_child_sessions),
        "excluded_child_session_ids": sorted(excluded_child_session_reasons),
        "child_session_scope_rejections": dict(sorted(excluded_child_session_reasons.items())),
        "history_sample_ids": sorted(history_ids),
        "agent_state_lens": state_lens,
        "cancel": cancel_block,
        "cost_usd": {
            "requested": usd_parent,
            "subagent": usd_child,
            "subagent_scope": "persona_tree_remainder_not_this_session",
            "session_and_this_project": spend["posted_total_usd"],
            "this_project_trajectories": spend["posted_project_trajectories_usd"],
            "this_project_child_sessions": spend["posted_child_sessions_usd"],
            "this_project_children": spend["posted_project_children_usd"],
            "unposted_child_session_ids": spend["unposted_child_session_ids"],
            "unresolved_child_session_lookups": spend["unresolved_child_session_lookups"],
            "child_sessions_usage_complete": spend["child_sessions_usage_complete"],
            "sub_project_children": spend["posted_sub_project_children_usd"],
            "child_sessions": spend["posted_child_sessions_usd"],
            "attributed_child_ids": spend["attributed_child_ids"],
            "unposted_child_ids": spend["unposted_child_ids"],
            "child_usage_status": spend["child_usage_status"],
            "tokens": spend["tokens"],
            "by_model": spend["by_model"],
            "posted_usd_is_lower_bound": True,
            "kind": "provider_observed",
            "executions_scope": "raw_provider_usage_tree",
            "executions": [
                {
                    "execution_id": r.get("execution_id"),
                    "cost_usd": r.get("cost_usd"),
                    "agent": r.get("agent"),
                }
                for r in exec_rows
            ],
        },
        "turn_spend": turn_spend,
        "tool_name_counts": tool_name_counts(conv),
        "file_name_prefixes": pref_out,
        "byte_sizes": byte_sizes,
        "paths": [*rel_paths, "manifest.json"],
        "errors": errors,
        "notes": (
            "Raw Edison GET dump. Field names are the platform's. subagent_* is the "
            "persona/project tree remainder, not this session, and is not AUT cost. "
            "session_and_this_project is unique execution_id USD for this Aries session "
            "plus get_tasks(project_id) children. cost_usd is provider_observed, not an "
            "invoice. Cached/reasoning absent. get_tasks(project_id=) is this project "
            "only, not org-wide. get_task default is last-state (history=False)."
        ),
    }
    if extra_manifest:
        for key, val in extra_manifest.items():
            if key not in manifest:
                manifest[key] = val
    write_json(dest / "manifest.json", manifest)
    byte_sizes["manifest.json"] = (dest / "manifest.json").stat().st_size
    manifest["byte_sizes"] = byte_sizes
    write_json(dest / "manifest.json", manifest)
    return manifest
