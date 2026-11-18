"""kestrel-composer-v0: rule-based, validity-constrained selection from candidate pools.

Deliberately minimal and rule-based. It is NOT the Kestrel method: it uses no model, does
not interpret the request, find data, or write tasks; it filters items using tags that
humans wrote in the case and pool files. It exists so that each validity constraint can be
ablated (``ComposerPolicy`` flags) against the naive template designer. Results where it beats
the template are true by construction and are not evidence for the Kestrel method.
It does not see agents, run results, or variants.
"""

from __future__ import annotations

import random
import time

from pydantic import Field

from kestrel.datasets.pool import PoolItem, TaskPool
from kestrel.designers.base import DesignContext, candidates_by_capability
from kestrel.execution.graders import OFFLINE_GRADER_KINDS
from kestrel.models import (
    Construct,
    ConstructKind,
    DesignRequest,
    EvalTask,
    EvaluationArtifact,
    GenerationRecord,
    SelectionProcedure,
)
from kestrel.models.common import StrictModel
from kestrel.validity import DEDUP_THRESHOLD, answer_leaked, dedup_tokens, jaccard, task_text

COMPOSER_VERSION = "0.1.0"


class ComposerPolicy(StrictModel):
    """Each flag is an ablatable constraint."""

    require_known_license: bool = True
    enforce_split: bool = Field(True, description="Only use items whose split matches the case.")
    exclude_recall_for_reasoning: bool = True
    exclude_answer_leakage: bool = True
    dedup_threshold: float | None = DEDUP_THRESHOLD
    require_offline_grader: bool = True
    stratify: bool = True


class KestrelComposerV0:
    name = "kestrel-composer-v0"
    version = COMPOSER_VERSION

    def __init__(self, policy: ComposerPolicy | None = None, name: str = "kestrel-composer-v0"):
        self.policy = policy or ComposerPolicy()
        self.name = name

    def _reject_reason(
        self,
        request: DesignRequest,
        cap_kind: ConstructKind,
        pool: TaskPool,
        item: PoolItem,
        task: EvalTask,
        ctx: DesignContext,
    ) -> str | None:
        p = self.policy
        lic = item.license or pool.license
        if p.require_known_license and (lic is None or lic not in ctx.license_allowlist):
            return f"license not allowlisted: {lic}"
        if p.enforce_split and item.split != request.split:
            return f"split mismatch: item={item.split} case={request.split}"
        if (
            p.exclude_recall_for_reasoning
            and cap_kind != ConstructKind.FACTUAL_RECALL
            and item.construct_kind == ConstructKind.FACTUAL_RECALL
        ):
            return "factual-recall item for non-recall capability"
        if p.exclude_answer_leakage and answer_leaked(task):
            return "reference answer leaked in prompt/context"
        if p.require_offline_grader and item.grader.kind not in OFFLINE_GRADER_KINDS:
            return f"grader not offline-executable: {item.grader.kind}"
        return None

    def compose(self, request: DesignRequest, ctx: DesignContext) -> EvaluationArtifact:
        t0 = time.perf_counter()
        rng = random.Random(f"{ctx.seed}:{request.case_id}")
        cands = candidates_by_capability(request, ctx)
        excluded: list[dict] = []
        eligible: dict[str, list[tuple[TaskPool, EvalTask]]] = {}
        for cap in request.required_capabilities:
            keep = []
            for pool, item in cands[cap.id]:
                task = pool.item_to_task(item, [f"c-{cap.id}"])
                reason = self._reject_reason(request, cap.construct_kind, pool, item, task, ctx)
                if reason:
                    excluded.append(
                        {
                            "item": f"{pool.pool_id}/{item.item_id}",
                            "capability": cap.id,
                            "reason": reason,
                        }
                    )
                else:
                    keep.append((pool, task))
            if self.policy.stratify:
                rng.shuffle(keep)
            eligible[cap.id] = keep

        # Round-robin across capabilities (stratification) with near-duplicate rejection.
        selected: list[EvalTask] = []
        seen_ids: set[str] = set()
        sources = {}
        sel_tokens: list[set[str]] = []
        queues = {k: list(v) for k, v in eligible.items()}
        while len(selected) < request.target_num_tasks and any(queues.values()):
            for cap in request.required_capabilities:
                if len(selected) >= request.target_num_tasks or not queues[cap.id]:
                    continue
                pool, task = queues[cap.id].pop(0)
                if task.task_id in seen_ids:
                    continue
                tt = dedup_tokens(task_text(task))
                thr = self.policy.dedup_threshold
                if thr is not None and any(jaccard(tt, s) >= thr for s in sel_tokens):
                    excluded.append(
                        {
                            "item": task.source.original_item_id if task.source else "",
                            "capability": cap.id,
                            "reason": "near-duplicate",
                        }
                    )
                    continue
                selected.append(task)
                seen_ids.add(task.task_id)
                sel_tokens.append(tt)
                sources[pool.pool_id] = pool.to_source()

        covered = {cid.removeprefix("c-") for t in selected for cid in t.construct_ids}
        gaps = [
            f"No valid tasks for capability '{c.id}' after validity constraints."
            for c in request.required_capabilities
            if c.id not in covered
        ]
        return EvaluationArtifact(
            case_id=request.case_id,
            title=f"Kestrel composer v0 evaluation for {request.case_id}",
            constructs=[
                Construct(
                    id=f"c-{c.id}",
                    name=c.id,
                    description=c.description,
                    capability_ids=[c.id],
                    construct_kind=c.construct_kind,
                )
                for c in request.required_capabilities
            ],
            tasks=selected,
            sources=list(sources.values()),
            selection=SelectionProcedure(
                method="validity_constrained_round_robin",
                seed=ctx.seed,
                params=self.policy.model_dump(),
                excluded=excluded,
            ),
            generation=GenerationRecord(
                designer=self.name,
                designer_version=self.version,
                wall_time_seconds=time.perf_counter() - t0,
                manual_interventions=0,
                cost_usd=0.0,
                notes="Rule-based; no LLM.",
            ),
            known_gaps=gaps,
        )
