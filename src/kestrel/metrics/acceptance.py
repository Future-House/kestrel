"""Compile a request's acceptance criteria into metrics.

- A criterion with a structured ``check`` becomes a deterministic metric ``accept.<id>``
  (1.0 = met, 0.0 = not met; ``not_applicable`` if the check cannot be evaluated, e.g. the
  underlying metric was not computed).
- A criterion without a check needs human judgment: ``missing_label`` unless an expert label
  ``accept.<id>`` exists. Kestrel never guesses whether a free-text criterion is met.
- ``accept.criteria_met_rate`` summarizes the criteria that could be evaluated.
"""

from __future__ import annotations

import operator
from typing import Any

from kestrel.metrics.base import Dimension, Metric, MetricContext
from kestrel.models import (
    AcceptanceCriterion,
    CheckKind,
    DesignRequest,
    EvalTask,
    MetricStatus,
    MetricTier,
)

_OPS = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt, "==": operator.eq}
ACCEPT_PREFIX = "accept."


def _task_field(task: EvalTask, dotted: str) -> Any:
    if dotted.startswith("context."):
        return task.context.get(dotted.removeprefix("context."))
    obj: Any = task
    for part in dotted.split("."):
        obj = obj.get(part) if isinstance(obj, dict) else getattr(obj, part, None)
    return obj


def _matches(task: EvalTask, where: dict[str, Any]) -> bool:
    for key, want in where.items():
        got = _task_field(task, key)
        if isinstance(got, list):
            if want not in got:
                return False
        elif got is None:
            if want is not None:
                return False
        elif str(got) != str(want):
            return False
    return True


class AcceptanceCriterionMetric(Metric):
    dimension, tier, method, version = (
        Dimension.CONSTRUCT_VALIDITY,
        MetricTier.USER,
        "objective",
        "1",
    )

    def __init__(self, criterion: AcceptanceCriterion):
        self.criterion = criterion
        self.id = f"{ACCEPT_PREFIX}{criterion.id}"
        if criterion.check is None:
            self.method = "expert"

    def compute(self, ctx: MetricContext):
        c = self.criterion
        if c.check is None:
            if self.id in ctx.expert_labels:
                return self.ok(ctx.expert_labels[self.id], c.description, source=c.source)
            return self.result(
                MetricStatus.MISSING_LABEL,
                None,
                f"needs expert judgment (no structured check): {c.description}",
            )
        ok, detail, evidence = self._check(ctx)
        if ok is None:
            return self.na(detail)
        return self.ok(1.0 if ok else 0.0, f"{c.description} | {detail}", **evidence)

    def _check(self, ctx: MetricContext) -> tuple[bool | None, str, dict]:
        chk = self.criterion.check
        assert chk is not None and ctx.artifact is not None
        tasks = ctx.artifact.tasks
        k = chk.kind
        if k == CheckKind.METRIC_THRESHOLD:
            r = ctx.prior.get(chk.metric or "")
            if r is None or r.status != MetricStatus.COMPUTED or r.value is None:
                status = r.status if r else "not computed yet"
                return None, f"{chk.metric} unavailable ({status})", {}
            ok = _OPS[chk.op or ">="](r.value, float(chk.value))
            return ok, f"{chk.metric}={r.value:.3g} {chk.op} {chk.value}", {"observed": r.value}
        if k == CheckKind.MIN_TASKS:
            return len(tasks) >= int(chk.value), f"{len(tasks)} tasks >= {chk.value}", {}
        if k == CheckKind.MAX_TASKS:
            return len(tasks) <= int(chk.value), f"{len(tasks)} tasks <= {chk.value}", {}
        if k == CheckKind.MIN_TASKS_PER_CAPABILITY:
            cmap = {c.id: set(c.capability_ids) for c in ctx.artifact.constructs}
            if not any(cmap.values()):
                return None, "artifact does not map constructs to capabilities", {}
            counts = {
                cap.id: sum(
                    any(cap.id in cmap.get(cid, set()) for cid in t.construct_ids) for t in tasks
                )
                for cap in ctx.request.required_capabilities
            }
            ok = all(n >= int(chk.value) for n in counts.values())
            return ok, f"per-capability counts {counts} >= {chk.value}", {"counts": counts}
        if k == CheckKind.ALLOWED_GRADER_KINDS:
            bad = sorted({t.grader.kind.value for t in tasks} - set(chk.value or []))
            return not bad, f"disallowed grader kinds: {bad}", {"disallowed": bad}
        if k == CheckKind.ALLOWED_LICENSES:
            srcs = ctx.artifact.source_by_id()
            used = {
                srcs[t.source.source_id].license
                for t in tasks
                if t.source and t.source.source_id in srcs
            }
            bad = sorted(str(x) for x in used - set(chk.value or []))
            return not bad, f"disallowed licenses: {bad}", {"disallowed": bad}
        if k == CheckKind.REQUIRED_FAMILIES:
            missing = sorted(set(chk.value or []) - {t.family for t in tasks})
            return not missing, f"missing families: {missing}", {"missing": missing}
        if k == CheckKind.TASK_PREDICATE_COUNT:
            n = sum(_matches(t, chk.where) for t in tasks)
            need = int(chk.value if chk.value is not None else 1)
            return n >= need, f"{n} tasks match {chk.where} (need >= {need})", {"matching": n}
        return None, f"unsupported check {k}", {}  # pragma: no cover


class CriteriaMetRate(Metric):
    id, dimension, tier = (
        "accept.criteria_met_rate",
        Dimension.CONSTRUCT_VALIDITY,
        MetricTier.USER,
    )

    def __init__(self, criterion_metric_ids: list[str]):
        self.ids = criterion_metric_ids

    def compute(self, ctx: MetricContext):
        rs = [ctx.prior[i] for i in self.ids if i in ctx.prior]
        done = [r for r in rs if r.status == MetricStatus.COMPUTED and r.value is not None]
        if not done:
            return self.na("no acceptance criterion could be evaluated")
        met = [r.metric_id for r in done if r.value >= 1.0]
        return self.ok(
            len(met) / len(done),
            f"{len(met)}/{len(done)} evaluable criteria met; "
            f"{len(rs) - len(done)} need labels or are not applicable",
            met=met,
            not_met=[r.metric_id for r in done if r.value < 1.0],
            unevaluated=[r.metric_id for r in rs if r not in done],
        )


def acceptance_metrics(request: DesignRequest) -> list[Metric]:
    ms: list[Metric] = [AcceptanceCriterionMetric(c) for c in request.acceptance_criteria]
    if ms:
        ms.append(CriteriaMetRate([m.id for m in ms]))
    return ms
