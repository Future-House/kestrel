"""Offline, descriptive agreement reporting over an existing BatchRun."""

from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import platform
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from importlib.metadata import version
from itertools import combinations
from pathlib import Path
from typing import Any, Protocol

from pydantic import Field

from kestrel import __version__ as kestrel_version
from kestrel.execution import splice_freeze
from kestrel.execution.batch import SKIPPED_PREFIX
from kestrel.models.batch import BATCH_RUN_SCHEMA_VERSION, BatchRun
from kestrel.models.common import StrictModel
from kestrel.stages.promote import sha256_file

_SCHEMA = "kestrel.repeatability/v1"
_UPLOAD = "uploaded_inputs"


class Case(StrictModel):
    label: str
    stage_id: str
    attachments: list[str] = Field(default_factory=list)
    display_pairs: list[tuple[int, int]] | None = None
    expected_upload_sha256: dict[str, str] = Field(default_factory=dict)


class Analysis(StrictModel):
    title: str
    method: str
    limits: str
    source_name: str
    names: list[str]
    cases: dict[str, Case]
    metrics: dict[str, str]
    comparator: str
    comparator_version: str
    alias_map_version: str | None = None
    overlap_figures: bool = False
    pins: list[str] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)


@dataclass(frozen=True)
class Observation:
    """Sets for frequency plots and JSON-ready details for audit and comparison."""

    sets: dict[str, list[str]]
    details: dict[str, Any] = field(default_factory=dict)


class Comparator(Protocol):
    def observe(self, source: dict, case: str) -> Observation | None: ...

    def compare(self, left: Observation, right: Observation) -> dict[str, bool | None]: ...


def _read(path: Path | None) -> Any:
    return json.loads(path.read_bytes()) if path is not None and path.is_file() else {}


def _write(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )


def _hashes(paths: set[Path]) -> dict[str, str | None]:
    return {str(p): sha256_file(p) if p.is_file() else None for p in sorted(paths)}


def _basename(name: str) -> None:
    if name in {"", ".", ".."} or Path(name).name != name:
        raise ValueError(f"Expected a plain filename: {name!r}")


def _inventory(batch: BatchRun, config: Analysis, root: Path) -> set[Path]:
    paths: set[Path] = set()
    for item in batch.items:
        case = config.cases[item.case_id or item.artifact_id]
        if item.result_path:
            paths.add(root / item.result_path)
        if item.complete_log:
            log = root / item.complete_log
            paths.update(
                log / name for name in ("manifest.json", "session.json", "usage_session.json")
            )
            paths.update(splice_freeze.named_record_paths(log, config.names + case.attachments))
    return paths


def _summarize(runs: list[dict], pairs: list[dict], metrics: dict) -> dict:
    summary = {}
    for case in sorted({r["case"] for r in runs}):
        rr = [r for r in runs if r["case"] == case]
        pp = [p for p in pairs if p["case"] == case]
        counts = {}
        for metric in metrics:
            values = [p["agreement"][metric] for p in pp]
            counts[metric] = {
                "agree": values.count(True),
                "different": values.count(False),
                "compared": len(values) - values.count(None),
                "possible": len(values),
            }
        summary[case] = {
            "attempts": len(rr),
            "handoffs": dict(Counter(r["handoff_status"] for r in rr)),
            "pairs": counts,
        }
    return summary


