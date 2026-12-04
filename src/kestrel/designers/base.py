"""Common interface for evaluation designers.

A *designer* is any system that turns a ``DesignRequest`` into an ``EvaluationArtifact``:
the planned Kestrel builder, a coding agent, a single LLM prompt, an expert import, an
external system's output, or a rule-based fixture. ("Baseline" was the pre-M1 name.)

Information boundary (invariant 1), enforced here and in ``kestrel.bench``:

- Designers receive ``request.designer_view()``: intent, capabilities, constraints,
  acceptance criteria, and the AUT's *static* ``AgentSpec`` without its adapter handle.
- ``DesignContext`` carries candidate data and configuration only. It has no field for agent
  run results, variants/mutations, detections, or held-out tuning signals, and
  ``DesignContext.__post_init__`` rejects anything that looks like one.
- ``kestrel.bench`` runs every design before any agent or variant is executed.

A study arm that deliberately grants behavioural feedback must be declared explicitly and
checked on held-out variants; no such arm exists yet.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, fields
from enum import StrEnum
from pathlib import Path

from kestrel.datasets.pool import PoolItem, TaskPool
from kestrel.models import DesignRequest, EvaluationArtifact
from kestrel.models.common import StrictModel


class DesignerKind(StrEnum):
    EXTERNAL_SYSTEM = "external_system"
    LLM = "llm"
    EXPERT_IMPORT = "expert_import"
    KESTREL_BUILDER = "kestrel_builder"  # model-driven builder + deterministic verifier (M3)
    RECIPE_IMPORT = "recipe_import"  # a replayed + reviewed recipe artifact (M3)
    RULE_BASED = "rule_based"  # e.g. kestrel-composer-v0: no model; NOT the Kestrel method
    INFRASTRUCTURE_FIXTURE = "infrastructure_fixture"


class DesignerInfo(StrictModel):
    name: str
    version: str
    kind: DesignerKind
    description: str
    requires_network: bool = False
    requires_paid_api: bool = False
    upstream: str | None = None


@dataclass
class Availability:
    available: bool
    reason: str = ""


# Names that must never appear on a DesignContext (agent behaviour / validation signals).
DEFAULT_LICENSE_ALLOWLIST: frozenset[str] = frozenset({"CC0-1.0", "CC-BY-4.0", "MIT", "Apache-2.0"})

FORBIDDEN_CONTEXT_FIELDS = frozenset(
    {
        "agent",
        "agent_runs",
        "reference_run",
        "variants",
        "mutations",
        "detections",
        "run_results",
        "heldout_results",
        "adapter",
    }
)


@dataclass
class DesignContext:
    """Candidate data and configuration given to designers. Never agent run data."""

    pools: dict[str, TaskPool]
    work_dir: Path
    experts_dir: Path | None = None
    imports_dir: Path | None = None
    seed: int = 0
    allow_paid_api: bool = False
    license_allowlist: frozenset[str] = field(default_factory=lambda: DEFAULT_LICENSE_ALLOWLIST)

    def __post_init__(self) -> None:
        bad = {f.name for f in fields(self)} & FORBIDDEN_CONTEXT_FIELDS
        if bad:  # pragma: no cover - guards against future edits to this class
            raise TypeError(f"DesignContext must not carry agent/variant data: {sorted(bad)}")


class DesignerUnavailable(RuntimeError):
    pass


class EvalDesigner(ABC):
    info: DesignerInfo

    def availability(self, ctx: DesignContext) -> Availability:
        return Availability(True)

    def check_case(self, request: DesignRequest, ctx: DesignContext) -> Availability:
        """Per-case availability (e.g. an import file exists for this case)."""
        return self.availability(ctx)

    @abstractmethod
    def design(self, request: DesignRequest, ctx: DesignContext) -> EvaluationArtifact: ...


# ---------------------------------------------------------------- shared helpers


def request_pools(request: DesignRequest, ctx: DesignContext) -> list[TaskPool]:
    """Pools the request declares as available (``pool:<id>`` uris), in request order."""
    out = []
    for ds in request.available_datasets:
        if ds.uri.startswith("pool:"):
            pid = ds.uri.removeprefix("pool:")
            if pid in ctx.pools:
                out.append(ctx.pools[pid])
    return out


def candidates_by_capability(
    request: DesignRequest, ctx: DesignContext
) -> dict[str, list[tuple[TaskPool, PoolItem]]]:
    """Tag-match pool items to each requested capability (pool order preserved)."""
    pools = request_pools(request, ctx)
    out: dict[str, list[tuple[TaskPool, PoolItem]]] = {}
    for cap in request.required_capabilities:
        tags = set(cap.tags) | {cap.id}
        out[cap.id] = [(p, it) for p in pools for it in p.items if tags & set(it.tags)]
    return out
