"""Allowlisted run review projection for evaluation and collected provider runs."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from kestrel.api.paths import UnsafePath, check_id
from kestrel.api.store import MAX_FILE_BYTES, NotFound, RunStore, SchemaDrift
from kestrel.api.usage import _Harvest, _mapping, _read, _snapshot
from kestrel.execution.batch import GROUPED_RUN_GLOB
from kestrel.integrations.execution_graph import build_execution_graph
from kestrel.integrations.kosmos_archive import SCHEMA as KOSMOS_RUN_SCHEMA
from kestrel.models.batch import BatchItem, BatchRun
from kestrel.models.results import AgentRunResult

_BUILTIN_UNITS = {
    "aut.wall_time_s": "s",
    "aut.input_tokens": "tokens",
    "aut.output_tokens": "tokens",
    "aut.token_subtotal": "tokens",
}
_ACTIVITY_CHARS = 4_000
_ROLES = {"system", "developer", "user", "assistant", "tool"}


def _clip(value: Any, limit: int = _ACTIVITY_CHARS) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(value)
    text = text.strip()
    if len(text) <= limit:
        return text
    return f"{text[:limit]}… ({len(text) - limit} more characters)"


def _activity_item(
    kind: str, text: str, *, role: str | None = None, name: str | None = None
) -> dict | None:
    if not text:
        return None
    item: dict[str, str] = {"kind": kind, "text": text}
    if role:
        item["role"] = role
    if name:
        item["name"] = name
    return item


def _task_activity(task: dict) -> list[dict]:
    items: list[dict] = []
    response = _mapping(task.get("response"))
    for kind, value, name in (
        ("answer", response.get("answer"), None),
        ("trace", response.get("code"), "code"),
        ("grade", task.get("detail"), None),
        ("note", task.get("incomplete_reason"), None),
    ):
        item = _activity_item(kind, _clip(value), name=name)
        if item:
            items.append(item)
    for call in response.get("tool_calls") or []:
        call = _mapping(call)
        item = _activity_item(
            "tool_call",
            _clip(call.get("arguments")),
            name=call.get("name") if isinstance(call.get("name"), str) else None,
        )
        if item:
            items.append(item)
    return items


def _message_activity(messages: list, index: int) -> list[dict]:
    if index < 0 or index >= len(messages) or not isinstance(messages[index], dict):
        return []
    msg = messages[index]
    role = msg.get("role") if msg.get("role") in _ROLES else None
    item = _activity_item("message", _clip(msg.get("content")), role=role)
    return [item] if item else []


def _tool_call_activity(messages: list, message_id: str) -> list[dict]:
    try:
        i_s, j_s = message_id.split(".", 1)
        i, j = int(i_s), int(j_s)
    except ValueError:
        return []
    if i < 0 or i >= len(messages) or not isinstance(messages[i], dict):
        return []
    calls = messages[i].get("tool_calls") or []
    if not isinstance(calls, list) or j < 0 or j >= len(calls) or not isinstance(calls[j], dict):
        return []
    call = calls[j]
    fn = call.get("function") if isinstance(call.get("function"), dict) else {}
    name = call.get("name") or fn.get("name")
    args = call.get("arguments", fn.get("arguments"))
    item = _activity_item("tool_call", _clip(args), name=name if isinstance(name, str) else None)
    return [item] if item else []


def _trajectory_activity(harvest: _Harvest, eid: str) -> list[dict]:
    task = _mapping(harvest.read("trajectories", f"{eid}.json"))
    items: list[dict] = []
    for key in ("status", "task_summary", "instruction", "error"):
        item = _activity_item("trace", _clip(task.get(key)), name=key)
        if item:
            items.append(item)
    return items


def _id(*parts: str) -> str:
    return json.dumps(parts, separators=(",", ":"))


def _attach_harvest(
    root: Path | None, trace: Any, *, check_project: bool = True
) -> tuple[_Harvest, dict] | None:
    trace = _mapping(trace)
    location = trace.get("kosmos_log_dir")
    if (
        root is None
        or trace.get("kind") != "kosmos_complete_log_index"
        or not isinstance(location, str)
    ):
        return None
    try:
        base = root if root.is_absolute() else root.absolute()
        candidate = Path(location)
        path = candidate.absolute() if candidate.is_absolute() else (base / candidate).absolute()
        harvest_root = root if candidate.is_absolute() else base
        if not path.is_relative_to(base) or path.resolve() != path or not path.is_dir():
            return None
        harvest = _Harvest(harvest_root, path)
        manifest = _mapping(harvest.read("manifest.json"))
        fields = ("session_id", "project_id") if check_project else ("session_id",)
        if not all(manifest.get(k) and manifest[k] == trace.get(k) for k in fields):
            return None
        return harvest, build_execution_graph(path, max_file_bytes=MAX_FILE_BYTES)
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
        return None


def batch_result_location(path: str) -> tuple[str, Path] | None:
    """Decode the managed result path into its catalog key and batch directory."""
    parts = Path(path).parts
    if len(parts) == 3 and parts[0] == "batches":
        scope, directory = parts[1:2], Path(*parts[:-1])
    elif len(parts) == 8 and parts[::2] == ("projects", "experiments", "runs", "attempts"):
        scope, directory = parts[1:6:2], Path(*parts[:-2])
    else:
        return None
    if not parts[-1].endswith(".json") or parts[-1] == "batch.json":
        return None
    try:
        stem = check_id(parts[-1][:-5], "batch result stem")
        return ":".join(("batch", *(check_id(x, "batch scope") for x in scope), stem)), directory
    except UnsafePath:
        return None


def batch_results(
    root: Path | None, run_id: str | None = None
) -> Iterator[tuple[str, str, BatchItem, AgentRunResult]]:
    """Recognize executed batch items, without following stored paths or accepting harvests."""
    if root is None:
        return
    catalogs = [(p, False) for p in root.glob("batches/*")]
    catalogs.extend((p, True) for p in root.glob(GROUPED_RUN_GLOB))
    for directory, grouped in sorted(catalogs):
        if directory.resolve() != directory.absolute():
            continue
        relative = directory.relative_to(root)
        scope = relative.parts[1:6:2] if grouped else (directory.name,)
        if run_id is not None and not run_id.startswith(":".join(("batch", *scope, ""))):
            continue
        try:
            batch = BatchRun.model_validate(_read(root, *relative.parts, "batch.json"))
        except (UnsafePath, ValidationError):
            continue
        results_dir = relative / "attempts" if grouped else relative
        names = Counter(Path(i.result_path).name for i in batch.items if i.result_path)
        for item in batch.items:
            if not item.result_path or item.status.startswith("skipped_"):
                continue
            try:
                name = check_id(Path(item.result_path).name, "batch result file")
                path = (results_dir / name).as_posix()
                location = batch_result_location(path)
                if names[name] != 1 or location is None:
                    continue
                key, _ = location
                if run_id is not None and key != run_id:
                    continue
                result = AgentRunResult.model_validate(_read(root, *results_dir.parts, name))
            except (UnsafePath, ValidationError):
                continue
            if (result.artifact_id, result.status.value) == (item.artifact_id, item.status):
                yield key, path, item, result


def kosmos_records(root: Path, run_id: str | None = None) -> Iterator[tuple[Path, dict]]:
    suffix = "kosmos/*/*/*/*/run.json"
    paths = [*root.glob(suffix), *root.glob(f"{GROUPED_RUN_GLOB}/attempts/{suffix}")]
    for path in sorted(paths):
        if path.resolve() != path.absolute():
            continue
        folder = path.parent
        key = f"kosmos:{folder.name}"
        if run_id is not None and key != run_id:
            continue
        record = _mapping(_read(root, *path.relative_to(root).parts))
        manifest = _mapping(
            _read(root, *folder.relative_to(root).parts, "provider", "manifest.json")
        )
        fields = ("persona_id", "project_id", "session_id")
        if (
            record.get("schema_version") == KOSMOS_RUN_SCHEMA
            and record.get("run_id") == key
            and record.get("collection_mode") in ("live", "posthoc", "unknown")
            and record.get("session_id")
            and all(record.get(k) == manifest.get(k) for k in fields)
            and folder.relative_to(root).parts[-4:-1]
            == tuple(record.get(k) or "unknown" for k in fields)
        ):
            yield folder, record


def provider_group(directory: Path) -> str:
    parts = directory.parts
    return "/".join(parts[1:6:2] if parts[0] == "projects" else parts[-4:-1])


def batch_group(key: str, case_id: str | None) -> str:
    folder = "/".join(key.split(":")[1:-1])
    if case_id is not None:
        try:
            return f"{folder}/{check_id(case_id, 'case id')}"
        except UnsafePath:
            pass
    return folder


def run_review(store: RunStore, run_id: str, harvest_root: Path | None) -> dict:
    batch_result = None
    kosmos_record = None
    if run_id.startswith("kosmos:"):
        candidates = list(kosmos_records(store.root, run_id))
        if len(candidates) != 1:
            raise NotFound(run_id)
        kosmos_record = candidates[0]
        record = None
    elif run_id.startswith("batch:"):
        candidates = list(batch_results(store.root, run_id))
        if harvest_root is not None and harvest_root != store.root:
            candidates.extend(batch_results(harvest_root, run_id))
        batch_result = candidates[0] if len(candidates) == 1 else None
        if batch_result is None:
            raise NotFound(run_id)
        record = None
    else:
        record = store.run(run_id).data
        if record["run_id"] != run_id:
            raise NotFound(run_id)
    nodes: list[dict] = []
    links: list[dict] = []
    attached: dict[str, str] = {}

    def link(source, target, kind, evidence):
        links.append({"from": source, "to": target, "kind": kind, "evidence": evidence})

    def node(key, kind, label, *, parent=None, evidence=(), **fields):
        nodes.append(
            {
                "id": key,
                "kind": kind,
                "label": label,
                "parent": parent,
                "evidence": list(evidence),
                "metrics": [],
                "usage": None,
                "score": None,
                "status": None,
                "execution": None,
                "activity": [],
                **fields,
            }
        )
        if parent is not None and kind in {"case", "designer", "agent result", "task"}:
            link(parent, key, "Kestrel record", next(iter(evidence), "run.json"))
        return key

    def attach(task_id, trace, result_path, *, check_project=True):
        result = _attach_harvest(store.root, trace, check_project=check_project)
        if result is None and check_project:
            result = _attach_harvest(harvest_root, trace)
        if result is None:
            return
        harvest, graph = result
        if harvest.key in attached:
            link(task_id, attached[harvest.key], "matched session and project", result_path)
            return
        execution = {e["execution_id"]: e for e in harvest.detail(Counter())["executions"]}
        conv_messages = _mapping(harvest.read("conversation.json")).get("messages")
        conv_messages = conv_messages if isinstance(conv_messages, list) else []
        primary = f"session:{harvest.session_id}"
        structural = {
            "project_session",
            "recorded_persona_project",
            "recorded_message",
            "recorded_tool_call",
            "project_task",
        }
        parents = {e["to"]: e["from"] for e in graph["edges"] if e["type"] in structural}
        parents.update({e["to"]: e["from"] for e in graph["edges"] if e["type"] == "tool_response"})
        graph_ids = {}
        for entry in graph["nodes"]:
            kind, eid = entry["type"], entry["id"]
            ref = f"{kind}:{eid}"
            key = _id("kosmos", harvest.key, ref)
            parent = parents.get(ref)
            graph_ids[ref] = key
            e = execution.get(eid) if kind in {"session", "trajectory"} else None
            metadata = entry.get("role") or entry.get("tool_name")
            label = f"{metadata} {eid}" if metadata else eid
            if kind == "trajectory":
                kind = (
                    "execution"
                    if any(not p.startswith("conversation.json") for p in entry["sources"])
                    else "mentioned execution"
                )
            if kind == "message" and eid.isdigit():
                activity = _message_activity(conv_messages, int(eid))
            elif kind == "tool_call":
                activity = _tool_call_activity(conv_messages, eid)
            elif kind in {"execution", "mentioned execution", "session"}:
                activity = _trajectory_activity(harvest, eid)
            else:
                activity = []
            history_file = harvest.directory / "trajectories" / f"{eid}.history.json"
            fields = {}
            if (
                kind == "execution"
                and run_id.startswith("kosmos:")
                and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", eid)
                and history_file.resolve() == history_file
                and history_file.is_file()
            ):
                fields["history_trajectory_id"] = eid
            node(
                key,
                kind,
                label,
                parent=_id("kosmos", harvest.key, parent) if parent else task_id,
                evidence=[f"Kosmos/{harvest.key}/{p}" for p in entry["sources"]],
                execution=e,
                status=harvest.summary["usage_status"] if e else None,
                activity=activity,
                **fields,
            )
        for edge in graph["edges"]:
            link(
                graph_ids[edge["from"]],
                graph_ids[edge["to"]],
                edge["type"],
                f"Kosmos/{harvest.key}/{edge['source']}",
            )
        if primary in graph_ids:
            attached[harvest.key] = graph_ids[primary]
            link(task_id, graph_ids[primary], "matched session and project", result_path)

    def result_tasks(result, result_node, path, case="", designer="", role=()):
        task_ids = Counter(task["task_id"] for task in result["results"])
        for i, task in enumerate(result["results"]):
            ref = f"{path}#/results/{i}"
            task_node = node(
                _id("task", case, designer, task["task_id"], *role)
                if task_ids[task["task_id"]] == 1
                else _id("task occurrence", case, designer, task["task_id"], str(i), *role),
                "task",
                task["task_id"],
                parent=result_node,
                evidence=[ref],
                status=task["status"],
                score=task["score"]
                if task["status"] == "graded"
                and task["score"] is not None
                and math.isfinite(task["score"])
                else None,
                usage=_snapshot(task["usage"]),
                activity=_task_activity(task),
            )
            attach(task_node, _mapping(task["response"]).get("trace"), ref)

    def projection(provenance):
        execution_rows = [n["execution"] for n in nodes if n["execution"] is not None]
        seen = Counter(row["execution_id"] for row in execution_rows)
        for row in execution_rows:
            row["shared"] = seen[row["execution_id"]] > 1
        return {
            "schema_version": "kestrel.run_review/v1",
            "run_id": run_id,
            "provenance": provenance,
            "nodes": nodes,
            "links": links,
        }

    if kosmos_record is not None:
        directory, item = kosmos_record
        parts = directory.relative_to(store.root).parts
        source = "/".join((*parts, "run.json"))
        root = node(_id("run"), "run", item["session_id"], evidence=[source])
        attach(
            root,
            {
                "kind": "kosmos_complete_log_index",
                "kosmos_log_dir": str(directory / "provider"),
                "session_id": item["session_id"],
                "project_id": item.get("project_id"),
            },
            source,
            check_project=item.get("project_id") is not None,
        )
        if item.get("evaluation") == "evaluation.json":
            path = "/".join((*parts, "evaluation.json"))
            try:
                result = AgentRunResult.model_validate(_read(store.root, *parts, "evaluation.json"))
            except ValidationError:
                pass
            else:
                data = result.model_dump(mode="json")
                nodes[0].update(status=result.status.value, usage=_snapshot(data["usage"]))
                result_tasks(data, root, path)
        return projection({"collection mode": item.get("collection_mode")})

    if batch_result is not None:
        _, path, item, result = batch_result
        _, directory = batch_result_location(path)
        source = (directory / "batch.json").as_posix()
        data = result.model_dump(mode="json")
        root = node(
            _id("run"),
            "run",
            f"{batch_group(run_id, item.case_id)}/{Path(path).stem}",
            evidence=[source, path],
            status=item.status,
            usage=_snapshot(data["usage"]),
        )
        result_tasks(data, root, path)
        return projection(
            {
                "case": item.case_id,
                "replicate": str(item.replicate),
                "agent": result.agent_name,
                "agent version": result.agent_version,
            }
        )

    assert record is not None
    suite, config, env = (record[k] for k in ("suite", "config", "environment"))
    inputs = _mapping(record["inputs"])

    def snapshot_ref(item):
        item = _mapping(item)
        path, digest = item.get("path"), item.get("sha256")
        if not path or not digest or not path.startswith("inputs/"):
            return []
        try:
            for part in path.split("/"):
                check_id(part, "snapshot path")
        except UnsafePath:
            return []
        return [f"{path} ({digest})"] if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) else []

    root = node(
        _id("run"),
        "run",
        run_id,
        evidence=[
            "run.json",
            *(ref for key, item in inputs.items() if key != "cases" for ref in snapshot_ref(item)),
        ],
    )
    for case in dict.fromkeys(config["case_ids"]):
        info = suite["cases"].get(case, {})
        case_node = node(
            _id("case", case),
            "case",
            case,
            parent=root,
            evidence=["run.json", *snapshot_ref(_mapping(inputs.get("cases")).get(case))],
            status=info.get("split"),
        )
        for designer in dict.fromkeys(config["designers"]):
            outcome = next(
                (
                    o
                    for o in record["outcomes"]
                    if (o["case_id"], o["designer"]) == (case, designer)
                ),
                {},
            )
            try:
                check_id(case, "case")
                check_id(designer, "designer")
                manifest = f"agent_runs/{case}/{designer}/manifest.json"
                path = store.root / run_id / manifest
                loaded = store.agent_runs(run_id, case, designer).data if path.is_file() else None
                artifact = f"artifacts/{case}/{designer}.json"
                artifact_path = store.root / run_id / artifact
                artifact = (
                    artifact
                    if artifact_path.resolve() == artifact_path and artifact_path.is_file()
                    else None
                )
                unavailable = False
            except (UnsafePath, NotFound, SchemaDrift, OSError, RuntimeError):
                loaded, artifact, unavailable = None, None, True
            metrics = [
                {
                    k: m[k]
                    for k in (
                        "metric_id",
                        "metric_version",
                        "dimension",
                        "status",
                        "value",
                        "higher_is_better",
                        "method",
                        "tier",
                    )
                }
                for m in record["metrics"].get(case, {}).get(designer, [])
            ]
            for metric in metrics:
                metric["unit"] = (
                    _BUILTIN_UNITS.get(metric["metric_id"])
                    if metric["metric_version"] == "1"
                    else None
                )
                value = metric["value"]
                if metric["status"] != "computed" or value is None or not math.isfinite(value):
                    metric["value"] = None
            design_node = node(
                _id("designer", case, designer),
                "designer",
                designer,
                parent=case_node,
                evidence=[
                    "run.json",
                    *([artifact] if artifact else []),
                    *([manifest] if loaded else []),
                ],
                metrics=metrics,
                status="result files unavailable" if unavailable else outcome.get("status"),
                activity=[
                    item for item in [_activity_item("note", _clip(outcome.get("reason")))] if item
                ],
            )
            if loaded is None:
                continue
            for variant, result in [(None, loaded["reference"]), *loaded["variants"].items()]:
                role = [] if variant is None else [variant]
                name = (
                    loaded["manifest"]["reference"]
                    if variant is None
                    else loaded["manifest"]["variants"][variant]
                )
                path = f"agent_runs/{case}/{designer}/{name}"
                result_node = node(
                    _id("result", case, designer, *role),
                    "agent result",
                    f"{'Reference' if variant is None else variant} / {result['agent_name']}",
                    parent=design_node,
                    evidence=[path],
                    status=result["status"],
                    usage=_snapshot(result["usage"]),
                    activity=[
                        item
                        for item in [_activity_item("note", _clip(result.get("incomplete_reason")))]
                        if item
                    ],
                )
                result_tasks(result, result_node, path, case, designer, role)
    return projection(
        {
            "created": record["created"],
            "suite": suite["suite_id"],
            "suite version": suite["version"],
            "Kestrel version": env["kestrel_version"],
        }
    )
