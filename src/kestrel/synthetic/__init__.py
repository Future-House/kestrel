"""Audited synthetic-fixture builder (``spec -> generate -> verify -> review -> lock``)."""

from __future__ import annotations

from kestrel.synthetic.builder import (
    BudgetExceededError,
    GenerationBudget,
    GenerationContext,
    PaidApiNotAuthorizedError,
    build_synthetic_fixtures,
    load_synthetic_build,
    lock_synthetic_fixtures,
)
from kestrel.synthetic.models import (
    SYNTHETIC_AUDIT_SCHEMA_VERSION,
    SYNTHETIC_BUILD_SCHEMA_VERSION,
    SYNTHETIC_SPEC_SCHEMA_VERSION,
    CheckVerdict,
    GeneratedCandidate,
    GeneratorProvenance,
    SyntheticBudgetRecord,
    SyntheticBuildCounts,
    SyntheticBuildRecord,
    SyntheticItemRecord,
    SyntheticSpec,
    SyntheticTargetCase,
    dump_synthetic_spec,
    load_synthetic_spec,
)

__all__ = [
    "SYNTHETIC_AUDIT_SCHEMA_VERSION",
    "SYNTHETIC_BUILD_SCHEMA_VERSION",
    "SYNTHETIC_SPEC_SCHEMA_VERSION",
    "BudgetExceededError",
    "CheckVerdict",
    "GeneratedCandidate",
    "GenerationBudget",
    "GenerationContext",
    "GeneratorProvenance",
    "PaidApiNotAuthorizedError",
    "SyntheticBudgetRecord",
    "SyntheticBuildCounts",
    "SyntheticBuildRecord",
    "SyntheticItemRecord",
    "SyntheticSpec",
    "SyntheticTargetCase",
    "build_synthetic_fixtures",
    "dump_synthetic_spec",
    "load_synthetic_build",
    "load_synthetic_spec",
    "lock_synthetic_fixtures",
]