def _tables(batch: BatchRun, config: Analysis, comparator: Comparator, root: Path) -> tuple:
    runs, pairs, frequencies = [], [], []
    groups = defaultdict(list)
    for item in batch.items:
        groups[item.case_id or item.artifact_id].append(item)
    for key, items in sorted(groups.items()):
        case = config.cases[key]
        rows, observations = [], {}
        for item in sorted(items, key=lambda i: i.replicate):
            rep = item.replicate
            if rep in observations:
                raise ValueError(f"Duplicate replicate {rep} for {key}")
            log = root / item.complete_log if item.complete_log else None
            result = _read(root / item.result_path if item.result_path else None)
            usage = result.get("usage") or {}
            manifest = _read(log / "manifest.json" if log else None)
            session = _read(log / "session.json" if log else None)
            if isinstance(session, list):
                session = session[0] if len(session) == 1 else {}
            raw_usage = _read(log / "usage_session.json" if log else None)
            uploads = {}
            uploaded_status = {}
            for name in case.attachments:
                bodies = set(splice_freeze.named_bytes(log, name)) if log else set()
                uploaded_status[name] = {0: "missing", 1: "available"}.get(len(bodies), "ambiguous")
                if len(bodies) == 1:
                    uploads[name] = hashlib.sha256(bodies.pop()).hexdigest()
            obs, selected, missing = None, None, []
            if item.status.startswith(SKIPPED_PREFIX):
                status = "skipped"
            elif log is None or not log.is_dir():
                status = "missing_log"
            else:
                status, missing, selected = splice_freeze.select_splice_handoff(
                    log,
                    names=config.names,
                    source_name=config.source_name,
                    expected_stage_id=case.stage_id,
                    expected_session_id=manifest.get("session_id"),
                )
                if selected:
                    obs = comparator.observe(json.loads(selected[0]), key)
                    if obs is None:
                        status = "incomplete"
            observations[rep] = obs
            rows.append(
                {
                    **item.model_dump(mode="json"),
                    "case": key,
                    "handoff_status": status,
                    "missing_files": missing,
                    "upload_status": uploaded_status,
                    "uploaded_sha256": uploads,
                    "declared_input_sha256": selected[1].input_checksums if selected else None,
                    "validated_output_sha256": (
                        {o.name: o.sha256 for o in selected[1].outputs} if selected else None
                    ),
                    "observation": {"sets": obs.sets, "details": obs.details} if obs else None,
                    "job_name": manifest.get("job_name") or session.get("job_name"),
                    "deployment_revision": manifest.get("deployment_revision")
                    or session.get("deployment_revision"),
                    "usage": {
                        k: usage.get(k)
                        for k in (
                            "started_at",
                            "ended_at",
                            "model",
                            "by_model",
                            "completeness",
                            "includes_children",
                            "child_overlap",
                            "tokens",
                            "child_tokens",
                            "cost",
                            "child_cost",
                            "missing_fields",
                        )
                    },
                    "child_execution_count": manifest.get("n_child_execution_ids"),
                    "provider_session_usage": {
                        k: raw_usage.get(k)
                        for k in (
                            "cost_usd",
                            "input_token_count",
                            "completion_token_count",
                            "subagent_cost_usd",
                            "subagent_input_token_count",
                            "subagent_completion_token_count",
                        )
                    },
                }
            )
        for a, b in combinations(rows, 2):
            left, right = observations[a["replicate"]], observations[b["replicate"]]
            agreement = comparator.compare(left, right) if left and right else {}
            if left and right and set(agreement) != set(config.metrics):
                raise ValueError("Comparator must return exactly the registered metrics")
            if any(v is not None and not isinstance(v, bool) for v in agreement.values()):
                raise ValueError("Agreement values must be true, false, or null")
            agreement = {metric: agreement.get(metric) for metric in config.metrics}
            if any(c.attachments for c in config.cases.values()):
                agreement[_UPLOAD] = (
                    a["uploaded_sha256"] == b["uploaded_sha256"]
                    if case.attachments
                    and all(
                        len(r["uploaded_sha256"]) == len(case.attachments)
                        and r["handoff_status"] != "skipped"
                        for r in (a, b)
                    )
                    else None
                )
            pairs.append(
                {
                    "case": key,
                    "left": a["replicate"],
                    "right": b["replicate"],
                    "left_status": a["handoff_status"],
                    "right_status": b["handoff_status"],
                    "agreement": agreement,
                }
            )
        set_names = sorted({k for o in observations.values() if o for k in o.sets})
        for name in set_names:
            measured = [set(o.sets[name]) for o in observations.values() if o and name in o.sets]
            counts = Counter(term for terms in measured for term in terms)
            for term, count in sorted(counts.items(), key=lambda p: (-p[1], p[0])):
                frequencies.append(
                    {
                        "case": key,
                        "set": name,
                        "term": term,
                        "present": count,
                        "measured": len(measured),
                        "attempts": len(rows),
                    }
                )
        runs.extend(rows)
    return runs, pairs, frequencies


