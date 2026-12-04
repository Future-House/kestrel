"""User-tier metric: score JSON files with a fellow-project callable.

The callable is ``module:attr`` from artifact ``extra.score_fn``, grader
``params.score_fn``, or response metadata. Kestrel does not import a sibling
science repo. ``AgentResponse.answer`` is ignored.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from kestrel.metrics.base import Dimension, Metric, MetricContext
from kestrel.models import AgentRunResult, EvaluationArtifact, MetricStatus, MetricTier


def _run_meta(run: AgentRunResult | None) -> dict[str, Any]:
    if run is None:
        return {}
    for result in run.results:
        response = result.response
        if response is not None and isinstance(response.metadata, dict):
            return dict(response.metadata)
    return {}


def _artifact_extra(artifact: EvaluationArtifact | None) -> dict[str, Any]:
    return dict(artifact.extra) if artifact is not None and isinstance(artifact.extra, dict) else {}


def _grader_params_from_artifact(artifact: EvaluationArtifact | None) -> dict[str, Any]:
    if artifact is None or not artifact.tasks:
        return {}
    params = artifact.tasks[0].grader.params
    return dict(params) if isinstance(params, dict) else {}


def _scalar_blob(blob: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in blob.items():
        if isinstance(value, str | int | float) and not isinstance(value, bool):
            out[key] = value
    return out


def _score_fn_spec(artifact: EvaluationArtifact | None, meta: dict[str, Any]) -> str:
    for blob in (meta, _artifact_extra(artifact), _grader_params_from_artifact(artifact)):
        raw = blob.get("score_fn")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def _load_fn(spec: str) -> Any:
    module_name, _, attr = spec.rpartition(":")
    if not module_name or not attr:
        raise ImportError(f"score_fn must be module:attr, got {spec!r}")
    fn = getattr(importlib.import_module(module_name), attr)
    if not callable(fn):
        raise ValueError(f"score_fn is not callable: {spec!r}")
    return fn


def _score_meta(artifact: EvaluationArtifact | None, run: AgentRunResult | None) -> dict[str, Any]:
    meta = _run_meta(run)
    extra = _artifact_extra(artifact)
    params = _grader_params_from_artifact(artifact)
    for blob in (extra, params):
        for key, value in _scalar_blob(blob).items():
            meta.setdefault(key, value)
    if artifact is not None and artifact.tasks:
        raw = artifact.tasks[0].reference if isinstance(artifact.tasks[0].reference, dict) else {}
        for key, value in _scalar_blob(raw).items():
            meta.setdefault(key, value)
    if run is not None and run.usage is not None and isinstance(run.usage.extra, dict):
        log_dir = run.usage.extra.get("kosmos_log_dir")
        if log_dir:
            meta.setdefault("kosmos_log_dir", log_dir)
    return meta


def _resolve_path(value: object, bases: tuple[Path, ...] = ()) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    if path.is_file():
        return path
    if path.is_absolute():
        return None
    for base in bases:
        candidate = (Path(base) / path).resolve()
        if candidate.is_file():
            return candidate
    return None


def preflight_score_files(
    artifact: EvaluationArtifact, *, path_bases: tuple[Path, ...] = ()
) -> None:
    """Validate configured scorers before execution, without needing an agent response."""
    meta = _score_meta(artifact, None)
    spec = _score_fn_spec(artifact, meta)
    if not spec:
        return
    fn = _load_fn(spec)
    validate = getattr(fn, "preflight", None)
    if validate is not None:
        reference = _resolve_path(meta.get("reference_path"), path_bases)
        if reference is None:
            raise ValueError("file score preflight needs a readable reference_path")
        validate(str(reference), meta)


def _pair(
    artifact: EvaluationArtifact | None,
    meta: dict[str, Any],
    bases: tuple[Path, ...] = (),
) -> tuple[Path | None, Path | None, str]:
    extra = _artifact_extra(artifact)
    params = _grader_params_from_artifact(artifact)
    name = extra.get("handoff_file") or params.get("handoff_file")
    handoff = _resolve_path(meta.get("handoff_path"), bases)
    if handoff is None and meta.get("kosmos_log_dir") and isinstance(name, str):
        handoff = _resolve_path(str(Path(str(meta["kosmos_log_dir"])) / name), bases)
    if handoff is None:
        return None, None, "no handoff_path on the agent response"
    reference = _resolve_path(meta.get("reference_path"), bases)
    if reference is None:
        reference = _resolve_path(
            extra.get("reference_path") or params.get("reference_path"), bases
        )
    if reference is None:
        return None, None, "no reference_path on the agent response"
    return handoff, reference, ""


def score_files(
    artifact: EvaluationArtifact | None,
    run: AgentRunResult | None,
    *,
    path_bases: tuple[Path, ...] | list[Path] | None = None,
    complete_log_dir: Path | None = None,
):
    """Grade a completed run, optionally using an archive's configured ``handoff_file``.

    ``complete_log_dir`` overrides saved handoff locations for legacy results.
    Does not read ``AgentResponse.answer`` or modify the run.
    """
    metric = FileJsonScore()
    meta = _score_meta(artifact, run)
    if complete_log_dir is not None:
        meta.pop("handoff_path", None)
        meta["kosmos_log_dir"] = str(complete_log_dir.resolve())
    spec = _score_fn_spec(artifact, meta)
    if not spec:
        return metric.result(MetricStatus.MISSING_LABEL, None, "no score_fn")
    try:
        fn = _load_fn(spec)
    except (ImportError, AttributeError, ValueError) as exc:
        return metric.result(MetricStatus.ERROR, None, f"score_fn configuration: {exc}")
    bases = tuple(Path(b) for b in path_bases or ())
    handoff, reference, why = _pair(artifact, meta, bases)
    if handoff is None or reference is None:
        return metric.result(MetricStatus.MISSING_LABEL, None, why)
    try:
        report = fn(str(handoff), str(reference), meta)
    except (ValueError, OSError) as exc:
        return metric.result(MetricStatus.ERROR, None, f"score_fn failed: {exc}")
    if not isinstance(report, dict):
        return metric.result(MetricStatus.ERROR, None, "score_fn did not return an object")
    score = report.get("score")
    if not isinstance(score, int | float):
        return metric.result(MetricStatus.ERROR, None, "score_fn returned no score")
    evidence = {
        "passed": bool(report.get("passed")),
        "advance": bool(report.get("advance")),
        "recall": report.get("recall"),
        "precision": report.get("precision"),
        "failures": list(report.get("failures") or []),
        "missing_keys": list(report.get("missing_keys") or []),
    }
    return metric.ok(float(score), str(report.get("detail") or ""), **evidence)


class FileJsonScore(Metric):
    id = "file.json_score"
    version = "1"
    dimension = Dimension.INTEGRITY
    tier = MetricTier.USER
    method = "objective"
    higher_is_better = True
    needs_artifact = False

    def compute(self, ctx: MetricContext):
        return score_files(ctx.artifact, ctx.reference_run)
