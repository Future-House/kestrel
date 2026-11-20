"""Kestrel Design Bench suites: a manifest, design-request cases, task pools, AUT, variants."""

from __future__ import annotations

import hashlib
import warnings
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, model_validator

from kestrel.datasets.pool import TaskPool, load_pool
from kestrel.models import AgentSpec, DataProvenance, DesignRequest, Split
from kestrel.models.common import StrictModel
from kestrel.models.handoff import StageGraph, load_stage_graph
from kestrel.variants.models import Variant

_DEPRECATED_KEYS = {"baselines": "designers", "mutations": "variants"}


class VariantRef(StrictModel):
    """Inline reference to a code-level mutation (builtin id or ``python:<module>:<attr>``)."""

    id: str
    split: Split = Field(description="dev variants may guide method development; heldout not.")


MutationRef = VariantRef  # deprecated alias


class AgentConfig(StrictModel):
    kind: str = Field(description="'toy', 'edison', 'kosmos', or 'python:<module>:<factory>'")
    kwargs: dict = Field(
        default_factory=dict,
        description=(
            "Constructor kwargs. For kosmos/edison set usd_cap (provider USD, not invoice) "
            "and optionally timeout_s / cancel_while_usage_unposted."
        ),
    )
    spec: str | None = Field(
        default=None,
        description="AgentSpec YAML (relative to the suite). Attached to cases without one.",
    )


class SuiteManifest(StrictModel):
    suite_id: str
    version: str
    description: str = ""
    provenance: DataProvenance
    cases_dir: str = "cases"
    pools: list[str] = Field(default_factory=list)
    experts_dir: str | None = "experts"
    agent: AgentConfig | None = None
    variants: list[VariantRef] = Field(default_factory=list)
    variants_file: str | None = Field(
        default=None, description="Approved VariantSet YAML (with intervention log)."
    )
    designers: list[str] = Field(default_factory=list)
    detection_threshold: float = Field(
        default=0.1,
        description="Pre-declared minimum |effect| (mean score change) to call a variant detected.",
    )
    stage_graph: str | None = Field(
        default=None,
        description="Optional sibling YAML (kestrel.stage_graph/v1). Null means no stages.",
    )
    epsilon: float | None = Field(
        default=None,
        description=(
            "Quality margin for non-inferiority (candidate >= reference - epsilon). "
            "No silent default of 0; omit this key when not using the splice loop."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _deprecated_keys(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        data = dict(data)
        for old, new in _DEPRECATED_KEYS.items():
            if old in data:
                warnings.warn(
                    f"suite.yaml key '{old}' is deprecated; use '{new}'",
                    DeprecationWarning,
                    stacklevel=2,
                )
                if new in data:
                    raise ValueError(f"suite.yaml has both '{old}' and '{new}'")
                data[new] = data.pop(old)
        return data


class Suite:
    def __init__(
        self,
        root: Path,
        manifest: SuiteManifest,
        cases: list[DesignRequest],
        pools: dict[str, TaskPool],
        case_files: dict[str, Path],
        agent_spec: AgentSpec | None = None,
        stage_graph: StageGraph | None = None,
    ):
        self.root = root
        self.manifest = manifest
        self.cases = cases
        self.pools = pools
        self.case_files = case_files
        self.agent_spec = agent_spec
        self.stage_graph = stage_graph

    def select(self, split: str = "all", case_ids: list[str] | None = None) -> list[DesignRequest]:
        out = self.cases
        if split != "all":
            out = [c for c in out if c.split == Split(split)]
        if case_ids:
            missing = set(case_ids) - {c.case_id for c in self.cases}
            if missing:
                raise KeyError(f"Unknown case ids: {sorted(missing)}")
            out = [c for c in out if c.case_id in case_ids]
        return out

    @property
    def experts_dir(self) -> Path | None:
        return self.root / self.manifest.experts_dir if self.manifest.experts_dir else None

    @property
    def variants_path(self) -> Path | None:
        return self.root / self.manifest.variants_file if self.manifest.variants_file else None

    def variants(self) -> list[Variant]:
        """Approved variants: from the approval file (must be fully logged) + inline refs."""
        from kestrel.mutations.base import resolve_mutation
        from kestrel.variants.approval import load_variant_set

        out: list[Variant] = []
        if self.variants_path is not None:
            out += load_variant_set(self.variants_path, require_logged=True).approved()
        for ref in self.manifest.variants:
            out.append(resolve_mutation(ref.id).to_variant(ref.split, ref=ref.id))
        ids = [v.id for v in out]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate variant ids in suite {self.manifest.suite_id}")
        return out

    def fingerprint(self) -> str:
        """Hash over all suite files so runs record exactly which suite content they used."""
        h = hashlib.sha256()
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and p.suffix in {".yaml", ".yml", ".json", ".jsonl"}:
                h.update(str(p.relative_to(self.root)).encode())
                h.update(p.read_bytes())
        return "sha256:" + h.hexdigest()


def load_case(path: str | Path) -> DesignRequest:
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    raw = yaml.safe_load(text)  # YAML is a superset of JSON
    return DesignRequest.model_validate(raw)


def load_agent_spec(path: str | Path) -> AgentSpec:
    return AgentSpec.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def _check_provenance(manifest: SuiteManifest, what: str, kind: DataProvenance) -> None:
    synthetic = DataProvenance.SYNTHETIC_FIXTURE
    if manifest.provenance == synthetic and kind != synthetic:
        raise ValueError(f"{what}: synthetic fixture suite contains non-synthetic data ({kind})")
    if manifest.provenance != synthetic and kind == synthetic:
        raise ValueError(
            f"{what}: {manifest.provenance} suite contains synthetic_fixture data; "
            "fixtures must never be mixed into real suites"
        )


def load_suite(root: str | Path) -> Suite:
    root = Path(root)
    manifest_path = root / "suite.yaml"
    if not manifest_path.exists():
        raise FileNotFoundError(f"No suite.yaml in {root}")
    manifest = SuiteManifest.model_validate(yaml.safe_load(manifest_path.read_text()))
    spec = None
    if manifest.agent and manifest.agent.spec:
        spec = load_agent_spec(root / manifest.agent.spec)
    cases: list[DesignRequest] = []
    case_files: dict[str, Path] = {}
    for p in sorted((root / manifest.cases_dir).glob("*")):
        if p.suffix not in {".yaml", ".yml", ".json"}:
            continue
        case = load_case(p)
        if case.case_id in case_files:
            raise ValueError(f"Duplicate case_id {case.case_id} in {p}")
        _check_provenance(manifest, str(p), case.provenance.kind)
        if case.agent_spec is None and spec is not None:
            case = case.model_copy(update={"agent_spec": spec})
        cases.append(case)
        case_files[case.case_id] = p
    pools = {}
    for rel in manifest.pools:
        pool = load_pool(root / rel)
        _check_provenance(manifest, f"pool {rel}", pool.provenance)
        pool.path = rel  # keep artifacts portable across machines
        pools[pool.pool_id] = pool
    graph = None
    if manifest.stage_graph:
        graph = load_stage_graph(root / manifest.stage_graph)
        if graph.epsilon is None and manifest.epsilon is not None:
            graph = graph.model_copy(update={"epsilon": manifest.epsilon})
    return Suite(root, manifest, cases, pools, case_files, agent_spec=spec, stage_graph=graph)
