"""Summarize repeated agent runs. Does not launch an AUT."""

from __future__ import annotations

import json
import re
import statistics
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from kestrel.models.batch import BatchItem, BatchRun, GroupStats, ScalarStats
from kestrel.models.results import AgentRunResult, MetricStatus
from kestrel.usage.aggregate import token_subtotal

GROUPED_RUN_GLOB = "projects/*/experiments/*/runs/*"


def new_experiment_run(
    root: Path, project: str, experiment: str, run: str | None, *, registration: Path | None = None
) -> Path:
    """Reserve a never-reused acquisition directory, using UTC when no ID is supplied."""
    ids = (project, experiment) if run is None else (project, experiment, run)
    if not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", x) for x in ids):
        raise ValueError("Project, experiment and run IDs must be plain slug identifiers")
    runs_dir = root.resolve() / "projects" / project / "experiments" / experiment / "runs"
    name = run if run is not None else datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dest = runs_dir / name
    if dest.resolve() != dest:
        raise ValueError("Experiment run path must not traverse symlinks")
    if run is not None and dest.exists():
        raise FileExistsError(dest)
    if registration is not None:
        payload = registration.read_bytes()
        if not isinstance(json.loads(payload), dict):
            raise ValueError("Experiment registration must be a JSON object")
        pinned = runs_dir.parent / "registration.json"
        if pinned.resolve() != pinned:
            raise ValueError("Experiment registration must not be a symlink")
        pinned.parent.mkdir(parents=True, exist_ok=True)
        try:
            with pinned.open("xb") as stream:
                stream.write(payload)
        except FileExistsError:
            if pinned.read_bytes() != payload:
                raise ValueError("Registration differs; use a new experiment ID") from None
    index = 1
    while True:
        dest = runs_dir / (name if index == 1 else f"{name}-{index:02d}")
        if dest.resolve() != dest:
            raise ValueError("Experiment run path must not traverse symlinks")
        try:
            dest.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            if run is not None:
                raise
            index += 1
        else:
            return dest


def grouped_harvest_attempts(root: Path, harvest: Path) -> Path | None:
    """Find the attempts directory for a managed in-progress harvest."""
    root, harvest = root.resolve(), harvest.resolve()
    if not harvest.is_relative_to(root):
        return None
    parts = harvest.relative_to(root).parts
    if len(parts) > 8 and parts[:8:2] == ("projects", "experiments", "runs", "attempts") and (
        parts[7] == "harvests"
    ):
        return root.joinpath(*parts[:7])
    return None


def scalar_stats(values: Sequence[float | None]) -> ScalarStats:
    present = [float(v) for v in values if v is not None]
    missing = len(values) - len(present)
    if not present:
        return ScalarStats(n=0, n_missing=missing)
    lo = min(present)
    hi = max(present)
    return ScalarStats(
        n=len(present),
        n_missing=missing,
        mean=sum(present) / len(present),
        stdev=statistics.stdev(present) if len(present) >= 2 else None,
        min=lo,
        max=hi,
        range=(hi - lo) if len(present) >= 2 else 0.0,
    )


SKIPPED_PREFIX = "skipped_"


def batch_stop_reason(
    item: BatchItem,
    *,
    spent: float,
    max_batch_usd: float | None,
    stop_on_incomplete: bool,
) -> str | None:
    """Whether remaining replicates should be skipped. Unknown cost is not under-budget."""
    if stop_on_incomplete and item.status == "incomplete":
        return "incomplete"
    if max_batch_usd is None:
        return None
    if item.cost_amount is None:
        return "cost_unposted"
    if spent + item.cost_amount >= max_batch_usd:
        return "max_batch_usd"
    return None


def skipped_item(
    *,
    artifact: str,
    artifact_id: str,
    case_id: str | None,
    replicate: int,
    reason: str,
) -> BatchItem:
    return BatchItem(
        artifact=artifact,
        artifact_id=artifact_id,
        case_id=case_id,
        replicate=replicate,
        status=f"{SKIPPED_PREFIX}{reason}",
        incomplete_reason=reason,
    )


def item_from_result(
    result: AgentRunResult,
    *,
    artifact: str,
    case_id: str | None,
    replicate: int,
    complete_log: str | None = None,
    result_path: str | None = None,
    file_json_score: float | None = None,
    file_json_passed: bool | None = None,
    file_json_status: MetricStatus | None = None,
) -> BatchItem:
    usage = result.usage
    tokens = usage.tokens if usage is not None else None
    cost = usage.cost.amount if usage is not None and usage.cost is not None else None
    subtotal = token_subtotal(tokens) if tokens is not None else None
    return BatchItem(
        artifact=artifact,
        artifact_id=result.artifact_id,
        case_id=case_id,
        replicate=replicate,
        status=result.status.value,
        mean_score=result.mean_score(),
        file_json_score=file_json_score,
        file_json_passed=file_json_passed,
        file_json_status=file_json_status,
        cost_amount=cost,
        input_tokens=(
            float(tokens.input) if tokens is not None and tokens.input is not None else None
        ),
        output_tokens=(
            float(tokens.output) if tokens is not None and tokens.output is not None else None
        ),
        token_subtotal=float(subtotal) if subtotal is not None else None,
        elapsed_seconds=usage.elapsed_seconds if usage is not None else None,
        complete_log=complete_log,
        result_path=result_path,
        incomplete_reason=result.incomplete_reason,
    )


def summarize_batch(
    items: Sequence[BatchItem],
    *,
    repeats: int,
    max_batch_usd: float | None = None,
    stopped_reason: str | None = None,
    require_handoff: bool = False,
    max_replacement_attempts: int = 0,
) -> BatchRun:
    grouped: dict[str, list[BatchItem]] = defaultdict(list)
    for item in items:
        grouped[item.case_id or item.artifact_id].append(item)
    groups: list[GroupStats] = []
    for key in sorted(grouped):
        rows = grouped[key]
        executed = [row for row in rows if not row.status.startswith(SKIPPED_PREFIX)]
        scores = [row.file_json_score for row in executed]
        present = [v for v in scores if v is not None]
        passed = [row.file_json_passed for row in executed]
        passed_present = [v for v in passed if v is not None]
        groups.append(
            GroupStats(
                key=key,
                n=len(executed),
                score=scalar_stats([row.mean_score for row in executed]),
                file_json_score=scalar_stats(scores),
                cost_amount=scalar_stats([row.cost_amount for row in executed]),
                token_subtotal=scalar_stats([row.token_subtotal for row in executed]),
                elapsed_seconds=scalar_stats([row.elapsed_seconds for row in executed]),
                n_distinct_file_json_scores=len(set(present)) if present else None,
                file_json_outcomes_agree=(
                    len(set(passed_present)) == 1 if passed_present else None
                ),
            )
        )
    known_costs = [row.cost_amount for row in items if row.cost_amount is not None]
    return BatchRun(
        repeats=repeats,
        require_handoff=require_handoff,
        max_replacement_attempts=max_replacement_attempts,
        max_batch_usd=max_batch_usd,
        spent_usd=sum(known_costs) if known_costs else None,
        stopped_reason=stopped_reason,
        items=list(items),
        groups=groups,
    )