def _render(
    config: Analysis,
    runs: list[dict],
    frequencies: list[dict],
    summary: dict,
    metrics: dict,
    panels: dict,
) -> str:
    lines = [
        f"# {config.title}",
        "",
        config.method,
        "",
        config.limits,
        "",
        "[Attempts and usage](runs.json) · [Pair table](pairs.json) · "
        "[Frequency data](frequencies.json) · [Summary](summary.json) · [Pins](manifest.json)",
    ]
    for case, row in summary.items():
        heatmap, frequency = panels[case]
        coverage = ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in row["handoffs"].items())
        lines += [
            "",
            f"## {config.cases[case].label}",
            "",
            f"Of {row['attempts']} indexed attempts: {coverage} "
            f"([attempts](runs.json); [heatmap diagonals]({heatmap})).",
            "",
            f"![Pairwise agreement by metric]({heatmap})",
            "",
            "The upper triangle shows all within-case pairs. The diagonal records the "
            "handoff outcome for each indexed attempt: OK means available, M missing, "
            "L missing log, I incomplete, A ambiguous, and S skipped. Above the diagonal, "
            "= means agree, ≠ differ, and — unscored. Repeated use of the same attempt "
            "makes the all-pairs counts descriptive.",
            "",
            "| Metric | Agree | Differ | Compared / possible |",
            "|---|---:|---:|---:|",
        ]
        for name, n in row["pairs"].items():
            lines.append(
                f"| {metrics[name]} | {n['agree']} | {n['different']} | "
                f"{n['compared']} / {n['possible']} |"
            )
        unscored = [r for r in runs if r["case"] == case and r["handoff_status"] != "available"]
        for attempt in unscored:
            files = ", ".join(f"`{name}`" for name in attempt["missing_files"])
            note = f"; missing files: {files}" if files else ""
            status = attempt["handoff_status"].replace("_", " ")
            lines += [
                "",
                f"Attempt {attempt['replicate']}: {status}{note} "
                f"([attempts](runs.json); [diagonal]({heatmap})).",
            ]
        lines += [
            "",
            f"![Observed term frequencies by set]({frequency})",
            "",
            "Each bar counts attempts containing the plotted term, divided by the number "
            "with that set observed. Missing sets are excluded from the denominator. "
            "Terms are shown as supplied by the comparator.",
        ]
        measured = {
            r["set"]: (r["measured"], r["attempts"]) for r in frequencies if r["case"] == case
        }
        if measured:
            coverage = "; ".join(
                f"{metrics.get(name, name)} {n}/{total}" for name, (n, total) in measured.items()
            )
            lines += ["", f"Measured / indexed attempts: {coverage}."]
    return "\n".join(lines) + "\n"


