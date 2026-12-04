"""Development-only feedback packet (``kestrel.dev_feedback/v1``).

Projects a ``BenchRun`` down to development cases, development variants, and
declared non-heldout metrics so an external proposer or coding agent can inspect
development failures without seeing held-out cases, held-out variants, raw
reference answers, or unreviewed metric evidence payloads.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Literal

from pydantic import Field

from kestrel.models.common import Split, StrictModel
from kestrel.models.results import MetricStatus
from kestrel.models.run import BenchRun

DEV_FEEDBACK_SCHEMA_VERSION = "kestrel.dev_feedback/v1"


class DevFeedbackMetric(StrictModel):
    """One released development metric value; omits raw ``evidence`` payloads."""

    metric_id: str
    dimension: str
    status: str
    value: float | None = None
    detail: str = ""


class DevFeedbackDetection(StrictModel):
    """One development-split variant detection outcome (no raw outputs or answers)."""

    variant_id: str
    kind: str
    expected_direction: str
    relevant: bool
    n_paired_tasks: int
    effect: float | None = None
    outcome: str
    detected: bool | None = None
    false_alarm: bool | None = None
    threshold: float


class DevFeedbackDesigner(StrictModel):
    status: str
    reason: str | None = None
    metrics: list[DevFeedbackMetric] = Field(default_factory=list)
    dev_detections: list[DevFeedbackDetection] = Field(default_factory=list)
    resource_usage: dict[str, float | int | None] = Field(default_factory=dict)


class DevFeedbackCase(StrictModel):
    case_id: str
    area: str = ""
    domain: str = ""
    designers: dict[str, DevFeedbackDesigner] = Field(default_factory=dict)


class DevFeedbackPacket(StrictModel):
    """Split-safe development feedback packet for external proposers and optimizers."""

    schema_version: str = DEV_FEEDBACK_SCHEMA_VERSION
    source_run_id: str
    suite_id: str
    split: Literal["dev"] = "dev"
    created: str = Field(default_factory=lambda: dt.datetime.now(dt.UTC).isoformat())
    withheld: list[str] = Field(default_factory=list)
    cases: list[DevFeedbackCase] = Field(default_factory=list)


def _is_heldout_metric(metric_id: str) -> bool:
    return "heldout" in metric_id.casefold()


def build_dev_feedback(
    run: BenchRun,
    *,
    case_ids: Sequence[str] | None = None,
    designers: Sequence[str] | None = None,
    metrics: Sequence[str] | None = None,
) -> DevFeedbackPacket:
    """Build a strictly dev-only feedback packet from ``run``.

    Held-out cases, held-out variant detections, held-out metrics, raw agent
    responses, and ``MetricResult.evidence`` payloads are always excluded and
    never named in ``withheld``.
    """
    dev_case_ids = [cid for cid, info in run.suite.cases.items() if info.split == Split.DEV]
    heldout_case_count = sum(
        1 for info in run.suite.cases.values() if info.split != Split.DEV
    )
    if case_ids is not None:
        wanted_cases = set(case_ids)
        non_dev_requested = [
            cid
            for cid in wanted_cases
            if cid in run.suite.cases and run.suite.cases[cid].split != Split.DEV
        ]
        if non_dev_requested:
            raise ValueError("dev feedback cannot include non-dev cases")
        dev_case_ids = [cid for cid in dev_case_ids if cid in wanted_cases]
    if not dev_case_ids:
        raise ValueError(f"run {run.run_id!r} contains no dev cases to export")

    allowed_designers = set(designers) if designers is not None else None
    allowed_metrics = set(metrics) if metrics is not None else None
    if allowed_metrics and any(_is_heldout_metric(m) for m in allowed_metrics):
        raise ValueError("dev feedback cannot release held-out metrics")

    outcomes_by_key = {(o.case_id, o.designer): o for o in run.outcomes}
    heldout_det_count = 0
    heldout_metric_count = 0
    evidence_dropped = 0
    packet_cases: list[DevFeedbackCase] = []

    for cid in dev_case_ids:
        cinfo = run.suite.cases[cid]
        case_designers: dict[str, DevFeedbackDesigner] = {}
        designer_names = [
            o.designer
            for o in run.outcomes
            if o.case_id == cid and (allowed_designers is None or o.designer in allowed_designers)
        ]
        for dname in designer_names:
            outcome = outcomes_by_key[(cid, dname)]
            raw_metrics = run.metrics.get(cid, {}).get(dname, [])
            released_metrics: list[DevFeedbackMetric] = []
            resource_usage: dict[str, float | int | None] = {
                "wall_time_seconds": outcome.wall_time_seconds,
            }
            for m in raw_metrics:
                if _is_heldout_metric(m.metric_id):
                    heldout_metric_count += 1
                    continue
                if m.evidence:
                    evidence_dropped += 1
                if m.metric_id in {
                    "eff.cost_usd",
                    "eff.wall_time_seconds",
                    "eff.manual_interventions",
                    "aut.cost_usd",
                    "aut.total_tokens",
                    "aut.elapsed_seconds",
                }:
                    resource_usage[m.metric_id] = (
                        m.value if m.status == MetricStatus.COMPUTED else None
                    )
                if allowed_metrics is not None and m.metric_id not in allowed_metrics:
                    continue
                released_metrics.append(
                    DevFeedbackMetric(
                        metric_id=m.metric_id,
                        dimension=m.dimension,
                        status=m.status.value,
                        value=m.value if m.status == MetricStatus.COMPUTED else None,
                        detail=m.detail,
                    )
                )

            raw_dets = run.detections.get(cid, {}).get(dname, [])
            dev_dets: list[DevFeedbackDetection] = []
            for d in raw_dets:
                if d.split != Split.DEV:
                    heldout_det_count += 1
                    continue
                dev_dets.append(
                    DevFeedbackDetection(
                        variant_id=d.variant_id,
                        kind=d.kind.value,
                        expected_direction=d.expected_direction.value,
                        relevant=d.relevant,
                        n_paired_tasks=d.n_paired_tasks,
                        effect=d.effect,
                        outcome=d.outcome.value,
                        detected=d.detected,
                        false_alarm=d.false_alarm,
                        threshold=d.threshold,
                    )
                )

            case_designers[dname] = DevFeedbackDesigner(
                status=outcome.status.value,
                reason=outcome.reason,
                metrics=released_metrics,
                dev_detections=dev_dets,
                resource_usage=resource_usage,
            )

        packet_cases.append(
            DevFeedbackCase(
                case_id=cid,
                area=cinfo.area,
                domain=cinfo.domain,
                designers=case_designers,
            )
        )

    withheld = [
        "raw agent responses, prompts, references, and sealed review records",
    ]
    if heldout_case_count:
        withheld.append(f"{heldout_case_count} non-dev case(s)")
    if heldout_det_count:
        withheld.append(f"{heldout_det_count} non-dev variant detection(s)")
    if heldout_metric_count:
        withheld.append(f"{heldout_metric_count} held-out metric result(s)")
    if evidence_dropped:
        withheld.append(f"raw metric evidence payloads from {evidence_dropped} metric(s)")

    return DevFeedbackPacket(
        source_run_id=run.run_id,
        suite_id=run.suite.suite_id,
        withheld=withheld,
        cases=packet_cases,
    )
