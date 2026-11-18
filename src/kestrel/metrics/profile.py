"""Metric profiles: the scientist's (user-tier) additions on top of fixed core metrics.

A ``MetricProfile`` (YAML, ``kestrel.metric_profile/v1``) can

- add metrics (``extra_metrics``: ``python:<module>:<attr>`` resolving to a ``Metric``
  instance, subclass, or factory); they are reported with ``tier=user``;
- disable request- or user-tier metrics (never core ones: core metrics are always
  reported so that results stay comparable and cannot be cherry-picked);
- set pass/fail thresholds on any metric (reported as ``profile.threshold.<metric>``);
- declare weights for an *explicit* aggregation (still no default single score).

Acceptance criteria from the request are compiled into ``accept.*`` metrics unless the
profile sets ``compile_acceptance_criteria: false``. In the research benchmark the profile
is part of the pre-registration and fixed before any run.
"""

from __future__ import annotations

import importlib
import inspect
from pathlib import Path

import yaml
from pydantic import Field, field_validator, model_validator

from kestrel.metrics.acceptance import acceptance_metrics
from kestrel.metrics.base import AggregationPolicy, Metric, MetricContext
from kestrel.metrics.builtin import default_metrics
from kestrel.models import DesignRequest, MetricStatus, MetricTier
from kestrel.models.common import StrictModel, stable_hash

METRIC_PROFILE_SCHEMA_VERSION = "kestrel.metric_profile/v1"


class Threshold(StrictModel):
    min: float | None = None
    max: float | None = None

    @model_validator(mode="after")
    def _one(self) -> Threshold:
        if self.min is None and self.max is None:
            raise ValueError("threshold needs min and/or max")
        return self


class ThresholdCheck(Metric):
    tier, method = MetricTier.USER, "objective"

    def __init__(self, metric_id: str, threshold: Threshold, dimension):
        self.target, self.threshold = metric_id, threshold
        self.id = f"profile.threshold.{metric_id}"
        self.dimension = dimension
        self.needs_artifact = False

    def compute(self, ctx: MetricContext):
        r = ctx.prior.get(self.target)
        if r is None or r.status != MetricStatus.COMPUTED or r.value is None:
            return self.na(f"{self.target} not computed ({r.status if r else 'absent'})")
        lo, hi = self.threshold.min, self.threshold.max
        ok = (lo is None or r.value >= lo) and (hi is None or r.value <= hi)
        return self.ok(
            1.0 if ok else 0.0,
            f"{self.target}={r.value:.3g}; required min={lo} max={hi}",
            observed=r.value,
        )


def resolve_metric(ref: str) -> Metric:
    if not ref.startswith("python:"):
        raise ValueError(f"extra metric refs must be 'python:<module>:<attr>', got {ref!r}")
    _, module, attr = ref.split(":", 2)
    obj = getattr(importlib.import_module(module), attr)
    is_metric_class = inspect.isclass(obj) and issubclass(obj, Metric)
    is_factory = not inspect.isclass(obj) and callable(obj) and not isinstance(obj, Metric)
    if is_metric_class or is_factory:
        obj = obj()
    if not isinstance(obj, Metric):
        raise TypeError(f"{ref} did not resolve to a Metric")
    obj.tier = MetricTier.USER
    return obj


class MetricProfile(StrictModel):
    schema_version: str = METRIC_PROFILE_SCHEMA_VERSION
    name: str
    description: str = ""
    author: str = Field(default="", description="Who chose this profile (e.g. expert:<handle>).")
    extra_metrics: list[str] = Field(default_factory=list)
    disable: list[str] = Field(default_factory=list)
    thresholds: dict[str, Threshold] = Field(default_factory=dict)
    weights: dict[str, float] = Field(default_factory=dict)
    invert: list[str] = Field(default_factory=list)
    on_missing: str = "skip"
    compile_acceptance_criteria: bool = True

    @field_validator("schema_version")
    @classmethod
    def _version(cls, v: str) -> str:
        if v != METRIC_PROFILE_SCHEMA_VERSION:
            raise ValueError(f"Unsupported metric profile schema {v!r}")
        return v

    @classmethod
    def load(cls, path: str | Path) -> MetricProfile:
        return cls.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))

    def profile_hash(self) -> str:
        return "mp-" + stable_hash(self.model_dump(mode="json"))

    def aggregation(self) -> AggregationPolicy | None:
        if not self.weights:
            return None
        return AggregationPolicy(
            name=f"profile:{self.name}",
            weights=self.weights,
            invert=self.invert,
            on_missing=self.on_missing,
        )

    def build_metrics(self, request: DesignRequest) -> list[Metric]:
        base = default_metrics()
        core = {m.id for m in base if m.tier == MetricTier.CORE}
        if bad := sorted(set(self.disable) & core):
            raise ValueError(f"profile {self.name!r} cannot disable core metrics: {bad}")
        ms = [m for m in base if m.id not in self.disable]
        ms += [resolve_metric(r) for r in self.extra_metrics]
        if self.compile_acceptance_criteria:
            ms += [m for m in acceptance_metrics(request) if m.id not in self.disable]
        dims = {m.id: m.dimension for m in ms}
        for mid, thr in self.thresholds.items():
            if mid not in dims:
                raise ValueError(f"threshold on unknown metric {mid!r} in profile {self.name!r}")
            ms.append(ThresholdCheck(mid, thr, dims[mid]))
        return ms


def metrics_for_request(
    request: DesignRequest, profile: MetricProfile | None = None
) -> list[Metric]:
    """Default: core + request + variant metrics + compiled acceptance criteria."""
    if profile is not None:
        return profile.build_metrics(request)
    return default_metrics() + acceptance_metrics(request)
