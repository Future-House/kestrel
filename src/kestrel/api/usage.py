"""Read-only usage projections. Raw provider and run payloads stay on disk."""

from __future__ import annotations

import json
import math
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

from kestrel.api.paths import UnsafePath, check_id, resolve_inside
from kestrel.api.store import MAX_FILE_BYTES, NotFound, RunStore, SchemaDrift
from kestrel.integrations.kosmos_logs import usage_has_posted

Json = dict[str, Any]
_COUNTERS = {"input": "input_token_count", "output": "completion_token_count", "usd": "cost_usd"}


def _mapping(value: Any) -> Json:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _time(value: Any) -> str | None:
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return None


def _number(value: Any) -> float | int | None:
    if type(value) in (int, float) and 0 <= value < math.inf:
        return value
    return None


def _read(root: Path, *parts: str) -> Any:
    try:
        path = resolve_inside(root, *parts)
        if (
            path == root.joinpath(*parts)
            and path.is_file()
            and path.stat().st_size <= MAX_FILE_BYTES
        ):
            return json.loads(path.read_text(encoding="utf-8"))
    except (UnsafePath, OSError, ValueError, RuntimeError):
        pass
    return None


def _counts(row: Json, prefix: str = "") -> Json:
    return {name: _number(row.get(prefix + field)) for name, field in _COUNTERS.items()}


def _merge(rows: list[Json]) -> tuple[Json, list[str]]:
    """Collapse duplicates field by field; disagreement is not an accounting choice."""
    fields = {}
    conflicts = []
    for field in _COUNTERS:
        known = {row[field] for row in rows if row[field] is not None}
        fields[field] = next(iter(known)) if len(known) == 1 else None
        if len(known) > 1:
            conflicts.append(field)
    return fields, conflicts


def _coverage(executions: dict[str, list[Json]]) -> Json:
    merged = [_merge(rows) for rows in executions.values()]
    known = [r["usd"] for r, _ in merged if r["usd"] is not None]
    return {
        "known_usd": _number(sum(known)) if known else None,
        "with_cost": len(known),
        "executions": len(merged),
        "conflicting_costs": sum("usd" in conflicts for _, conflicts in merged),
    }


