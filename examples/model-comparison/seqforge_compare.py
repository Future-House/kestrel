"""Read the JSON that ``seqforge study compare`` writes into a Kestrel model comparison.

Use it with ``kestrel compare-models --importer seqforge_compare:read``.
"""

from __future__ import annotations

import json
from itertools import combinations
from statistics import fmean
from typing import Any

from kestrel.reports.model_comparison import (
    Arm,
    Bootstrap,
    CaseResult,
    DifferenceCounts,
    Measure,
    ModelComparison,
    Reported,
    ReportedMeasure,
)

MEASURES = {
    "strict": "strict disagreement",
    "meaning": "semantic disagreement",
}
#: Parameter counts from the model cards on Hugging Face, read 2026-12-22. A model without an entry
#: is reported without a size. No published count was found for GPT-6 Sol or GPT-6 Luna.
SIZES = {
    "deepseek-ai/DeepSeek-V4.1-Flash-1214": "552B backbone, 8B/16B active",
    "Qwen/Qwen4-35B-A3B": "35B, 3B active",
    "thinkingmachines/inkling-2-small": "594B, 17B active",
}
COST_BASIS = "first-paid cost including provider prompt-cache discounts"


def _cost(study: dict[str, Any]) -> float | None:
    """The mean over replicates, or ``None`` when any replicate's cost is unknown."""
    costs = study.get("first_cost_usd") or [None]
    return None if any(cost is None for cost in costs) else fmean(costs)


def _measured(source: dict[str, Any]) -> list[str]:
    """The measures the file holds. One that only some arms have is an error, not an omission."""
    arms = [arm for arm in source["arms"].values() if arm.get("studies")]
    found = [name for name in MEASURES if any(name in arm for arm in arms)]
    for name in found:
        if not all(name in arm for arm in arms):
            raise ValueError(f"only some arms report {name!r}")
    return found


def _writer(arm: dict[str, Any]) -> str:
    return arm["models"].get("writer", "")


def _label(name: str, source: dict[str, Any]) -> str:
    """The writer's full model name, or the arm's own name when two arms share a writer."""
    writers = [_writer(arm) for arm in source["arms"].values()]
    writer = _writer(source["arms"][name])
    return writer.rsplit("/", 1)[-1] if writer and writers.count(writer) == 1 else name


def _arm(name: str, source: dict[str, Any], measures: list[str]) -> Arm:
    said, reference = source["arms"][name], source["arms"][source["reference"]]
    studies = said.get("studies") or {}
    runs, reference_runs = len(said["passes"]), len(reference["passes"])
    # The reference is compared with itself, each other arm with every reference replicate.
    pairs = (
        len(list(combinations(range(runs), 2)))
        if name == source["reference"]
        else runs * reference_runs
    )
    return Arm(
        id=name,
        label=_label(name, source),
        size=next((s for m, s in SIZES.items() if _writer(said).endswith(m)), None),
        models=said["models"],
        replicates=runs,
        cases={
            study: CaseResult(values={m: row[m] for m in measures}, cost_usd=_cost(row))
            for study, row in studies.items()
        },
        missing={study: ", ".join(endings) for study, endings in said["missing"].items()},
        replicate_noise={m: said[m]["repeat_disagreement"] for m in measures if m in said},
        differences=DifferenceCounts(counts=said["differences"], comparisons=pairs * len(studies))
        if studies and "differences" in said
        else None,
        reported=Reported(
            cost_per_case_usd=said.get("first_cost_usd_per_study"),
            measures={
                m: ReportedMeasure(
                    value=said[m]["disagreement"],
                    excess=said[m]["excess"],
                    interval=said[m]["excess_interval"],
                    non_inferior=said[m].get("non_inferior"),
                )
                for m in measures
                if m in said
            },
        ),
    )


def read(raw: bytes) -> ModelComparison:
    """Read one comparison, keeping seqforge's own results so that Kestrel can check them."""
    source = json.loads(raw)
    measures = _measured(source)
    notes = [
        "One case is one study. A value is the share of the claims compared that two readings give "
        "differently, averaged over pairs of replicates.",
        "Strict disagreement compares ontology ids when both values have them, then numbers, then "
        "words without case, spacing or punctuation. "
        "Semantic disagreement does not count values that a judge model finds to mean the same.",
        "A reading that one side refused counts as disagreement on every claim and adds no kind of "
        "difference.",
    ]
    if judge := source.get("judge"):
        notes.append(
            f"The model {judge['model']} judged which reworded values mean the same. The kind "
            "reworded counts toward strict disagreement only."
        )
    else:
        notes.append("No judge ran, so semantic disagreement was not measured.")
    return ModelComparison(
        title="Writer model comparison",
        reference=source["reference"],
        cases=source["studies"],
        measures=[Measure(id=m, label=MEASURES[m]) for m in measures],
        margin=source["margin"],
        bootstrap=Bootstrap(**source["bootstrap"]),
        cost_basis=COST_BASIS,
        arms=[_arm(name, source, measures) for name in source["arms"]],
        notes=notes,
    )
