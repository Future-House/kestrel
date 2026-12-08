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
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from kestrel.integrations.edison_usage import execution_type_arg
from kestrel.usage.spans import unique_executions, unique_known_usd

_STATUS_RE = re.compile(r"\b([45]\d\d)\b")
_UUID_PATTERN = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_UUID_EXACT_RE = re.compile(rf"^{_UUID_PATTERN}$", re.IGNORECASE)
_CHAT_HANDLE_RE = re.compile(rf"\bchat:({_UUID_PATTERN})\b", re.IGNORECASE)
_SUBAGENT_PATH_RE = re.compile(rf"/subagents/({_UUID_PATTERN})\b", re.IGNORECASE)
_CHILD_SESSION_KEYS = frozenset(
    {
        "child_session_id",
        "worker_session_id",
        "subagent_session_id",
        "linked_session_id",
        "session_id",
    }
)
_CHILD_SESSION_KEY_TEXT_RE = re.compile(
    rf"""["'](?:child_session_id|worker_session_id|subagent_session_id|linked_session_id|session_id)["']\s*[:=]\s*["']({_UUID_PATTERN})["']""",
    re.IGNORECASE,
)

DEFAULT_KOSMOS_LOG_ROOT = Path("data/kosmos_logs")
SESSION_USAGE_TYPE = "session"
GET_TASKS_PAGE = 200
SEARCH_PAGE = 100
MAX_PAGES = 50
DEFAULT_MAX_SIGNED_URL_BYTES = 128 * 1024 * 1024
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


def _call(op: str, fn: Any, *args: Any, **kwargs: Any) -> tuple[int, Any, str | None]:
    if fn is None:
        return 0, None, f"{op} not implemented on client"
    try:
        return 200, fn(*args, **kwargs), None
    except Exception as exc:
        return http_status(exc) or 0, None, f"{type(exc).__name__}: {exc}"


def _field(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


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
) -> dict[str, Any]:
    """Count only the requested session, unique project/sub-project trajectories, and child sessions.

    Deduplicates strictly by ``execution_id`` across parent usage, project and sub-project
    trajectories, and linked child chat sessions. Missing or unposted child usage is tracked
    explicitly rather than assumed to be zero.
    """
    rows = dict(unique_executions(usage))
    direct_kids = {eid for eid in project_child_ids if eid and eid != session_id}
    sub_proj_kids = {eid for eid in sub_project_child_ids if eid and eid != session_id}

    ordered_child_sessions: list[str] = []
    seen_child_sess: set[str] = {session_id} if session_id else set()
    for raw_cid in child_session_ids or ():
        cid = as_id(raw_cid)
        if not cid or cid in seen_child_sess or cid in direct_kids or cid in sub_proj_kids:
            continue
        seen_child_sess.add(cid)
        ordered_child_sessions.append(cid)
    child_sess_kids = set(ordered_child_sessions)

    traj_kids = direct_kids | sub_proj_kids
    all_kids = traj_kids | child_sess_kids

    tokens_by_id: dict[str, tuple[int, int]] = {}
    for raw_row in _executions(usage):
        eid = raw_row.get("execution_id")
        if eid and eid not in tokens_by_id:
            tokens_by_id[eid] = (
                int(raw_row.get("input_token_count") or 0),
                int(raw_row.get("completion_token_count") or 0),
            )

    usages_by_id: dict[str, Any] = dict(child_session_usages or {})
    all_child_usage_payloads: list[Any] = list(child_usages or ())
    for cid, payload in usages_by_id.items():
        if payload is not None:
            all_child_usage_payloads.append(payload)

    for c_usage in all_child_usage_payloads:
        if c_usage is None:
            continue
        for raw_row in _executions(c_usage):
            eid = raw_row.get("execution_id")
            if eid and eid in all_kids and eid not in tokens_by_id:
                tokens_by_id[eid] = (
                    int(raw_row.get("input_token_count") or 0),
                    int(raw_row.get("completion_token_count") or 0),
                )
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
            c_in = int(_field(c_usage, "input_token_count") or 0)
            c_out = int(_field(c_usage, "completion_token_count") or 0)
            if c_req not in tokens_by_id or tokens_by_id[c_req] == (0, 0):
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
        else:
            unposted_child_session_ids.append(cid)

    unposted_child_ids: list[str] = []
    for eid in sorted(all_kids):
        if eid in child_sess_kids:
            if eid in unposted_child_session_ids:
                unposted_child_ids.append(eid)
            continue
        row = scoped_by_id.get(eid)
        if row is None or row.get("cost_usd") is None:
            unposted_child_ids.append(eid)

    errors_out = {
        cid: str(err)
        for cid, err in (child_session_errors or {}).items()
        if cid in child_sess_kids and err
    }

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
    child_usage_status = "unknown" if (not posted or unposted_child_ids) else "known"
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
        "attributed_child_ids": sorted(scoped_by_id),
        "unposted_child_ids": unposted_child_ids,
        "unposted_child_session_ids": unposted_child_session_ids,
        "child_sessions_usage_complete": len(unposted_child_session_ids) == 0,
        "child_session_usage_errors": errors_out,
        "child_usage_status": child_usage_status,
        "note": (
            "Posted USD is a lower bound on provider-observed cost. "
            "subagent_* is excluded; trajectories and linked child sessions are deduplicated "
            "by execution_id."
        ),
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