class _Harvest:
    def __init__(self, root: Path, directory: Path) -> None:
        self.root = root
        self.directory = directory
        self.key = directory.relative_to(root).as_posix()
        m = _mapping(self.read("manifest.json"))
        raw_usage = _mapping(self.read("usage_session.json"))
        requested = _text(raw_usage.get("execution_id"))
        self.session_id = _text(m.get("session_id")) or requested
        self.project_id = _text(m.get("project_id"))
        self.usage_http = _mapping(m.get("status_codes")).get("usage_session")
        self.usage_http = self.usage_http if type(self.usage_http) is int else None
        self.usage = (
            raw_usage
            if (
                self.usage_http in (None, 200)
                and (requested is None or requested == self.session_id)
            )
            else {}
        )
        self.foreign = {s for v in _list(m.get("foreign_execution_ids")) if (s := _text(v))}
        self.project_tasks = {
            s for v in _list(m.get("project_task_ids")) if self.project_id and (s := _text(v))
        } - self.foreign
        self.rows: dict[str, list[Json]] = defaultdict(list)
        for row in _list(self.usage.get("executions")):
            row = _mapping(row)
            eid = _text(row.get("execution_id"))
            is_child = (
                eid in self.project_tasks and str(row.get("execution_type")).lower() != "session"
            )
            if eid and eid not in self.foreign and (eid == self.session_id or is_child):
                self.rows[eid].append(row)
        self.counts = {eid: [_counts(r) for r in rows] for eid, rows in self.rows.items()}
        for eid in self.project_tasks:
            self.counts.setdefault(eid, [])
        if self.session_id and self.session_id not in self.foreign:
            requested_rows = self.counts.setdefault(self.session_id, [])
            if self.usage and requested in (None, self.session_id):
                authoritative = _counts(self.usage)
                for row in requested_rows:
                    row.update({k: v for k, v in authoritative.items() if v is not None})
                requested_rows.append(authoritative)
        self.summary = {
            "kind": "harvest",
            "key": self.key,
            "run_id": _text(m.get("run_id")),
            "project_id": self.project_id,
            "pipeline": _text(m.get("job_name")),
            "session_id": self.session_id,
            "status": "incomplete"
            if _text(m.get("stop_reason"))
            else ("harvested" if self.session_id else "unavailable"),
            "usage_status": "unavailable"
            if not self.usage
            else (
                "completeness unknown" if usage_has_posted(self.usage) else "may not have posted"
            ),
            "coverage": (cov := _coverage(self.counts)),
            "session_and_this_project_usd": cov["known_usd"],
            "posted_usd_is_lower_bound": True,
        }

    def read(self, *parts: str) -> Any:
        return _read(self.root, *self.directory.relative_to(self.root).parts, *parts)

    def detail(self, seen: Counter[str]) -> Json:
        rows = []
        for eid in sorted(self.counts, key=lambda eid: (eid != self.session_id, eid)):
            raw = self.rows.get(eid, [])
            counts, conflicts = _merge(self.counts[eid])
            # Compare whole model breakdowns. Never add duplicate observations or pick one
            # arbitrarily when two recorded breakdowns disagree.
            models = [
                sorted(
                    [
                        {"model": _text(mu.get("model")), **_counts(mu)}
                        for mu in _list(row.get("by_model"))
                        if isinstance(mu, dict)
                    ],
                    key=lambda mu: (mu["model"] or "", json.dumps(mu, sort_keys=True)),
                )
                for row in raw
                if _list(row.get("by_model"))
            ]
            model_conflict = bool(models and any(ms != models[0] for ms in models[1:]))
            requested = eid == self.session_id
            if requested:
                sessions = _list(self.read("session.json"))
                task = next((_mapping(s) for s in sessions if _mapping(s).get("id") == eid), {})
                timing_file = "session.json"
            else:
                try:
                    check_id(eid, "execution id")
                    task = _mapping(self.read("trajectories", f"{eid}.json"))
                except UnsafePath:
                    task = {}
                timing_file = f"trajectories/{eid}.json"
            rows.append(
                {
                    "execution_id": eid,
                    "association": "requested session"
                    if requested
                    else ("usage membership" if raw else "project task only"),
                    "shared": seen[eid] > 1,
                    "created_at": _time(task.get("created_at")),
                    "started_at": _time(task.get("started_at")),
                    "ended_at": _time(task.get("ended_at")),
                    "metadata_file": timing_file if task else None,
                    "parent_assertions": [
                        {"field": field, "id": parent}
                        for field in ("parent_id", "parent_trajectory_id", "session_id")
                        if not requested and (parent := _text(task.get(field))) and parent != eid
                    ],
                    **counts,
                    "conflicts": [*conflicts, *(["by_model"] if model_conflict else [])],
                    "by_model": models[0] if models and not model_conflict else [],
                }
            )
        return {
            **self.summary,
            "usage_http": self.usage_http,
            "foreign_excluded": len(self.foreign),
            "remainder": _counts(self.usage, "subagent_"),
            "remainder_scope": "persona_tree_not_this_session",
            "session_and_this_project_usd": self.summary["coverage"]["known_usd"],
            "executions": rows,
        }


def _snapshot(snapshot: Json | None) -> Json | None:
    if snapshot is None:
        return None

    # RunStore validated the snapshot. Omit free-text notes, extras, and query context.
    def cost(value: Json | None) -> Json | None:
        if value is None:
            return None
        return {
            "amount": _number(value["amount"]),
            "currency": value["currency"],
            "kind": value["kind"],
        }

    return {
        **{
            k: snapshot[k]
            for k in (
                "scope",
                "provider",
                "model",
                "source",
                "completeness",
                "includes_children",
                "child_overlap",
                "turn",
                "tokens",
                "child_tokens",
            )
        },
        **{k: _time(snapshot[k]) for k in ("collected_at", "started_at", "ended_at")},
        "elapsed_seconds": _number(snapshot["elapsed_seconds"]),
        "execution_id": snapshot["query"]["execution_id"],
        "cost": cost(snapshot["cost"]),
        "child_cost": cost(snapshot["child_cost"]),
        "by_model": [
            {
                "model": m["model"],
                "provider": m["provider"],
                "tokens": m["tokens"],
                "cost": cost(m["cost"]),
            }
            for m in snapshot["by_model"]
        ],
    }


