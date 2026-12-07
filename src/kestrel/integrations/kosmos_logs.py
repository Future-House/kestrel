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
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from uuid import UUID

from kestrel.integrations.edison_usage import execution_type_arg
from kestrel.usage.spans import unique_executions, unique_known_usd

_STATUS_RE = re.compile(r"\b([45]\d\d)\b")

DEFAULT_KOSMOS_LOG_ROOT = Path("data/kosmos_logs")
SESSION_USAGE_TYPE = "session"
GET_TASKS_PAGE = 200
SEARCH_PAGE = 100
MAX_PAGES = 50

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


def posted_session_and_project_usd(
    usage: Any, *, session_id: str, project_child_ids: list[str] | set[str]
) -> dict[str, Any]:
    """Count only the requested session and unique, project-listed child executions."""
    rows = unique_executions(usage)
    kids = set(project_child_ids) - {session_id}
    scoped = [
        row for eid, row in rows.items()
        if eid in kids and (row.get("execution_type") or "").lower() != SESSION_USAGE_TYPE
    ]
    requested = as_id(_field(usage, "execution_id"))
    parent = _field(usage, "cost_usd") if requested in (None, session_id) else None
    if parent is None:
        parent = rows.get(session_id, {}).get("cost_usd")
    session_usd = float(parent) if parent is not None else None
    child_usd = unique_known_usd(scoped)
    # Persona-tree activity alone does not show that scoped spend has posted.
    posted = bool(session_usd or child_usd or (
        requested in (None, session_id)
        and any(_field(usage, f) for f in ("input_token_count", "completion_token_count"))
    ))
    total = (session_usd or 0.0) + child_usd if posted else None
    return {
        "usage_posted": posted,
        "posted_session_usd": session_usd if posted else None,
        "posted_project_children_usd": child_usd if posted else None,
        "posted_total_usd": total,
        "posted_usd_is_lower_bound": True,
        "current_spend": total,
        "note": "Posted USD is a lower bound on provider-observed cost. subagent_* is excluded.",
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

    usd_parent = _field(usage, "cost_usd")
    usd_child = _field(usage, "subagent_cost_usd")
    this_project = [
        eid
        for eid in project_task_ids
        if eid and eid != session_id and eid not in foreign_ids
    ]
    spend = posted_session_and_project_usd(
        usage, session_id=session_id, project_child_ids=this_project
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
        "n_child_execution_ids": len(child_ids),
        "child_execution_ids": child_ids,
        "foreign_execution_ids": foreign_ids,
        "union_task_ids": union_ids,
        "project_task_ids": project_task_ids,
        "history_sample_ids": sorted(history_ids),
        "agent_state_lens": state_lens,
        "cancel": cancel_block,
        "cost_usd": {
            "requested": usd_parent,
            "subagent": usd_child,
            "subagent_scope": "persona_tree_remainder_not_this_session",
            "session_and_this_project": spend["posted_total_usd"],
            "this_project_children": spend["posted_project_children_usd"],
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