def report(
    batch_path: Path,
    config_path: Path,
    analysis_id: str,
    *,
    records_root: Path | None = None,
    replay: Path | None = None,
) -> Path:
    """Write a new analysis. Replay verifies pinned inputs and all artifact hashes."""
    from kestrel.reports import repeatability_figures as figures

    _basename(analysis_id)
    batch_path, config_path, records_root = (
        p.resolve() for p in (batch_path, config_path, records_root or Path.cwd())
    )
    out = batch_path.parent / "analysis" / "repeatability" / analysis_id
    if out.exists():
        raise FileExistsError(out)
    prior = _read(replay) if replay else None
    if replay and (not prior or prior.get("schema_version") != _SCHEMA):
        raise ValueError("Expected a repeatability manifest for replay")
    if prior and _hashes({Path(p) for p in prior["sources"]}) != prior["sources"]:
        raise ValueError("Pinned source records changed")
    config = Analysis.model_validate(_read(config_path))
    batch = BatchRun.model_validate_json(batch_path.read_bytes())
    if batch.schema_version != BATCH_RUN_SCHEMA_VERSION or not batch.items:
        raise ValueError("Expected a non-empty kestrel.batch_run/v1")
    if config.source_name not in config.names or len(set(config.names)) != len(config.names):
        raise ValueError("Register unique filenames including the source handoff")
    if _UPLOAD in config.metrics or not config.metrics:
        raise ValueError("Register at least one comparator metric; uploaded_inputs is reserved")
    unregistered = {i.case_id or i.artifact_id for i in batch.items} - config.cases.keys()
    if unregistered:
        raise ValueError(f"Unregistered cases: {', '.join(sorted(unregistered))}")
    for case in config.cases.values():
        if len(set(case.attachments)) != len(case.attachments):
            raise ValueError(f"Register unique attachment names for {case.label}")
    for name in config.names + [a for c in config.cases.values() for a in c.attachments]:
        _basename(name)
    metrics = dict(config.metrics)
    if any(c.attachments for c in config.cases.values()):
        metrics[_UPLOAD] = "Uploaded input hashes"
    prefix, module, attr = config.comparator.split(":")
    if prefix != "python":
        raise ValueError("Comparator must be a python:<module>:<factory> callable")
    factory = getattr(importlib.import_module(module), attr)
    pins = {(config_path.parent / p).resolve(strict=True) for p in config.pins}
    paths = (
        {
            batch_path,
            config_path,
            Path(__file__),
            Path(splice_freeze.__file__),
            Path(figures.__file__),
            figures.STYLE,
            Path(inspect.getfile(factory)),
        }
        | pins
        | figures.font_files()
    )
    if config.overlap_figures:
        from kestrel.reports import repeatability_overlap

        paths.add(Path(repeatability_overlap.__file__))
    paths = {p.resolve() for p in paths} | _inventory(batch, config, records_root)
    provenance = {
        "schema_version": _SCHEMA,
        "batch": str(batch_path),
        "registration": str(config_path),
        "records_root": str(records_root),
        "settings": config.model_dump(mode="json"),
        "sources": _hashes(paths),
        "rendering": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "kestrel": kestrel_version,
            "pydantic": version("pydantic"),
            **figures.versions(),
        },
    }
    if prior and {k: prior[k] for k in provenance} != provenance:
        raise ValueError("Replay input inventory, analysis settings, or rendering versions changed")
    runs, pairs, frequencies = _tables(batch, config, factory(config.settings), records_root)
    if _inventory(batch, config, records_root) - paths or _hashes(paths) != provenance["sources"]:
        raise ValueError("Source records changed during analysis")
    summary = _summarize(runs, pairs, metrics)
    out.mkdir(parents=True, exist_ok=False)
    for filename, table in (
        ("runs", runs),
        ("pairs", pairs),
        ("frequencies", frequencies),
        ("summary", summary),
    ):
        _write(out / f"{filename}.json", table)
    if config.overlap_figures:
        overlap, markdown = repeatability_overlap.render(
            out, config, runs, pairs, summary, figures.case_slug
        )
        _write(out / "set-overlap.json", overlap)
    else:
        panels = figures.render(out, runs, pairs, frequencies, summary, metrics)
        markdown = _render(config, runs, frequencies, summary, metrics, panels)
    (out / "report.md").write_text(markdown, encoding="utf-8")
    artifacts = {p.name: sha256_file(p) for p in sorted(out.iterdir())}
    _write(out / "manifest.json", {**provenance, "artifacts": artifacts})
    if prior and artifacts != prior["artifacts"]:
        raise ValueError(f"Replay artifacts did not match the pinned hashes: {out}")
    return out