class UsageStore:
    def __init__(self, runs: RunStore, harvest_root: Path | None) -> None:
        self.runs = runs
        self.harvest_root = harvest_root.resolve() if harvest_root is not None else None

    def _harvests(self) -> list[_Harvest]:
        if self.harvest_root is None:
            return []
        out = []
        for path, dirs, files in os.walk(self.harvest_root):
            if {"manifest.json", "usage_session.json"}.intersection(files):
                directory = Path(path)
                manifest = _mapping(
                    _read(
                        self.harvest_root,
                        *directory.relative_to(self.harvest_root).parts,
                        "manifest.json",
                    )
                )
                if str(manifest.get("schema_version", "")).startswith("kestrel.agent_runs"):
                    continue
                out.append(_Harvest(self.harvest_root, directory))
                dirs[:] = [d for d in dirs if d not in {"trajectories", "files"}]
        return sorted(out, key=lambda h: (h.project_id or "", h.key))

    def index(self) -> Json:
        harvests = self._harvests()
        ids_by_project: dict[str, dict[str, list[Json]]] = defaultdict(lambda: defaultdict(list))
        projects_for_id: dict[str, set[str]] = defaultdict(set)
        runs_by_project: Counter[str] = Counter()
        foreign_by_project: dict[str, set[str]] = defaultdict(set)
        for h in harvests:
            if h.project_id:
                runs_by_project[h.project_id] += 1
                foreign_by_project[h.project_id].update(h.foreign)
                project = ids_by_project[h.project_id]
                for eid, rows in h.counts.items():
                    project[eid].extend(rows)
                    projects_for_id[eid].add(h.project_id)
        projects = []
        for pid, executions in sorted(ids_by_project.items()):
            scoped = {
                eid: rows
                for eid, rows in executions.items()
                if len(projects_for_id[eid]) == 1 and eid not in foreign_by_project[pid]
            }
            projects.append(
                {
                    "project_id": pid,
                    "runs": runs_by_project[pid],
                    "coverage": _coverage(scoped),
                    "cross_project_excluded": len(executions) - len(scoped),
                }
            )
        return {
            "harvest_scope": "disabled"
            if self.harvest_root is None
            else ("available" if self.harvest_root.is_dir() else "unavailable"),
            "projects": projects,
            "harvests": [h.summary for h in harvests],
            "benches": [
                {
                    "run_id": r.run_id,
                    "suite_id": r.suite_id,
                    "created": _time(r.created),
                    "status": "unavailable" if r.error else "recorded",
                }
                for r in self.runs.list_runs()
            ],
        }

    def harvest(self, key: str) -> Json:
        harvests = self._harvests()
        for h in harvests:
            if h.key == key:
                return h.detail(Counter(eid for other in harvests for eid in other.counts))
        raise NotFound(key)

    def bench(self, key: str) -> Json:
        try:
            check_id(key, "run id")
            directory = resolve_inside(self.runs.root, key)
        except UnsafePath:
            raise NotFound(key) from None
        if not directory.is_dir() or directory != self.runs.root / key:
            raise NotFound(key)
        groups = []
        base = directory / "agent_runs"
        paths = [] if base.is_symlink() else sorted(base.glob("*/*/manifest.json"))
        for path in paths:
            if any(p.is_symlink() for p in (path, path.parent, path.parent.parent)):
                continue
            case, designer, _ = path.relative_to(base).parts
            group: Json = {
                "case_id": case,
                "designer": designer,
                "results": [],
                "unavailable": False,
            }
            try:
                loaded = self.runs.agent_runs(key, case, designer)
            except (NotFound, SchemaDrift, OSError, RecursionError):
                group["unavailable"] = True
            else:
                data = loaded.data
                for variant, result in [(None, data["reference"]), *data["variants"].items()]:
                    group["results"].append(
                        {
                            "variant": variant,
                            "agent": result["agent_name"],
                            "status": result["status"],
                            "usage": _snapshot(result["usage"]),
                            "tasks": [
                                {
                                    "task_id": task["task_id"],
                                    "status": task["status"],
                                    "usage": _snapshot(task["usage"]),
                                }
                                for task in result["results"]
                            ],
                        }
                    )
            groups.append(group)
        return {"kind": "bench", "run_id": key, "groups": groups}
