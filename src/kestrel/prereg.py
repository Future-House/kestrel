"""Pre-registration of research-benchmark studies (``kestrel.preregistration/v1``).

A pre-registration fixes, *before any run on held-out data*: hypotheses and their primary
metrics, the designer arms, the suite (by content fingerprint), held-out case ids, the
approved variant file (by hash), the detection threshold, the metric profile (by hash),
the analysis plan, and exclusion rules. ``kestrel prereg lock`` stores a lock hash over all
of these; ``kestrel bench run --prereg FILE`` refuses to run if anything differs. Deviations
are not edited in place: they are appended to ``deviations`` and reported.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import yaml
from pydantic import Field, field_validator, model_validator

from kestrel.models.common import StrictModel, sha256_text, stable_hash

if TYPE_CHECKING:
    from kestrel.benchmarks import Suite
    from kestrel.metrics.profile import MetricProfile

PREREG_SCHEMA_VERSION = "kestrel.preregistration/v1"


class Hypothesis(StrictModel):
    id: str
    statement: str
    primary_metric: str
    comparison: str = Field(description="e.g. 'K > C1' (arm names from `arms`)")
    expected_direction: Literal["higher", "lower"]
    falsified_if: str = Field(description="Pre-stated falsification condition.")


class Arm(StrictModel):
    name: str = Field(description="Short arm label used in hypotheses, e.g. 'K', 'C1'.")
    designer: str = Field(description="Registered designer name.")
    config: dict = Field(default_factory=dict, description="Model, budget, seeds, etc.")


class AnalysisPlan(StrictModel):
    unit: Literal["case", "case_x_variant"] = "case"
    ci_level: float = 0.95
    n_bootstrap: int = 2000
    seeds: list[int] = Field(default_factory=lambda: [0])
    test: str = "paired case-level bootstrap; two-sided"
    multiple_comparisons: str = "report all; Holm correction for primary hypotheses"


class SuiteLock(StrictModel):
    suite_id: str
    fingerprint: str
    heldout_case_ids: list[str]
    variants_sha256: str | None = None
    detection_threshold: float


class Preregistration(StrictModel):
    schema_version: str = PREREG_SCHEMA_VERSION
    study_id: str
    title: str
    authors: list[str]
    created: str = Field(default_factory=lambda: dt.datetime.now(dt.UTC).date().isoformat())
    status: Literal["draft", "locked"] = "draft"
    hypotheses: list[Hypothesis]
    primary_metrics: list[str]
    secondary_metrics: list[str] = Field(default_factory=list)
    arms: list[Arm]
    suite: SuiteLock
    metric_profile_hash: str | None = None
    analysis: AnalysisPlan = Field(default_factory=AnalysisPlan)
    exclusion_rules: list[str] = Field(
        default_factory=lambda: ["No case is dropped post hoc; failures are reported."]
    )
    deviations: list[str] = Field(default_factory=list)
    lock_hash: str | None = None

    @field_validator("schema_version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v != PREREG_SCHEMA_VERSION:
            raise ValueError(f"Unsupported preregistration schema {v!r}")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> Preregistration:
        arms = {a.name for a in self.arms}
        if len(arms) != len(self.arms):
            raise ValueError("arm names must be unique")
        for h in self.hypotheses:
            if h.primary_metric not in self.primary_metrics:
                raise ValueError(
                    f"{h.id}: primary_metric {h.primary_metric} not in primary_metrics"
                )
        if self.status == "locked" and not self.lock_hash:
            raise ValueError("locked preregistration needs lock_hash")
        return self

    def compute_lock_hash(self) -> str:
        body = self.model_dump(mode="json", exclude={"status", "lock_hash", "deviations"})
        return "prereg-" + stable_hash(body, length=32)


def load_preregistration(path: str | Path, *, require_locked: bool = True) -> Preregistration:
    p = Preregistration.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))
    if require_locked:
        if p.status != "locked":
            raise ValueError(f"{path}: preregistration is not locked (run `kestrel prereg lock`)")
        if p.lock_hash != p.compute_lock_hash():
            raise ValueError(f"{path}: content changed after locking (lock hash mismatch)")
    return p


def lock_preregistration(path: str | Path) -> Preregistration:
    from kestrel.agent_session import refuse_in_agent_session

    refuse_in_agent_session("prereg lock")
    p = load_preregistration(path, require_locked=False)
    if p.status == "locked":
        raise ValueError(f"{path} is already locked; record changes under 'deviations'")
    p = p.model_copy(update={"status": "locked", "lock_hash": p.compute_lock_hash()})
    Path(path).write_text(
        yaml.safe_dump(p.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return p


def suite_lock(suite: Suite, detection_threshold: float | None = None) -> SuiteLock:
    vp = suite.variants_path
    return SuiteLock(
        suite_id=suite.manifest.suite_id,
        fingerprint=suite.fingerprint(),
        heldout_case_ids=sorted(c.case_id for c in suite.select("heldout")),
        variants_sha256=sha256_text(vp.read_text(encoding="utf-8")) if vp else None,
        detection_threshold=(
            suite.manifest.detection_threshold
            if detection_threshold is None
            else detection_threshold
        ),
    )


def check_run_against(
    prereg: Preregistration,
    *,
    suite: Suite,
    designers: list[str],
    profile: MetricProfile | None,
    split: str,
) -> list[str]:
    """Differences between a planned run and the locked pre-registration (empty = OK)."""
    problems = []
    now = suite_lock(suite)
    for field in ("suite_id", "fingerprint", "variants_sha256", "detection_threshold"):
        if getattr(now, field) != getattr(prereg.suite, field):
            problems.append(
                f"suite {field}: registered {getattr(prereg.suite, field)!r}, "
                f"now {getattr(now, field)!r}"
            )
    if sorted(now.heldout_case_ids) != sorted(prereg.suite.heldout_case_ids):
        problems.append("held-out case ids differ from registration")
    registered = {a.designer for a in prereg.arms}
    if extra := sorted(set(designers) - registered):
        problems.append(f"designers not registered as arms: {extra}")
    phash = profile.profile_hash() if profile else None
    if phash != prereg.metric_profile_hash:
        problems.append(
            f"metric profile hash {phash!r} != registered {prereg.metric_profile_hash!r}"
        )
    if split not in {"all", "heldout", "dev"}:
        problems.append(f"unknown split {split!r}")
    return problems
