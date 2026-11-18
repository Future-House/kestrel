"""Adapters for the composer, expert imports, and systems that cannot run here."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from kestrel.composer.v0 import ComposerPolicy, KestrelComposerV0
from kestrel.designers.base import (
    Availability,
    DesignContext,
    DesignerInfo,
    DesignerKind,
    DesignerUnavailable,
    EvalDesigner,
)
from kestrel.models import (
    DataSource,
    DesignRequest,
    EvalTask,
    EvaluationArtifact,
    GenerationRecord,
    GraderKind,
    GraderSpec,
    SourceRef,
)


class ComposerV0Designer(EvalDesigner):
    def __init__(self, policy: ComposerPolicy | None = None, name: str = "kestrel-composer-v0"):
        self.composer = KestrelComposerV0(policy, name=name)
        self.info = DesignerInfo(
            name=name,
            version=self.composer.version,
            kind=DesignerKind.RULE_BASED,
            description=(
                "Rule-based filter over human-tagged pools (no model); not the Kestrel method."
            ),
        )

    def design(self, request: DesignRequest, ctx: DesignContext) -> EvaluationArtifact:
        return self.composer.compose(request, ctx)


# ---------------------------------------------------------------- expert import (arm X)


def _find_case_file(directory: Path | None, case_id: str) -> Path | None:
    if directory is None:
        return None
    for ext in (".yaml", ".yml", ".json"):
        p = directory / f"{case_id}{ext}"
        if p.exists():
            return p
    return None


class ExpertImportDesigner(EvalDesigner):
    """Imports a manually curated evaluation from ``<experts_dir>/<case_id>.yaml``.

    Two task forms are accepted: full ``EvalTask`` objects, or ``{pool_item: "<pool>/<item>",
    construct_ids: [...]}`` references to suite pool items (preserving their grading).
    """

    info = DesignerInfo(
        name="expert-import",
        version="0.1.0",
        kind=DesignerKind.EXPERT_IMPORT,
        description="Manually curated evaluation imported from a file (no generation).",
    )

    def availability(self, ctx: DesignContext) -> Availability:
        return Availability(False, "import-only: available for cases with an expert file")

    def check_case(self, request: DesignRequest, ctx: DesignContext) -> Availability:
        p = _find_case_file(ctx.experts_dir, request.case_id)
        return Availability(p is not None, "" if p else f"no expert file for {request.case_id}")

    def design(self, request: DesignRequest, ctx: DesignContext) -> EvaluationArtifact:
        path = _find_case_file(ctx.experts_dir, request.case_id)
        if path is None:
            raise DesignerUnavailable(f"no expert file for {request.case_id}")
        raw: dict[str, Any] = yaml.safe_load(path.read_text())
        tasks: list[EvalTask] = []
        sources: dict[str, DataSource] = {
            s["source_id"]: DataSource(**s) for s in raw.pop("sources", [])
        }
        for t in raw.pop("tasks", []):
            if "pool_item" in t:
                pool_id, item_id = t["pool_item"].split("/", 1)
                pool = ctx.pools[pool_id]
                item = next(i for i in pool.items if i.item_id == item_id)
                tasks.append(pool.item_to_task(item, t.get("construct_ids", [])))
                sources[pool.pool_id] = pool.to_source()
            else:
                tasks.append(EvalTask.model_validate(t))
        gen = raw.pop("generation", {})
        return EvaluationArtifact.model_validate(
            {
                **raw,
                "case_id": request.case_id,
                "tasks": [t.model_dump() for t in tasks],
                "sources": [s.model_dump() for s in sources.values()],
                "generation": {
                    "designer": self.info.name,
                    "designer_version": self.info.version,
                    **gen,
                },
            }
        )


# ---------------------------------------------------------------- Benchmark-Agent (arm P)


def benchmark_agent_user_query(request: DesignRequest) -> dict[str, Any]:
    """Translate a DesignRequest into Benchmark-Agent's user-query JSON.

    Benchmark-Agent accepts only ``{id, description, target_size}``; everything else is
    folded into ``description``. Its datasets come from its own dataset cards, not from
    Kestrel pools, so it does NOT see equivalent candidate data (record this asymmetry).
    """
    lines = [request.intent, "", "Capabilities to measure:"]
    lines += [f"- {c.id}: {c.description}" for c in request.required_capabilities]
    if request.desired_properties:
        lines += ["", "Desired properties:", *[f"- {p}" for p in request.desired_properties]]
    if request.constraints:
        lines += ["", "Constraints:", *[f"- {c}" for c in request.constraints]]
    lines += ["", f"Agent under evaluation: {request.agent.summary}"]
    return {
        "id": request.case_id,
        "description": "\n".join(lines),
        "target_size": request.target_num_tasks,
    }


def import_benchmark_agent_output(path: Path, request: DesignRequest) -> EvaluationArtifact:
    """Normalize Benchmark-Agent's ``evaluation.json`` (verified schema at commit 3ceca32):
    a list of ``{subtask_id, dataset_id, idx, id, sample}`` records. The export carries no
    grading method, license, or dataset revision, so those are recorded as unknown."""
    records = json.loads(path.read_text())
    tasks, sources = [], {}
    for r in records:
        sample = r.get("sample") or {}
        inp, outp = sample.get("input", {}), sample.get("output", {})
        ds = str(r.get("dataset_id", "unknown"))
        sources[ds] = DataSource(
            source_id=f"benchmark-agent:{ds}",
            kind="benchmark_agent_card",
            uri=f"benchmark-agent-card:{ds}",
        )
        prompt = inp.get("question") or inp.get("prompt") or json.dumps(inp, sort_keys=True)
        ctx = {k: v for k, v in inp.items() if k not in {"question", "prompt"}}
        options = inp.get("options") if isinstance(inp.get("options"), list) else None
        reference = outp.get("answer", outp) if isinstance(outp, dict) else outp
        tasks.append(
            EvalTask(
                construct_ids=[str(r.get("subtask_id", ""))],
                prompt=str(prompt),
                context=ctx,
                options=options,
                reference=reference,
                grader=GraderSpec(kind=GraderKind.UNKNOWN, preserves_source_semantics=None),
                source=SourceRef(
                    source_id=f"benchmark-agent:{ds}",
                    original_item_id=str(r.get("id", r.get("idx"))),
                ),
            )
        )
    return EvaluationArtifact(
        case_id=request.case_id,
        title=f"Benchmark-Agent output for {request.case_id}",
        tasks=tasks,
        sources=list(sources.values()),
        generation=GenerationRecord(
            designer="benchmark-agent",
            designer_version="3ceca32",
            notes=f"Imported from {path.name}; run externally. Grading method not exported.",
        ),
        known_gaps=[
            "Benchmark-Agent export lacks grading method, licenses, and dataset revisions."
        ],
    )


class BenchmarkAgentDesigner(EvalDesigner):
    """Benchmark-Agent requires paid LLM calls and its own dataset cards, so Kestrel does
    not invoke it. Runs are performed externally (with approval) from queries produced by
    ``kestrel designers prepare benchmark-agent`` and imported from
    ``<imports_dir>/benchmark-agent/<case_id>/evaluation.json``."""

    info = DesignerInfo(
        name="benchmark-agent",
        version="3ceca32",
        kind=DesignerKind.EXTERNAL_SYSTEM,
        description="Benchmark Everything Everywhere All at Once (Shiyun-x/Benchmark-Agent).",
        requires_network=True,
        requires_paid_api=True,
        upstream="https://github.com/Shiyun-x/Benchmark-Agent",
    )

    def _import_path(self, request: DesignRequest, ctx: DesignContext) -> Path | None:
        if ctx.imports_dir is None:
            return None
        p = ctx.imports_dir / "benchmark-agent" / request.case_id / "evaluation.json"
        return p if p.exists() else None

    def availability(self, ctx: DesignContext) -> Availability:
        return Availability(
            False, "import-only: available for cases with an imported evaluation.json"
        )

    def check_case(self, request: DesignRequest, ctx: DesignContext) -> Availability:
        if self._import_path(request, ctx):
            return Availability(True)
        return Availability(
            False,
            "Not run by Kestrel: requires paid LLM API calls (litellm==1.55.0 pin) and its own "
            "dataset cards; no imported evaluation.json for this case. Repository has no LICENSE "
            "file (setup.cfg declares MIT).",
        )

    def design(self, request: DesignRequest, ctx: DesignContext) -> EvaluationArtifact:
        path = self._import_path(request, ctx)
        if path is None:
            raise DesignerUnavailable(self.check_case(request, ctx).reason)
        return import_benchmark_agent_output(path, request)


# ---------------------------------------------------------------- unsupported systems


class UnsupportedDesigner(EvalDesigner):
    def __init__(self, info: DesignerInfo, reason: str):
        self.info = info
        self.reason = reason

    def availability(self, ctx: DesignContext) -> Availability:
        return Availability(False, self.reason)

    def design(self, request: DesignRequest, ctx: DesignContext) -> EvaluationArtifact:
        raise DesignerUnavailable(self.reason)


AUTOSCIBENCH = UnsupportedDesigner(
    DesignerInfo(
        name="autoscibench",
        version="arXiv:2610.05140v1",
        kind=DesignerKind.EXTERNAL_SYSTEM,
        description="AutoSciBench (Kim et al., Genentech/KAIST).",
        requires_paid_api=True,
        upstream="https://arxiv.org/abs/2610.05140",
    ),
    "No public implementation found (no code link in arXiv v1 PDF; GitHub search empty; "
    "checked 2026-11-16). Re-check before experiments.",
)

EVALBUILDER = UnsupportedDesigner(
    DesignerInfo(
        name="evalbuilder",
        version="e441d19",
        kind=DesignerKind.EXTERNAL_SYSTEM,
        description="EvalBuilder harness (huaishengzhu/EvalBuilder).",
        requires_network=True,
        requires_paid_api=True,
        upstream="https://github.com/huaishengzhu/EvalBuilder",
    ),
    "Different problem formulation (cheap proxy for an existing expensive benchmark, judged by "
    "rank preservation); requires OpenCode CLI, Anthropic-compatible endpoints, and real "
    "candidate-model trajectories. No LICENSE file. Not adapted.",
)


# ---------------------------------------------------------------- recipe import (M3)


class RecipeImportDesigner(EvalDesigner):
    """Imports a recipe-built artifact from ``<imports_dir>/recipe/<case_id>/artifact.json``
    (written by ``kestrel recipe replay`` and, where needed, approved with ``kestrel review``).

    The artifact keeps its ``review`` record; ``bench`` applies the review gate and re-replays
    the recipe offline for ``repro.recipe_replay_reproducible`` when ``--hf-cache`` is given.
    """

    info = DesignerInfo(
        name="recipe-import",
        version="0.1.0",
        kind=DesignerKind.RECIPE_IMPORT,
        description="Recipe-built artifact (replayed, verified, reviewed) imported from a file.",
    )

    def _path(self, request: DesignRequest, ctx: DesignContext) -> Path | None:
        if ctx.imports_dir is None:
            return None
        p = ctx.imports_dir / "recipe" / request.case_id / "artifact.json"
        return p if p.exists() else None

    def availability(self, ctx: DesignContext) -> Availability:
        return Availability(False, "import-only: available for cases with a recipe artifact")

    def check_case(self, request: DesignRequest, ctx: DesignContext) -> Availability:
        p = self._path(request, ctx)
        return Availability(p is not None, "" if p else f"no recipe artifact for {request.case_id}")

    def design(self, request: DesignRequest, ctx: DesignContext) -> EvaluationArtifact:
        p = self._path(request, ctx)
        if p is None:
            raise DesignerUnavailable(f"no recipe artifact for {request.case_id}")
        art = EvaluationArtifact.model_validate_json(p.read_text(encoding="utf-8"))
        if art.case_id != request.case_id:
            raise ValueError(f"{p}: artifact is for case {art.case_id!r}, not {request.case_id!r}")
        if art.recipe is None:
            raise ValueError(f"{p}: not a recipe-built artifact (no recipe)")
        if art.recipe.uri and not Path(art.recipe.uri).is_absolute():
            uri = str((p.parent / art.recipe.uri).resolve())
            art = art.model_copy(update={"recipe": art.recipe.model_copy(update={"uri": uri})})
        return art