def _extract_session_ids_from_value(value: Any, out: list[str], seen: set[str]) -> None:
    """Extract linked child session IDs from structured tool-call args or tool outputs."""

    def add(raw: Any) -> None:
        cid = as_id(raw)
        if not cid:
            return
        norm = cid.lower() if _UUID_EXACT_RE.match(cid) else cid
        if norm not in seen:
            seen.add(norm)
            out.append(norm)

    def scan_text(text: str) -> None:
        for match in _CHAT_HANDLE_RE.findall(text):
            add(match)
        for match in _SUBAGENT_PATH_RE.findall(text):
            add(match)
        for match in _CHILD_SESSION_KEY_TEXT_RE.findall(text):
            add(match)

    def walk(obj: Any) -> None:
        if obj is None:
            return
        if isinstance(obj, str):
            scan_text(obj)
            stripped = obj.strip()
            if stripped.startswith(("{", "[")):
                try:
                    parsed = json.loads(stripped)
                except ValueError:
                    return
                walk(parsed)
            return
        if isinstance(obj, Mapping):
            for key, val in obj.items():
                key_s = str(key)
                if key_s in _CHILD_SESSION_KEYS and isinstance(val, str):
                    val_s = val.strip()
                    if val_s.lower().startswith("chat:"):
                        val_s = val_s[5:].strip()
                    if val_s:
                        add(val_s)
                elif key_s in {"handle", "worker_handle", "chat_handle"} and isinstance(val, str):
                    scan_text(val)
                else:
                    walk(val)
            return
        if isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item)

    walk(value)


def extract_linked_child_session_ids(
    conv: Any,
    *,
    parent_session_id: str | None = None,
    exclude_ids: Iterable[str] | None = None,
) -> list[str]:
    """Discover linked child chat session IDs from conversation tool-call payloads and results.

    Scans ``tool_calls`` arguments and tool-result message bodies for explicit ``chat:<uuid>``
    handles, ``/subagents/<uuid>`` workspace paths, and structured session-ID fields without
    duplicating IDs or returning the parent session ID.
    """
    excluded: set[str] = set()
    if parent_session_id:
        pid = as_id(parent_session_id)
        if pid:
            excluded.add(pid.lower() if _UUID_EXACT_RE.match(pid) else pid)
    for raw in exclude_ids or ():
        eid = as_id(raw)
        if eid:
            excluded.add(eid.lower() if _UUID_EXACT_RE.match(eid) else eid)

    found: list[str] = []
    seen: set[str] = set(excluded)
    for msg in _messages(conv):
        data = msg.model_dump() if hasattr(msg, "model_dump") else dict(msg)
        for item in data.get("tool_calls") or []:
            if not isinstance(item, Mapping):
                continue
            fn = item.get("function") if isinstance(item.get("function"), Mapping) else {}
            args = item.get("arguments")
            if args is None and isinstance(fn, Mapping):
                args = fn.get("arguments")
            if args is not None:
                _extract_session_ids_from_value(args, found, seen)
        if data.get("role") == "tool" or data.get("tool_call_id"):
            _extract_session_ids_from_value(data.get("content"), found, seen)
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


