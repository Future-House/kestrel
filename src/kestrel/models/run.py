"""``run.json`` (``kestrel.bench_run/v3``) and the per-(case, designer) agent-runs manifest.

``BenchRun`` is written by ``kestrel.bench.run_bench`` and read by reports, the CLI, and the
local API. It is built from the existing record models (outcomes, metric results, variants,
variant detections, designer info, aggregation policy), so drift between a run file and the
installed backend is a validation error rather than a silent misreading.

v3 (M3.5) vs v2:

- ``caveats``: structured ``[{id, text}]``; ``report.md`` renders its Caveats section from them.
- ``inputs``: snapshots of the inputs the run used (design requests, AgentSpec, variant set and
  its approval log, metric profile, pre-registration, suite manifest), copied into
  ``<run>/inputs/`` with sha256, so a run is self-describing without the suite directory.
- ``environment.git_commit``: a 7-40 char hex SHA or ``null`` (v2 could record ``"HEAD"``).
- typed ``environment``, ``config``, ``aggregates``, and ``suite.variant_set`` blocks.
- ``agent_runs/<case>/<designer>/manifest.json`` maps variant ids to file names.

v2 files are migrated on read (``migrate_run``); migration never invents values: v2 runs get
the fixed caveats their report showed, ``inputs: null``, and ``git_commit: null`` when it was
not a SHA. v1 files are migrated far enough to render a report; they do not validate as
``BenchRun`` (v1 variants lack kinds and expected effects).
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import Field, field_validator

from kestrel.benchmarks.suite import AgentConfig
from kestrel.designers.base import DesignerInfo
from kestrel.metrics.base import AggregationPolicy
from kestrel.models.common import (
    LEGACY_RESULTS_SCHEMA_VERSIONS,
    RESULTS_SCHEMA_VERSION,
    DataProvenance,
    Split,
    StrictModel,
)
from kestrel.models.results import DesignOutcome, MetricResult
from kestrel.variants.detection import VariantDetection
from kestrel.variants.models import Variant

BENCH_RUN_SCHEMA_VERSION = RESULTS_SCHEMA_VERSION
LEGACY_BENCH_RUN_SCHEMA_VERSIONS = LEGACY_RESULTS_SCHEMA_VERSIONS
AGENT_RUNS_MANIFEST_SCHEMA_VERSION = "kestrel.agent_runs_manifest/v1"

GIT_SHA = re.compile(r"^[0-9a-f]{7,40}$")


def clean_git_commit(value: object) -> str | None:
    """A git SHA, or None (``git rev-parse HEAD`` prints ``HEAD`` in a repo without commits)."""
    if isinstance(value, str) and GIT_SHA.fullmatch(value.strip().lower()):
        return value.strip().lower()
    return None


# ---------------------------------------------------------------------------- blocks


class RunCaseInfo(StrictModel):
    split: Split
    area: str = ""
    domain: str = ""


class VariantSetRecord(StrictModel):
    """The approved variant file a run used (paths relative to the suite root)."""

    path: str
    sha256: str | None
    log: str
    manual_interventions: int
    by_action: dict[str, int] = Field(default_factory=dict)
    actors: list[str] = Field(default_factory=list)


class SuiteRecord(StrictModel):
    suite_id: str
    version: str
    provenance: DataProvenance
    fingerprint: str
    cases: dict[str, RunCaseInfo]
    variants: list[Variant] = Field(default_factory=list)
    variant_set: VariantSetRecord | None = None
    agent: AgentConfig | None = None
    agent_spec_hash: str | None = None
    detection_threshold: float


class MetricProfileRef(StrictModel):
    name: str
    hash: str


class PreregistrationRef(StrictModel):
    study_id: str
    lock_hash: str | None


class RunConfig(StrictModel):
    suite_path: str
    designers: list[str]
    split: str
    case_ids: list[str]
    seed: int
    imports_dir: str | None = None
    allow_paid_api: bool
    run_variants: bool
    hf_cache_dir: str | None = None  # cache used for offline recipe re-replay (M3)
    aggregation: AggregationPolicy | None = None
    metric_profile: MetricProfileRef | None = None
    preregistration: PreregistrationRef | None = None
    designer_info: dict[str, DesignerInfo] = Field(default_factory=dict)


class EnvironmentRecord(StrictModel):
    kestrel_version: str
    python: str
    platform: str
    packages: dict[str, str | None] = Field(default_factory=dict)
    git_commit: str | None = Field(
        default=None,
        pattern=GIT_SHA.pattern,
        description="Commit of the repo containing the suite; null if none or unknown.",
    )


class AggregateRecord(StrictModel):
    value: float | None
    used: list[str]
    missing: list[str]


class Caveat(StrictModel):
    id: str = Field(description="Stable identifier, e.g. 'integrity-structural'.")
    text: str


class InputFile(StrictModel):
    """A byte-for-byte copy of an input file inside the run directory."""

    path: str = Field(description="Snapshot path relative to the run directory (POSIX).")
    source: str = Field(description="Original path (relative to the suite root when inside it).")
    sha256: str = Field(description="'sha256:<hex>' of the file bytes.")


class RunInputs(StrictModel):
    suite_manifest: InputFile
    cases: dict[str, InputFile] = Field(description="Design request file per case id.")
    agent_spec: InputFile | None = None
    variant_set: InputFile | None = None
    variant_log: InputFile | None = None
    metric_profile: InputFile | None = Field(
        default=None, description="Snapshot of the profile file, or of the in-memory profile."
    )
    preregistration: InputFile | None = None


class BenchRun(StrictModel):
    """``run.json``: one evaluation-design suite run."""

    schema_version: str = BENCH_RUN_SCHEMA_VERSION
    run_id: str
    created: str
    suite: SuiteRecord
    config: RunConfig
    environment: EnvironmentRecord
    inputs: RunInputs | None = Field(description="null only for runs migrated from v1/v2.")
    outcomes: list[DesignOutcome]
    metrics: dict[str, dict[str, list[MetricResult]]]
    detections: dict[str, dict[str, list[VariantDetection]]] = Field(default_factory=dict)
    aggregates: dict[str, dict[str, AggregateRecord]] = Field(default_factory=dict)
    caveats: list[Caveat] = Field(default_factory=list)
    migrated_from: str | None = Field(
        default=None, description="Original schema_version when migrated on read; null if not."
    )

    @field_validator("schema_version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v != BENCH_RUN_SCHEMA_VERSION:
            raise ValueError(f"unsupported run schema {v!r}; expected {BENCH_RUN_SCHEMA_VERSION}")
        return v


class AgentRunsManifest(StrictModel):
    """``agent_runs/<case>/<designer>/manifest.json``: run-file names by role and variant id.

    File names flatten variant ids (``:`` and other unsafe characters become ``_``), which is
    not reversible; this manifest is the authoritative mapping.
    """

    schema_version: str = AGENT_RUNS_MANIFEST_SCHEMA_VERSION
    case_id: str
    designer: str
    artifact_id: str
    reference: str = Field(description="File name of the reference agent's AgentRunResult.")
    variants: dict[str, str] = Field(
        default_factory=dict,
        description="Variant id -> file name. Variants that could not be applied have no file "
        "(see the run's detections, outcome 'error').",
    )

    @field_validator("schema_version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v != AGENT_RUNS_MANIFEST_SCHEMA_VERSION:
            raise ValueError(f"unsupported agent runs manifest schema {v!r}")
        return v


# ---------------------------------------------------------------------------- caveats

_CAVEAT_TEXT = {
    "integrity-structural": (
        "Integrity and executability checks are structural; they do not verify scientific "
        "correctness of reference answers."
    ),
    "composer-v0-not-method": (
        "`kestrel-composer-v0` is a rule-based filter (no model), not the Kestrel method. It "
        "filters candidates with the same validity checks used by several integrity metrics, so "
        "it passes those metrics by construction; they are not evidence for any method."
    ),
    "variant-outcomes": (
        "Variant outcomes are direction-aware: 'detected' means the effect moved in the "
        "expected direction by at least the suite's pre-declared threshold; 'wrong_direction' "
        "means it moved the other way; controls report false alarms. The two-sided p-value "
        "(paired sign-flip test) and bootstrap CI are reported separately; with few "
        "discriminating tasks they are usually inconclusive. Held-out variants are reported "
        "separately from dev variants."
    ),
    "expert-labels": (
        "Expert-labelled metrics show `—label` until labels from real experts are provided."
    ),
    "no-git-commit": (
        "No git commit was recorded for the suite (not a git repository, or no commits), so "
        "the code/suite version is identified only by the suite fingerprint and package versions."
    ),
    "aut-usage-scope": (
        "Agent-under-test `aut.*` resource metrics are separate from designer "
        "`eff.*` generation cost/time (the builder budget meters the evaluation designer, "
        "not the AUT). Missing token/cost fields stay missing, not zero. Parent and child "
        "agent totals are not added together unless overlap is recorded as disjoint. "
        "A budget stop request leaves the AUT run incomplete; it is not a scientific pass. "
        "Trace-loop diagnostics (repeated retrievals, retry storms) are not implemented."
    ),
}

# The fixed list every v2 report rendered, in order.
V2_CAVEAT_IDS = (
    "integrity-structural",
    "composer-v0-not-method",
    "variant-outcomes",
    "expert-labels",
)


def caveat(caveat_id: str) -> Caveat:
    return Caveat(id=caveat_id, text=_CAVEAT_TEXT[caveat_id])


def run_caveats(
    *, designers: list[str], run_variants: bool, git_commit: str | None
) -> list[Caveat]:
    """Caveats that apply to a run (pure; order is stable)."""
    ids = ["integrity-structural"]
    if "kestrel-composer-v0" in designers:
        ids.append("composer-v0-not-method")
    if run_variants:
        ids.append("variant-outcomes")
    ids.append("expert-labels")
    if run_variants:
        ids.append("aut-usage-scope")
    if git_commit is None:
        ids.append("no-git-commit")
    return [caveat(i) for i in ids]


# ---------------------------------------------------------------------------- migration


def _v1_to_v2(run: dict[str, Any]) -> dict[str, Any]:
    """Pre-M1 ``kestrel.bench_run/v1`` (baseline/mutation vocabulary) -> v2."""
    for o in run.get("outcomes", []):
        o["designer"] = o.pop("baseline")
    cfg = run.get("config", {})
    cfg["designers"] = cfg.pop("baselines", [])
    cfg["designer_info"] = cfg.pop("baseline_info", {})
    run["suite"]["variants"] = [
        {"id": m["id"], "split": m["split"]} for m in run["suite"].pop("mutations", [])
    ]
    for per_d in run.get("detections", {}).values():
        for dets in per_d.values():
            for d in dets:
                neg = d.pop("is_negative_control")
                delta = d.pop("delta")
                d["variant_id"] = d.pop("mutation_id")
                d["split"] = d.pop("mutation_split")
                d["kind"] = "neutral" if neg else "mutated"
                d["expected_direction"] = "none" if neg else "degrade"
                d["variant_mean"] = d.pop("mutant_mean")
                d["effect"] = None if delta is None else -delta
                ci = d.pop("ci95")
                d["ci95"] = None if ci is None else [-ci[1], -ci[0]]
                d["p_value"] = None
                det = d["detected"]
                d["outcome"] = (
                    "no_data"
                    if det is None
                    else ("false_alarm" if det else "no_false_alarm")
                    if neg
                    else ("detected" if det else "missed")
                )
    run["schema_version"] = "kestrel.bench_run/v2"
    return run


def _v2_to_v3(run: dict[str, Any]) -> dict[str, Any]:
    env = run.get("environment")
    if isinstance(env, dict) and "git_commit" in env:
        env["git_commit"] = clean_git_commit(env["git_commit"])
    run.setdefault("inputs", None)
    # v2 reports always rendered this fixed list; reproduce it rather than re-deriving.
    run.setdefault("caveats", [caveat(i).model_dump() for i in V2_CAVEAT_IDS])
    run["schema_version"] = BENCH_RUN_SCHEMA_VERSION
    return run


def migrate_run(run: dict[str, Any]) -> dict[str, Any]:
    """Return a v3-shaped copy of a v1/v2 ``run.json`` dict (v3 and unknown: unchanged)."""
    sv = run.get("schema_version") if isinstance(run, dict) else None
    if sv not in LEGACY_BENCH_RUN_SCHEMA_VERSIONS:
        return run
    run = json.loads(json.dumps(run))
    if sv == "kestrel.bench_run/v1":
        run = _v1_to_v2(run)
    run = _v2_to_v3(run)
    run["migrated_from"] = sv
    return run


def load_bench_run(raw: dict[str, Any]) -> BenchRun:
    """Validate (after migrating v1/v2) a parsed ``run.json``."""
    return BenchRun.model_validate(migrate_run(raw))
