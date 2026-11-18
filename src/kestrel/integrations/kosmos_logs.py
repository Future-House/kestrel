"""Raw complete-log sink for a Kosmos/Aries chat session.

Writes whatever the Edison GET-family returns as JSON. Does not invent pipeline stages,
DTO pass labels, or traces. A 403/404 is recorded in ``manifest.json``; nothing is
synthesized from artifacts. Unit tests pass a fake client (no ``edison-client`` import).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from uuid import UUID

from kestrel.integrations.edison_usage import execution_type_arg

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
        return obj.model_dump(mode="json")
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
    path.write_text(text, encoding="utf-8")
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


def _executions(usage: Any) -> list[dict[str, Any]]:
    rows = []
    for ex in getattr(usage, "executions", None) or []:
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
    parent = getattr(usage, "cost_usd", None)
    child = getattr(usage, "subagent_cost_usd", None)
    if isinstance(parent, (int, float)) and parent != 0:
        return True
    if isinstance(child, (int, float)) and child != 0:
        return True
    rows = list(getattr(usage, "executions", None) or [])
    if len(rows) > 1:
        return True
    for ex in rows:
        usd = ex.get("cost_usd") if isinstance(ex, dict) else getattr(ex, "cost_usd", None)
        if isinstance(usd, (int, float)) and usd != 0:
            return True
    return False


def _messages(conv: Any) -> list[Any]:
    if conv is None:
        return []
    if isinstance(conv, dict):
        return list(conv.get("messages") or [])
    return list(getattr(conv, "messages", None) or [])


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


def _search_entry_id(row: Any) -> str | None:
    dumped = dump_jsonable(row)
    if not isinstance(dumped, dict):
        return None
    ds = dumped.get("data_storage")
    if isinstance(ds, dict):
        return as_id(ds.get("id") or ds.get("data_storage_id"))
    return as_id(dumped.get("id") or dumped.get("data_storage_id") or dumped.get("entry_id"))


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
) -> dict[str, Any]:
    """GET session/usage/conversation/tasks/files and write verbatim JSON under ``dest``.

    Child ``get_task`` defaults to last state (``history=False``, ``verbose=True``).
    ``history=True`` for every child is opt-in and must not be used on 346-heron trees.
    """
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

    conv_fn = getattr(client, "get_conversation", None)
    code, conv, err = _call("get_conversation", conv_fn, sid, limit=None)
    if err and "unexpected" in err.lower() and "limit" in err.lower():
        code, conv, err = _call("get_conversation", conv_fn, sid)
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
        if eid:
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
            if tid:
                project_task_ids.append(tid)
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

    child_ids = [eid for eid in exec_child_ids if eid not in foreign_ids]
    union_ids = [eid for eid in seen_ids if eid != session_id and eid not in foreign_ids]
    status_codes["trajectories"] = traj_status

    n_project_files = 0
    n_project_bodies = 0
    if project_id:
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

    usd_parent = getattr(usage, "cost_usd", None) if usage is not None else None
    usd_child = getattr(usage, "subagent_cost_usd", None) if usage is not None else None
    msgs = _messages(conv)
    seen_pref: set[str] = set()
    pref_out: list[str] = []
    for p in prefixes:
        if p not in seen_pref:
            seen_pref.add(p)
            pref_out.append(p)

    cancel_block = {
        "attempts": cancel_attempts or [],
        "n_attempts": len(cancel_attempts or []),
        "observed_stop": any(
            a.get("returned") is True or str(a.get("status_after") or "").lower() == "cancelled"
            for a in (cancel_attempts or [])
        ),
        "note": (
            "cancel_task is POST /v0.1/trajectories/{id}/cancel. Session-id cancel is "
            "expected to 404. Polling cannot abort an in-flight token stream. Do not "
            "treat a 200 POST as a confirmed provider stop unless status becomes cancelled."
        ),
    }

    manifest = {
        "run_id": run_id,
        "session_id": session_id,
        "project_id": project_id,
        "persona_id": persona_id,
        "job_name": job_name,
        "status_codes": status_codes,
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
            "kind": "provider_observed",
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
            "Raw Edison GET dump. Field names are the platform's. subagent_* / child "
            "execution_ids are the usage tree remainder, not proven descendants. "
            "cost_usd is provider_observed, not an invoice. Cached/reasoning absent. "
            "get_tasks(project_id=) is this project only, not org-wide. "
            "get_task default is last-state (history=False)."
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