def project_entry_names(client: Any, project_id: str) -> set[str] | None:
    """Return visible names for one project, or None if discovery failed."""
    _, rows, errors = _page_project_search(client, project_id)
    return None if errors else set(file_name_prefixes(rows, n=256))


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
    max_signed_url_bytes: int | None = DEFAULT_MAX_SIGNED_URL_BYTES,
    signed_url_opener: Any = None,
) -> dict[str, Any]:
    """GET session/usage/conversation/tasks/files and write verbatim JSON under ``dest``.

    Child ``get_task`` defaults to last state (``history=False``, ``verbose=True``).
    ``history=True`` for every child is opt-in and must not be used on 346-heron trees.
    ``get_only`` requires a project and omits the POST-backed project storage search
    and trajectory lookups for IDs not returned by the project task list.
    """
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
    for row in exec_rows:
        eid = row.get("execution_id")
        if eid and not get_only:
            seen_ids[eid] = None

    project_task_ids: list[str] = []
    sub_project_ids: list[str] = []
    sub_project_task_ids: list[str] = []
    child_session_ids = extract_child_session_ids(
        conv, session_id=session_id, project_id=project_id
    )
    child_session_usages: dict[str, Any] = {}
    if child_session_ids:
        get_session_fn = getattr(client, "get_session", None)
        for cid in child_session_ids:
            csid = uuid_or_str(cid)
            if callable(get_session_fn):
                cscode, csess, cserr = _call("get_session", get_session_fn, csid)
                status_codes.setdefault("child_sessions", {})[cid] = cscode or None
                if cserr:
                    note_err("get_session", cid, cscode, cserr, scope="child_session")
                else:
                    record(f"child_sessions/{cid}.json", csess)
                    sub_pid = _session_project_id(csess)
                    if sub_pid and sub_pid != str(project_id) and sub_pid not in sub_project_ids:
                        sub_project_ids.append(sub_pid)
            if callable(usage_fn):
                cucode, cusage, cuerr = _call(
                    "get_job_event_usage", usage_fn, csid, execution_type_arg(execution_type)
                )
                status_codes.setdefault("child_session_usage", {})[cid] = cucode or None
                if cuerr:
                    note_err("get_job_event_usage", cid, cucode, cuerr, scope="child_session")
                else:
                    record(f"child_sessions/{cid}.usage.json", cusage)
                    child_session_usages[cid] = cusage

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
                if not get_only or tid != session_id:
                    seen_ids.setdefault(tid, None)
        for sub_pid in list(sub_project_ids):
            stcode, strows, sterrs = _page_get_tasks(client, sub_pid)
            status_codes.setdefault("sub_project_get_tasks", {})[sub_pid] = stcode or None
            errors.extend(sterrs)
            if not sterrs:
                record(f"sub_projects/{sub_pid}/tasks.json", strows)
            for strow in strows:
                tid = _row_task_id(strow)
                if tid and tid != session_id and _payload_project_id(strow) in (None, sub_pid):
                    if tid not in sub_project_task_ids:
                        sub_project_task_ids.append(tid)
                    seen_ids.setdefault(tid, None)
        disc_fn = getattr(client, "list_discoveries_for_project", None)
        dcode, discs, derr = _call("list_discoveries_for_project", disc_fn, uuid_or_str(project_id))
        status_codes["discoveries"] = dcode or None
        if derr:
            note_err("list_discoveries_for_project", project_id, dcode, derr)
        elif discs is not None:
            record("discoveries.json", discs)

    exec_child_ids = [
        row["execution_id"]
        for row in exec_rows
        if row.get("execution_id") and row["execution_id"] != session_id
    ]
    history_ids: set[str] = set()
    if history:
        history_ids = set(exec_child_ids)
    else:
        history_ids = select_history_sample(exec_rows, session_id, n=history_sample_n)

    traj_status: dict[str, int | None] = {}
    n_traj_ok = 0
    n_files = 0
    n_history = 0
    prefixes: list[str] = []
    foreign_ids: list[str] = []
    get_task = getattr(client, "get_task", None)
    for eid in seen_ids:
        tcode, task, terr = _call("get_task", get_task, eid, history=False, verbose=True)
        traj_status[eid] = tcode or None
        if terr:
            note_err("get_task", eid, tcode, terr, history=False)
            continue
        pid = _payload_project_id(task)
        if project_id and pid and pid != str(project_id):
            if pid in sub_project_ids or _task_references_project_subagents(task, project_id):
                if eid != session_id and eid not in sub_project_task_ids:
                    sub_project_task_ids.append(eid)
                if pid not in sub_project_ids:
                    sub_project_ids.append(pid)
            else:
                foreign_ids.append(eid)
                continue
        rel = f"trajectories/{eid}.json"
        record(rel, task)
        n_traj_ok += 1
        slen = agent_state_len(task)
        if slen is not None:
            state_lens[eid] = slen
        fcode, files, ferr, _bodies = _list_files(client, eid)
        status_codes.setdefault("files", {})[eid] = fcode or None
        if ferr:
            note_err("list_files", eid, fcode, ferr)
        else:
            frel = f"files/{eid}.json"
            record(frel, files)
            n_files += 1
            prefixes.extend(file_name_prefixes(files))
        if eid in history_ids:
            hcode, htask, herr = _call("get_task", get_task, eid, history=True, verbose=True)
            status_codes.setdefault("trajectories_history", {})[eid] = hcode or None
            if herr:
                note_err("get_task", eid, hcode, herr, history=True)
            else:
                record(f"trajectories/{eid}.history.json", htask)
                n_history += 1
                hslen = agent_state_len(htask)
                if hslen is not None:
                    state_lens[f"{eid}#history"] = hslen

    child_ids = [
        eid for eid in exec_child_ids
        if eid not in foreign_ids and (not get_only or eid in seen_ids)
    ]
    union_ids = [eid for eid in seen_ids if eid != session_id and eid not in foreign_ids]
    status_codes["trajectories"] = traj_status

    n_project_files = 0
    n_project_bodies = 0
    n_project_signed_url_downloads = 0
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
            for srow in srows:
                eid = _search_entry_id(srow)
                if not eid:
                    continue
                ecode, entry, eerr = _call("get_data_storage_entry", getter, uuid_or_str(eid))
                status_codes.setdefault("project_entries", {})[eid] = ecode or None
                if eerr:
                    note_err("get_data_storage_entry", eid, ecode, eerr)
                    continue
                record(f"files/project_entries/{eid}.json", entry)
                n_project_bodies += 1
                if not _entry_has_inline_content(entry) and not _entry_is_collection(entry):
                    entry_name = _entry_name(entry) or None
                    signed_url = _entry_signed_url(entry)
                    if signed_url:
                        content_rel = f"files/project_entries/{eid}.content"
                        dl_code, dl_bytes, dl_err, dl_reason = _download_signed_url(
                            signed_url,
                            dest / content_rel,
                            max_bytes=max_signed_url_bytes,
                            opener=signed_url_opener,
                        )
                        status_codes.setdefault("project_entry_downloads", {})[eid] = (
                            dl_code or None
                        )
                        if dl_err:
                            (dest / content_rel).unlink(missing_ok=True)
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
    seen_child_sessions: set[str] = {session_id, *foreign_ids, *discovered_child_sessions}
    if project_id:
        scode_sess, srows_sess, serrs_sess = list_project_sessions(client, project_id)
        if scode_sess:
            status_codes["list_sessions"] = scode_sess
        errors.extend(serrs_sess)
        if scode_sess and not serrs_sess:
            record("project_sessions.json", srows_sess)
        for srow in srows_sess:
            csid = _row_session_id(srow)
            if csid and csid not in seen_child_sessions:
                seen_child_sessions.add(csid)
                discovered_child_sessions.append(csid)
    for csid in extract_linked_child_session_ids(
        conv, parent_session_id=session_id, exclude_ids=foreign_ids
    ):
        if csid not in seen_child_sessions:
            seen_child_sessions.add(csid)
            discovered_child_sessions.append(csid)
    for raw_csid in linked_child_session_ids or ():
        csid = as_id(raw_csid)
        if csid and csid not in seen_child_sessions:
            seen_child_sessions.add(csid)
            discovered_child_sessions.append(csid)

    fetched_child_usages: dict[str, Any] = dict(child_session_usages or {})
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
    )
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

    manifest = {
        "run_id": run_id,
        "session_id": session_id,
        "project_id": project_id,
        "persona_id": persona_id,
        "job_name": job_name,
        "status_codes": status_codes,
        "get_only": get_only,
        "n_messages": len(msgs),
        "n_executions": len(exec_rows),
        "n_trajectories_fetched": n_traj_ok,
        "n_trajectories_history": n_history,
        "n_files": n_files,
        "n_project_search_hits": n_project_files,
        "n_project_entry_bodies": n_project_bodies,
        "n_project_signed_url_downloads": n_project_signed_url_downloads,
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
            "child_sessions_usage_complete": spend["child_sessions_usage_complete"],
            "sub_project_children": spend["posted_sub_project_children_usd"],
            "child_sessions": spend["posted_child_sessions_usd"],
            "attributed_child_ids": spend["attributed_child_ids"],
            "unposted_child_ids": spend["unposted_child_ids"],
            "child_usage_status": spend["child_usage_status"],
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
