"""Kestrel Design Bench: benchmark suites of evaluation-design requests."""

from kestrel.benchmarks.suite import (
    Suite,
    SuiteManifest,
    VariantRef,
    load_agent_spec,
    load_case,
    load_suite,
)

__all__ = ["Suite", "SuiteManifest", "VariantRef", "load_agent_spec", "load_case", "load_suite"]
