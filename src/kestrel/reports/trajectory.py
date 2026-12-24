"""Build private and aggregate reports from recorded Pi observations."""

import math
from collections import Counter
from typing import Literal

from kestrel.models.common import StrictModel
from kestrel.models.observation import Observation, ObservedSession
from kestrel.usage.trajectory import Summary, summarize_pi_observations


class PublicationSummary(StrictModel):
    schema_version: Literal["kestrel.trajectory_publication/v1"] = (
        "kestrel.trajectory_publication/v1"
    )
    source_format: Literal[
        "pi_session/v3",
        "codex_rollout/v1",
        "claude_jsonl/v1",
        "gemini_jsonl/v1",
        "opencode_export/v1",
        "opencode_db/v1",
        "antigravity_jsonl/v1",
    ] = "pi_session/v3"
    source_prefix_sha256: str
    complete_lines: int
    ignored_partial_tail: bool
    summary: Summary


class SubjectVerification(StrictModel):
    subject_id: str
    audit_ids: list[str]
    finding_counts: dict[str, int]
    exclusive_probe_seconds_sum: float | None
    exclusive_probes_timed: int


class Trajectory(StrictModel):
    schema_version: Literal["kestrel.research_trajectory/v1"] = "kestrel.research_trajectory/v1"
    session_id: str
    source_path: str
    publication: PublicationSummary
    observations: list[Observation]
    subject_verification: list[SubjectVerification]


def _by_subject(observations: list[Observation]) -> list[SubjectVerification]:
    findings: dict[str, Counter[str]] = {}
    ids: dict[str, list[str]] = {}
    durations: dict[str, list[float]] = {}
    for obs in observations:
        if obs.audit is None:
            continue
        subjects = {f.subject_id for f in obs.audit.findings}
        for finding in obs.audit.findings:
            findings.setdefault(finding.subject_id, Counter())[finding.status.value] += 1
        for subject in subjects:
            ids.setdefault(subject, []).append(obs.id)
        if len(subjects) == 1 and obs.probe_elapsed_seconds is not None:
            durations.setdefault(next(iter(subjects)), []).append(obs.probe_elapsed_seconds)
    return [
        SubjectVerification(
            subject_id=subject,
            audit_ids=ids[subject],
            finding_counts=dict(counter),
            exclusive_probe_seconds_sum=math.fsum(durations[subject])
            if subject in durations
            else None,
            exclusive_probes_timed=len(durations.get(subject, [])),
        )
        for subject, counter in findings.items()
    ]


def summarize_session(
    session: ObservedSession, *, budget_usd: float | None = None
) -> PublicationSummary:
    """Project common observations into the aggregate publication fields."""
    return PublicationSummary(
        source_format=session.source_format,
        source_prefix_sha256=session.source_prefix_sha256,
        complete_lines=session.complete_lines,
        ignored_partial_tail=session.ignored_partial_tail,
        summary=summarize_pi_observations(session.observations, budget_usd=budget_usd),
    )


def build_pi_trajectory(session: ObservedSession, *, budget_usd: float | None = None) -> Trajectory:
    """Render the v1 trajectory and its aggregate-only publication record."""
    if session.source_format != "pi_session/v3":
        raise ValueError("expected observations from a Pi v3 session")
    return Trajectory(
        session_id=session.session_id,
        source_path=session.source_path,
        observations=session.observations,
        subject_verification=_by_subject(session.observations),
        publication=summarize_session(session, budget_usd=budget_usd),
    )
