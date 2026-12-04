"""Compatibility entry point for reading and summarizing a saved Pi session."""

from pathlib import Path

from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.observation import Observation, RecordRef
from kestrel.reports.trajectory import (
    PublicationSummary,
    SubjectVerification,
    Trajectory,
    build_pi_trajectory,
)
from kestrel.usage.trajectory import Summary

__all__ = [
    "Observation",
    "PublicationSummary",
    "RecordRef",
    "SubjectVerification",
    "Summary",
    "Trajectory",
    "read_pi_trajectory",
]


def read_pi_trajectory(path: Path, *, budget_usd: float | None = None) -> Trajectory:
    """Read complete lines from one Pi v3 file, in file order across all branches."""
    return build_pi_trajectory(read_pi_session(path), budget_usd=budget_usd)
