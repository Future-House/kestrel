"""Deterministic template designer (infrastructure fixture, NOT a research baseline).

Naive selection: for each requested capability, take tag-matched pool items in file order
until a per-capability quota is met. No validity filtering (no dedup, license, split, or
recall-vs-reasoning checks). It exists to exercise the pipeline offline and to serve as
the "no validity constraints" arm against which composer constraints can be ablated.
"""

from __future__ import annotations

import time

from kestrel.designers.base import (
    DesignContext,
    DesignerInfo,
    DesignerKind,
    EvalDesigner,
    candidates_by_capability,
)
from kestrel.models import (
    Construct,
    DesignRequest,
    EvaluationArtifact,
    GenerationRecord,
    SelectionProcedure,
)


class DeterministicTemplateDesigner(EvalDesigner):
    info = DesignerInfo(
        name="deterministic-template",
        version="0.1.0",
        kind=DesignerKind.INFRASTRUCTURE_FIXTURE,
        description="Tag-matched pool items in file order; no validity filtering.",
    )

    def design(self, request: DesignRequest, ctx: DesignContext) -> EvaluationArtifact:
        t0 = time.perf_counter()
        cands = candidates_by_capability(request, ctx)
        quota = max(1, request.target_num_tasks // len(request.required_capabilities))
        tasks, sources, gaps = [], {}, []
        for cap in request.required_capabilities:
            picked = cands[cap.id][:quota]
            if not picked:
                gaps.append(f"No candidate items for capability '{cap.id}'.")
            for pool, item in picked:
                sources[pool.pool_id] = pool.to_source()
                tasks.append(pool.item_to_task(item, [f"c-{cap.id}"]))
        return EvaluationArtifact(
            case_id=request.case_id,
            title=f"Template evaluation for {request.case_id}",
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
            tasks=tasks,
            sources=list(sources.values()),
            selection=SelectionProcedure(
                method="tag_match_first_k", seed=None, params={"quota_per_capability": quota}
            ),
            generation=GenerationRecord(
                designer=self.info.name,
                designer_version=self.info.version,
                wall_time_seconds=time.perf_counter() - t0,
                manual_interventions=0,
                cost_usd=0.0,
                notes="Infrastructure fixture; not a research baseline.",
            ),
            known_gaps=gaps,
        )
