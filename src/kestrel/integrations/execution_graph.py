"""Offline, evidence-preserving index of a harvested Kosmos session."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from kestrel.usage.spans import iter_execution_rows

_UUID = re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b")


def build_execution_graph(
    log_dir: str | Path, *, max_file_bytes: int | None = None
) -> dict[str, Any]:
    """Build a redacted graph from one complete-log directory without network access.

    Source paths are relative to log_dir; fragments are JSON pointers or JSONL line numbers.
    """
    root = Path(log_dir).resolve()
    if not root.is_dir():
        raise FileNotFoundError(root)
    nodes: dict[tuple[str, str], dict[str, Any]] = {}
    edges: list[dict[str, str]] = []
    costs: dict[str, list[float | None]] = {}

    def read(path: str) -> str | None:
        p = root / path
        if p.resolve() != p or not p.is_file():
            return None
        with p.open("rb") as f:
            data = f.read() if max_file_bytes is None else f.read(max_file_bytes + 1)
        return (
            data.decode("utf-8") if max_file_bytes is None or len(data) <= max_file_bytes else None
        )

    def load(path: str) -> Any:
        text = read(path)
        return json.loads(text) if text else None

    def node(kind: str, ident: Any, source: str) -> dict[str, Any] | None:
        if not isinstance(ident, str) or not ident.strip():
            return None
        key = (kind, ident)
        n = nodes.setdefault(key, {"type": kind, "id": ident, "sources": []})
        if source not in n["sources"]:
            n["sources"].append(source)
        return n

    def edge(sk: str, sid: str, tk: str, tid: str, kind: str, source: str) -> None:
        node(sk, sid, source)
        node(tk, tid, source)
        e = {"from": f"{sk}:{sid}", "to": f"{tk}:{tid}", "type": kind, "source": source}
        if e not in edges:
            edges.append(e)

    manifest = load("manifest.json") or {}
    usage = load("usage_session.json") or {}
    conv = load("conversation.json") or {}
    sid = manifest.get("session_id") or conv.get("session_id") or usage.get("execution_id")
    pid = manifest.get("project_id")
    if isinstance(sid, str):
        node(
            "session",
            sid,
            "manifest.json#/session_id"
            if manifest.get("session_id")
            else "conversation.json#/session_id"
            if conv.get("session_id")
            else "usage_session.json#/execution_id",
        )
    if isinstance(pid, str):
        node("project", pid, "manifest.json#/project_id")
        if isinstance(sid, str):
            edge("project", pid, "session", sid, "project_session", "manifest.json")

    persona = manifest.get("persona_id")
    if node("persona", persona, "manifest.json#/persona_id") and isinstance(pid, str):
        edge("persona", persona, "project", pid, "recorded_persona_project", "manifest.json")
    foreign = set(x for x in manifest.get("foreign_execution_ids", []) if isinstance(x, str))
    usage_status = (manifest.get("status_codes") or {}).get("usage_session")
    rows = (
        (usage.get("executions") or [])
        if (usage_status in (None, 200) and usage.get("execution_id") in (None, sid))
        else []
    )
    session_ids = {
        row["execution_id"]
        for row in iter_execution_rows(rows)
        if str(row.get("execution_type") or "").lower() == "session"
    }

    def execution_kind(eid: str) -> str:
        return "session" if eid == sid or eid in session_ids else "trajectory"

    for i, raw in enumerate(rows):
        parsed = iter_execution_rows([raw])
        if not parsed:
            continue
        row = parsed[0]
        eid = row["execution_id"]
        if eid in foreign:
            continue
        kind = execution_kind(eid)
        src = f"usage_session.json#/executions/{i}"
        node(kind, eid, src)
        if isinstance(sid, str) and eid != sid:
            edge("session", sid, kind, eid, "usage_membership", src)
        value = row.get("cost_usd")
        costs.setdefault(eid, []).append(float(value) if value is not None else None)

    tasks = load("project_tasks.json") or []
    if isinstance(tasks, list):
        for i, task in enumerate(tasks):
            if not isinstance(task, dict):
                continue
            eid = task.get("id") or task.get("task_id") or task.get("trajectory_id")
            if isinstance(eid, str) and eid not in foreign and eid != sid:
                src = f"project_tasks.json#/{i}"
                node(execution_kind(eid), eid, src)
                if isinstance(pid, str):
                    edge("project", pid, execution_kind(eid), eid, "project_task", src)

    trajectory_dir = root / "trajectories"
    for path in sorted(trajectory_dir.glob("*.json")) if not trajectory_dir.is_symlink() else []:
        if path.name.endswith(".history.json") or path.stem in foreign or path.stem == sid:
            continue
        task = load(f"trajectories/{path.name}")
        if not isinstance(task, dict):
            continue
        eid = path.stem
        src = f"trajectories/{path.name}"
        project = task.get("project_id")
        if isinstance(pid, str) and isinstance(project, str) and project != pid:
            continue
        kind = execution_kind(eid)
        node(kind, eid, src)
        if isinstance(project, str):
            edge("project", project, kind, eid, "project_task", src + "#/project_id")
        for field in ("parent_id", "parent_trajectory_id", "session_id"):
            parent = task.get(field)
            if isinstance(parent, str) and parent != eid and parent not in foreign:
                pk = "session" if field == "session_id" else execution_kind(parent)
                edge(pk, parent, kind, eid, "task_parent", src + f"#/{field}")

    spans = read("spans.jsonl")
    if spans:
        for i, line in enumerate(spans.splitlines(), 1):
            if not line.strip():
                continue
            span = json.loads(line)
            eid = span.get("execution_id")
            if not isinstance(eid, str) or eid in foreign:
                continue
            src = f"spans.jsonl#L{i}"
            node(execution_kind(eid), eid, src)
            parent = span.get("parent_id")
            if isinstance(parent, str) and parent != eid and parent not in foreign and eid != sid:
                # Kosmos also emits these from usage membership and pending-role heuristics.
                edge(
                    execution_kind(parent),
                    parent,
                    execution_kind(eid),
                    eid,
                    "span_parent_assertion",
                    src + "/parent_id",
                )

    if isinstance(sid, str):
        calls_by_id: dict[str, list[str]] = {}
        responses: list[tuple[str, str, str]] = []
        for i, msg in enumerate(conv.get("messages") or []):
            if not isinstance(msg, dict):
                continue
            src = f"conversation.json#/messages/{i}"
            message_id = str(i)
            edge("session", sid, "message", message_id, "recorded_message", src)
            role = msg.get("role")
            message_node = nodes[("message", message_id)]
            if role in ("system", "developer", "user", "assistant", "tool"):
                message_node["role"] = role
            if isinstance(msg.get("message_id"), str):
                message_node["provider_id"] = msg["message_id"]
            call_id = msg.get("tool_call_id")
            if role == "tool" and isinstance(call_id, str) and call_id:
                responses.append((message_id, call_id, src + "/tool_call_id"))
            if msg.get("role") == "tool" and msg.get("name") == "run_cell":
                for eid in sorted(set(_UUID.findall(str(msg.get("content") or ""))) - foreign):
                    edge(
                        "session",
                        sid,
                        execution_kind(eid),
                        eid,
                        "notebook_output_mention",
                        src + "/content",
                    )
            for j, call in enumerate(msg.get("tool_calls") or []):
                if not isinstance(call, dict):
                    continue
                call_src = src + f"/tool_calls/{j}"
                call_key = f"{i}.{j}"
                edge("message", message_id, "tool_call", call_key, "recorded_tool_call", call_src)
                call_id = call.get("id")
                if isinstance(call_id, str) and call_id:
                    calls_by_id.setdefault(call_id, []).append(call_key)
                    nodes[("tool_call", call_key)]["provider_id"] = call_id
                fn = call.get("function") if isinstance(call.get("function"), dict) else {}
                name = call.get("name") or fn.get("name")
                if isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,96}", name):
                    nodes[("tool_call", f"{i}.{j}")]["tool_name"] = name
                if name != "wait_for_subagents":
                    continue
                args = call.get("arguments", fn.get("arguments"))
                for eid in sorted(set(_UUID.findall(json.dumps(args))) - foreign):
                    edge(
                        "session",
                        sid,
                        execution_kind(eid),
                        eid,
                        "wait_reference",
                        src + f"/tool_calls/{j}",
                    )

        for message_id, call_id, source in responses:
            matches = calls_by_id.get(call_id, [])
            if len(matches) == 1:
                edge("tool_call", matches[0], "message", message_id, "tool_response", source)

    for (kind, eid), n in nodes.items():
        if kind not in {"session", "trajectory"}:
            continue
        values = costs.get(eid, [])
        known = {v for v in values if v is not None}
        n["cost_usd"] = next(iter(known)) if len(known) == 1 else None
        n["usage_conflict"] = len(known) > 1
    trajectories = [n for n in nodes.values() if n["type"] == "trajectory"]
    contextual = {
        "task_parent",
        "span_parent_assertion",
        "notebook_output_mention",
        "wait_reference",
    }
    linked = {e["to"] for e in edges if e["type"] in contextual}
    parents: dict[str, set[str]] = {}
    for e in edges:
        if e["type"] in {"task_parent", "span_parent_assertion"}:
            parents.setdefault(e["to"], set()).add(e["from"])
    return {
        "schema_version": "kestrel.execution_graph/v1",
        "nodes": sorted(nodes.values(), key=lambda n: (n["type"], n["id"])),
        "edges": sorted(edges, key=lambda e: (e["from"], e["to"], e["type"], e["source"])),
        "coverage": {
            "trajectories": len(trajectories),
            "unlinked_trajectories": sum(
                f"trajectory:{n['id']}" not in linked for n in trajectories
            ),
            "ambiguous_trajectories": sum(len(p) > 1 for p in parents.values()),
            "missing_usage_trajectories": sum(n["cost_usd"] is None for n in trajectories),
            "usage_conflicts": sum(
                n["usage_conflict"] for n in nodes.values() if "usage_conflict" in n
            ),
        },
    }
