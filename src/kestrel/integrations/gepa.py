"""Rank one text artifact with GEPA using explicitly released development evidence."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from math import isfinite
from typing import TYPE_CHECKING

from kestrel.models import MetricResult, MetricStatus

if TYPE_CHECKING:
    from gepa.core.result import GEPAResult

CaseEvaluator = Callable[[str, str], Iterable[MetricResult]]


def development_evaluator(
    cases: Mapping[str, CaseEvaluator],
    *,
    minimums: Mapping[str, float],
    corrections: Mapping[str, str] | None = None,
) -> Callable[[str, str], tuple[float, dict]]:
    """Release selected metric IDs, numeric values, statuses, and reviewed corrections.

    The binary reward is 1 only if every declared minimum passes on this case.
    Unavailable results get zero reward with a null check outcome, not a scientific failure.
    The trusted case evaluators keep original metrics and runs outside GEPA. This interface
    does not sandbox Python callbacks or prevent inference from repeated development queries.
    """
    cases = dict(cases)
    minimums = dict(minimums)
    corrections = dict(corrections or {})
    if not cases or not minimums or not all(isfinite(value) for value in minimums.values()):
        raise ValueError("provide development cases and finite metric minimums")
    if corrections.keys() - minimums.keys():
        raise ValueError("corrections must refer to declared checks")

    def evaluate(candidate: str, example: str) -> tuple[float, dict]:
        selected = {}
        for result in cases[example](candidate, example):
            if result.metric_id not in minimums:
                continue
            if result.metric_id in selected:
                raise ValueError(f"ambiguous metric: {result.metric_id}")
            selected[result.metric_id] = result
        checks = {}
        for name, minimum in minimums.items():
            result = selected.get(name)
            status = result.status.value if result is not None else "missing_metric"
            value = None
            if result is not None and result.status == MetricStatus.COMPUTED:
                if result.value is not None and isfinite(result.value):
                    value = result.value
                else:
                    status = "invalid_value"
            passed = value >= minimum if value is not None else None
            checks[name] = {"status": status, "value": value, "minimum": minimum, "passed": passed}
            if passed is False and name in corrections:
                checks[name]["correction"] = corrections[name]
        return float(all(check["passed"] is True for check in checks.values())), {"checks": checks}

    return evaluate


def optimize_text(
    seed: str,
    cases: Mapping[str, CaseEvaluator],
    *,
    minimums: Mapping[str, float],
    corrections: Mapping[str, str] | None = None,
    reflection_lm: Callable[[str], str],
    max_evaluations: int,
    max_proposals: int,
) -> GEPAResult:
    """Run bounded, serial development search with a caller-supplied reflector.

    Case callbacks must be trusted and must not load confirmation data. The caller owns
    provider authorization, credentials and per-call spend and timeouts if using a live
    reflector or executor. The return value ranks candidates; it cannot approve them.
    """
    if max_evaluations <= 0 or max_proposals <= 0 or not callable(reflection_lm):
        raise ValueError("positive budgets and an explicit reflection callable are required")
    from gepa.optimize_anything import (
        EngineConfig,
        GEPAConfig,
        ReflectionConfig,
        get_log_context,
        optimize_anything,
    )

    cases = dict(cases)
    evaluate = development_evaluator(cases, minimums=minimums, corrections=corrections)
    remaining = max_evaluations
    reflections_left = max_proposals

    def bounded(candidate: str, example: str) -> tuple[float, dict]:
        nonlocal remaining
        if remaining == 0:
            raise RuntimeError("development evaluation budget exhausted inside a GEPA batch")
        remaining -= 1
        try:
            return evaluate(candidate, example)
        finally:
            # GEPA forwards oa.log() output even when stdout/stderr capture is disabled.
            get_log_context().drain()

    def reflect(feedback: str) -> str:
        nonlocal reflections_left
        if reflections_left == 0:
            raise RuntimeError("reflection call budget exhausted")
        reflections_left -= 1
        return reflection_lm(feedback)

    return optimize_anything(
        seed,
        evaluator=bounded,
        dataset=list(cases),
        config=GEPAConfig(
            engine=EngineConfig(
                max_metric_calls=max_evaluations,
                max_candidate_proposals=max_proposals,
                parallel=False,
                capture_stdio=False,
            ),
            reflection=ReflectionConfig(reflection_lm=reflect),
        ),
    )
