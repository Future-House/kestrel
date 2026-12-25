"""Private, standalone review of protocol-scoped Pi runs."""

import base64
import hashlib
import json
import re
from collections.abc import Sequence
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import Field, ValidationError

from kestrel.api.files import atomic_write_text
from kestrel.integrations.antigravity_session import read_antigravity_session
from kestrel.integrations.claude_session import read_claude_sessions
from kestrel.integrations.codex_session import read_codex_sessions
from kestrel.integrations.pi_session import read_pi_session
from kestrel.models.common import StrictModel
from kestrel.models.observation import Observation, ObservedSession
from kestrel.reports.experiment import ExpectedCheck, Experiment, ExperimentRun
from kestrel.reports.provenance import build_research_record, observation_ref
from kestrel.verification import Audit, Finding, Status, Verdict
from kestrel.verification.run import (
    Check,
    CompletionCheck,
    Entry,
    Run,
    SubmissionReceipt,
    artifact_path,
    checked_artifact_digest,
    completion_audit,
)


class Stage(StrictModel):
    name: str = Field(min_length=1)
    sessions: list[str] = Field(min_length=1)


class Worker(StrictModel):
    parent: Entry
    child_session_id: str
    label: str | None = Field(default=None, min_length=1)


class Handoff(StrictModel):
    sender: Entry
    receiver: Entry
    artifact: str = Field(min_length=1)
    sender_path: str | None = Field(default=None, min_length=1)
    receiver_path: str | None = Field(default=None, min_length=1)


class Submission(StrictModel):
    source: Entry
    measurement: str = Field(min_length=1)
    artifact: str | None = Field(default=None, min_length=1)
    check: Check | None = None
    protocol_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class Layout(StrictModel):
    stages: list[Stage] = Field(default_factory=list)
    workers: list[Worker] = Field(default_factory=list)
    handoffs: list[Handoff] = Field(default_factory=list)
    submissions: list[Submission] = Field(default_factory=list)
    session_labels: dict[str, str] = Field(default_factory=dict)


class ViewedEvidence(StrictModel):
    """One evidence role of one finding, opened by the reviewer at the recorded sha256."""

    finding: str = Field(min_length=1)
    role: str = Field(min_length=1)
    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ReviewCoverage(StrictModel):
    """Evidence the reviewer opened in a review page, exported from that page."""

    schema_version: Literal["kestrel.review_coverage/v1"]
    viewed: list[ViewedEvidence]


def read_coverage(path: Path) -> ReviewCoverage:
    try:
        return ReviewCoverage.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc'])) or 'file'}: {error['msg']}"
            for error in exc.errors()[:3]
        )
        raise ValueError(
            f"{path} is not a kestrel.review_coverage/v1 record ({problems})."
        ) from None


def evidence_views(finding_ref: str, finding, coverage: ReviewCoverage) -> dict:
    """Classify each read evidence role as viewed at its current sha256, stale, or not viewed."""
    roles = {}
    for role, item in finding.evidence.items():
        if item.state != "read" or not item.path or not item.sha256:
            continue
        marks = [
            mark for mark in coverage.viewed if (mark.finding, mark.role) == (finding_ref, role)
        ]
        if any((mark.path, mark.sha256) == (item.path, item.sha256) for mark in marks):
            roles[role] = "viewed"
        else:
            roles[role] = "stale" if marks else "not_viewed"
    states = set(roles.values())
    status = "viewed" if states == {"viewed"} else "stale" if "stale" in states else "not_viewed"
    return {"status": status, "evidence": roles}


def _key(entry: Entry) -> tuple[str, str]:
    return entry.session_id, entry.observation_id


def _audit_for(
    check: Check | CompletionCheck,
    links: dict[tuple[str, str], Observation],
    receipt: Run | None,
) -> Audit | None:
    if isinstance(check, CompletionCheck):
        return completion_audit(receipt)
    obs = links.get(_key(check))
    return obs.audit if obs else None


def _finding_ref(check: Check | CompletionCheck) -> str:
    ref = "completion" if isinstance(check, CompletionCheck) else observation_ref(*_key(check))
    return f"{ref}/finding/{check.finding_index}"


def _version_review(
    index: Layout,
    links: dict[tuple[str, str], Observation],
    receipt: Run | None,
    available: set[str],
    deliveries: list[SubmissionReceipt],
) -> dict:
    protocol = receipt.protocol.protocol_sha256 if receipt and receipt.protocol else None
    captures: dict[tuple[str, str], list[tuple[str, Observation]]] = {}
    for (session, identity), obs in links.items():
        if obs.artifact and obs.tool_result_id:
            captures.setdefault((session, obs.tool_result_id), []).append((identity, obs))

    def capture(key: tuple[str, str], artifact: PurePosixPath) -> tuple[str, str] | None:
        tool = links.get(key)
        if tool is None or tool.failed:
            return None
        items = [
            (observation_ref(key[0], identity), obs.artifact.sha256)
            for identity, obs in captures.get(key, [])
            if obs.artifact.operation == tool.tool_name
            and artifact_path(obs.artifact.path) == artifact
        ]
        return items[0] if len(items) == 1 else None

    handoffs = []
    for item in index.handoffs:
        sender_path = artifact_path(item.sender_path or item.artifact)
        receiver_path = artifact_path(item.receiver_path or item.artifact)
        sender = capture(_key(item.sender), sender_path) if sender_path else None
        receiver = capture(_key(item.receiver), receiver_path) if receiver_path else None
        status = "unknown"
        if sender and receiver:
            status = "match" if sender[1] == receiver[1] else "mismatch"
        handoffs.append(
            {
                "status": status,
                "sender": sender,
                "receiver": receiver,
                "missing": [
                    side
                    for side, entry in (
                        ("sender", item.sender),
                        ("receiver", item.receiver),
                    )
                    if entry.session_id not in available
                ],
            }
        )

    def lineage(source: Entry, check: Check, artifact: PurePosixPath):
        incoming: dict[tuple[str, str], list[tuple[int, tuple[str, str]]]] = {}
        for i, handoff in enumerate(index.handoffs):
            if artifact_path(handoff.artifact) == artifact:
                incoming.setdefault(_key(handoff.receiver), []).append((i, _key(handoff.sender)))
        start, target = _key(source), _key(check)
        frontier = [start]
        next_on_route = {start: (None, None)}
        unresolved = set()
        for key in frontier:
            if key == target:
                route, crossed = [], []
                while key is not None:
                    route.append(key)
                    key, handoff = next_on_route[key]
                    if handoff is not None:
                        crossed.append(handoff)
                return route, crossed
            obs = links.get(key)
            previous = [(sender, i) for i, sender in incoming.get(key, [])]
            if obs and obs.parent_id:
                previous.insert(0, ((key[0], obs.parent_id), None))
            for parent, handoff in previous:
                if handoff is not None and handoffs[handoff]["missing"]:
                    unresolved.add(handoff)
                elif parent not in next_on_route:
                    frontier.append(parent)
                    next_on_route[parent] = key, handoff
        return [], sorted(unresolved)

    def change_event(route, crossed, check, artifact, digest, submitted):
        # A gap at a handoff can hide the change before a later write of the same bytes.
        if any(handoffs[i]["status"] != "match" for i in crossed):
            return None
        audit_action = links[_key(check)].tool_result_id
        for key in route[1:]:
            obs = links[key]
            if key == (check.session_id, audit_action):
                continue
            version = capture(key, artifact)
            if version and version[1] != digest:
                if version[1] == submitted and obs.tool_name in ("write", "edit"):
                    return observation_ref(*key)
                return None
            # An unobserved write can hide the change before the first divergent capture.
            if (
                obs.kind == "user_bash"
                or obs.tool_name == "bash"
                or (obs.tool_name in ("write", "edit") and not captures.get(key))
            ):
                return None
        return None

    def submission(item: Submission | SubmissionReceipt) -> dict:
        delivery = isinstance(item, SubmissionReceipt)
        artifact = artifact_path(item.artifact) if item.artifact else None
        if artifact is None:
            return {
                "status": "unknown",
                "reason": "Submission has no artifact version binding.",
            }
        submitted = (None, item.sha256) if delivery else capture(_key(item.source), artifact)
        result = {"status": "unknown", "submitted": submitted}
        if item.check is None:
            return {**result, "reason": "No check was designated for comparison."}
        check = item.check
        route, crossed = ([], []) if delivery else lineage(item.source, check, artifact)
        result["handoffs"] = crossed
        if isinstance(check, Check) and check.session_id not in available:
            return {
                **result,
                "reason": (
                    f"The designated check ({check.observation_id}) is unavailable "
                    "because the worker trace is missing."
                ),
            }
        audit = _audit_for(check, links, receipt)
        number = check.finding_index
        expected = protocol or item.protocol_sha256
        if audit is None or number >= len(audit.findings):
            return {**result, "reason": "The designated check is unavailable."}
        finding = audit.findings[number]
        result.update(check=_finding_ref(check), verdict=finding.status.value)
        digest = checked_artifact_digest(audit, number, artifact)
        result["checked_digest"] = digest
        if (
            not expected
            or audit.protocol_sha256 != expected
            or (item.protocol_sha256 and item.protocol_sha256 != expected)
        ):
            return {
                **result,
                "reason": "The designated check has no matching protocol binding.",
            }
        if not delivery and len(route) < 2:
            return {
                **result,
                "reason": "No recorded branch and handoff route connects this check.",
            }
        if digest is None:
            return {
                **result,
                "reason": "The check did not capture one version of this artifact.",
            }
        if submitted is None:
            return {
                **result,
                "reason": "The submission event has no complete version capture.",
            }
        if submitted[1] == digest:
            return {**result, "status": "match"}
        change = (
            None
            if delivery
            else change_event(route, crossed, check, artifact, digest, submitted[1])
        )
        return {**result, "status": "mismatch", "change": change}

    return {
        "handoffs": handoffs,
        "submissions": [submission(item) for item in index.submissions],
        "deliveries": [submission(item) for item in deliveries],
    }


def _compliance(
    receipt: Run | None,
    index: Layout,
    links: dict[tuple[str, str], Observation],
    versions: dict,
    deliveries: list[SubmissionReceipt],
) -> dict | None:
    """Score required subject checks only against their captured submission evidence."""
    if not receipt or not receipt.project or not receipt.protocol:
        return None
    candidates = {}
    for item, version in zip(
        [*index.submissions, *deliveries],
        [*versions["submissions"], *versions["deliveries"]],
        strict=True,
    ):
        if (
            isinstance(item, SubmissionReceipt)
            and (
                item.rejection is not None
                or (item.scoped_decision is not None
                    and item.scoped_decision.disposition != "accepted")
            )
        ):
            continue
        if item.check is None:
            continue
        audit = _audit_for(item.check, links, receipt)
        number = item.check.finding_index
        if (
            audit is None
            or audit.protocol_sha256 != receipt.protocol.protocol_sha256
            or number >= len(audit.findings)
        ):
            continue
        finding = audit.findings[number]
        ref = _finding_ref(item.check)
        checks = candidates.setdefault((finding.subject_id, finding.requirement.id), {})
        checks.setdefault(ref, (finding, item.check, []))[2].append((item, version))

    completion = completion_audit(receipt)
    workspace_checks = {}
    if completion and completion.protocol_sha256 == receipt.protocol.protocol_sha256:
        workspace_checks = {
            (finding.subject_id, finding.requirement.id): (i, finding)
            for i, finding in enumerate(completion.findings)
        }
    outputs = {artifact_path(path) for path in receipt.project.outputs or []}
    rows = []
    for subject in receipt.project.subjects:
        for requirement in receipt.project.protocol.requirements:
            if requirement.level != "required" or requirement.applies_to != subject.kind:
                continue
            key = (subject.id, requirement.id)
            checks = candidates.get(key, {})
            workspace = workspace_checks.get(key)
            statuses = set()
            reasons = set()
            accepted = []
            bindings = set()
            for finding, designation, comparisons in checks.values():
                observed = {
                    artifact_path(item.artifact)
                    for item, result in comparisons
                    if item.artifact and result["status"] == "match"
                }
                evidence = {
                    artifact_path(ev.path) if ev.path and ev.state == "read" and ev.sha256 else None
                    for ev in finding.evidence.values()
                }
                required = evidence
                if isinstance(designation, CompletionCheck) and outputs:
                    # The receipt captures reference inputs. Bind the declared outputs
                    # separately to the files actually delivered.
                    required = evidence & outputs
                fully_bound = (
                    bool(required)
                    and None not in evidence
                    and required <= observed
                    and all(result["status"] == "match" for _, result in comparisons)
                    and finding.requirement == requirement
                    and all(
                        role in subject.evidence
                        and ev.path
                        and artifact_path(subject.evidence[role]) == artifact_path(ev.path)
                        for role, ev in finding.evidence.items()
                    )
                )
                assert finding.outcome is not None
                if finding.outcome.verdict == Verdict.UNDETERMINED:
                    reasons.add(finding.outcome.assessment.value)
                if not fully_bound:
                    reasons.add(
                        "version_mismatch"
                        if any(result["status"] == "mismatch" for _, result in comparisons)
                        else "incomplete_evidence_binding"
                    )
                if fully_bound and finding.outcome.verdict != Verdict.UNDETERMINED:
                    statuses.add(finding.status.value)
                    accepted.append(
                        bool(finding.disposition and finding.disposition.decision == "accepted")
                    )
                    bindings.update(
                        "delivered" if isinstance(item, SubmissionReceipt) else "recorded"
                        for item, _ in comparisons
                    )
            if len(statuses) > 1:
                reasons.add("conflicting_verdicts")
            if not checks:
                reasons.add("no_bound_check")
                if workspace:
                    item = workspace[1]
                    assert item.outcome is not None
                    if item.outcome.verdict == Verdict.UNDETERMINED:
                        reasons.add(item.outcome.assessment.value)
                elif receipt.confirmation_checks and receipt.confirmation_checks.detail:
                    assessment = receipt.confirmation_checks.assessment
                    reasons.add(assessment.value if assessment else "workspace_audit_incomplete")
            status = next(iter(statuses)) if len(statuses) == 1 and not reasons else "unresolved"
            rows.append(
                {
                    "subject": subject.id,
                    "requirement": requirement.id,
                    "status": status,
                    "checks": list(checks),
                    "workspace_check": f"completion/finding/{workspace[0]}" if workspace else None,
                    "reasons": sorted(reasons),
                    "accepted_deviation": status == "failed" and all(accepted),
                    "bindings": sorted(bindings) if status != "unresolved" else [],
                }
            )
    passed = sum(row["status"] == "passed" for row in rows)
    failed = sum(row["status"] == "failed" for row in rows)
    not_applicable = sum(row["status"] == "not_applicable" for row in rows)
    applicable = len(rows) - not_applicable
    return {
        "passed": passed,
        "failed": failed,
        "unresolved": applicable - passed - failed,
        "accepted_deviations": sum(row["accepted_deviation"] for row in rows),
        "applicable": applicable,
        "not_applicable": not_applicable,
        "percent": 100 * passed / applicable if applicable else None,
        "requirements": rows,
    }


def _disposed(record: dict, receipt: Run | None):
    """Findings with a recorded scientific disposition, by review reference."""
    completion = completion_audit(receipt)
    for i, finding in enumerate(completion.findings if completion else []):
        if finding.disposition:
            yield f"completion/finding/{i}", finding
    for item in record["findings"]:
        if item.get("disposition"):
            finding = Finding.model_validate(
                {key: value for key, value in item.items() if key in Finding.model_fields}
            )
            yield item["ref"], finding


def _subagent_workers(sessions: Sequence[ObservedSession]) -> list[Worker]:
    """Place each subagent under the recorded tool call that launched it."""
    calls = {
        # Observations follow file order, so a saved result replaces its call.
        (session.session_id, obs.tool_call_id): obs.id
        for session in sessions for obs in session.observations
        if obs.kind in {"tool_call", "tool_result"} and obs.tool_call_id
    }
    return [
        Worker(
            parent={"session_id": key[0], "observation_id": calls[key]},
            child_session_id=session.session_id, label=session.label,
        )
        for session in sessions
        if (key := (session.parent_session_id, session.parent_tool_call_id)) in calls
    ]


def write_review(
    out: Path,
    *,
    run: Path | None = None,
    sessions: list[Path] | None = None,
    claude_sessions: list[Path] | None = None,
    codex_sessions: list[Path] | None = None,
    antigravity_sessions: list[Path] | None = None,
    layout: Path | None = None,
    label: str | None = None,
    submissions: list[Path] | None = None,
    follow_ups: list[Path] | None = None,
    stage_runs: list[Path] | None = None,
    experiment: Experiment | None = None,
    coverage: Path | None = None,
    observed_sessions: Sequence[ObservedSession] | None = None,
    capture: dict | None = None,
    replace_snapshot: bool = False,
) -> None:
    viewed = read_coverage(coverage) if coverage else None
    run_bytes = run.read_bytes() if run else None
    receipt = Run.model_validate_json(run_bytes) if run_bytes is not None else None
    paths = list(sessions or [])
    missing_root = False
    if run:
        root = run.with_name("pi.jsonl")
        if root.is_file():
            paths.insert(0, root)
        else:
            missing_root = True
    other_sessions = bool(claude_sessions or codex_sessions or antigravity_sessions)
    if observed_sessions is not None and (paths or run or other_sessions or layout or submissions):
        raise ValueError("Captured sessions must be reviewed separately from a scoped run.")
    if observed_sessions is None and not any(
        (paths, run, other_sessions, experiment, follow_ups, stage_runs)
    ):
        raise ValueError("Supply a run receipt, a recorded session, or an audit.")
    audits = [Audit.model_validate_json(path.read_bytes()) for path in follow_ups or []]
    stage_experiment_runs: list[ExperimentRun] = []
    if stage_runs:
        from kestrel.pipelines.stage_runner import StageRunRecord

        for path in dict.fromkeys(path.resolve() for path in stage_runs):
            stage = StageRunRecord.model_validate_json(path.read_bytes())
            if stage.handoff_audit is None or not stage.handoff_audit.findings:
                raise ValueError(f"No handoff audit recorded in {path}.")
            audits.append(stage.handoff_audit)
            if experiment is None and not (paths or run or other_sessions):
                findings = stage.handoff_audit.findings
                statuses = {finding.status for finding in findings}
                stage_experiment_runs.append(ExperimentRun(
                    id=findings[0].subject_id,
                    scenario=stage.stage_id,
                    agent="Local Python",
                    arm="advisory" if stage.handoff_advisory else "record-only",
                    status="completed" if stage.status == "completed" else "unfinished",
                    final_check="failed" if Status.FAILED in statuses else (
                        "passed" if statuses == {Status.PASSED} else "unavailable"
                    ),
                    wall_seconds=stage.elapsed_seconds,
                    expected_checks=[
                        ExpectedCheck(
                            subject=finding.subject_id, requirement=finding.requirement.id
                        )
                        for finding in findings
                    ],
                ))
    if stage_experiment_runs:
        experiment = Experiment(
            title=label or "Pipeline handoff review", runs=stage_experiment_runs
        )
    if other_sessions and (run or paths or submissions):
        raise ValueError("Other agent transcripts do not accept Pi runs, sessions, or submissions.")
    indexed = list(observed_sessions or [])
    indexed.extend(read_pi_session(path) for path in dict.fromkeys(p.resolve() for p in paths))
    if claude_sessions:
        indexed.extend(read_claude_sessions(claude_sessions))
    if codex_sessions:
        indexed.extend(read_codex_sessions(codex_sessions))
    if antigravity_sessions:
        indexed.extend(read_antigravity_session(path) for path in antigravity_sessions)
    record = build_research_record(indexed)
    links = {
        (session.session_id, obs.id): obs for session in indexed for obs in session.observations
    }
    raw = {}
    for session in indexed:
        if observed_sessions is not None or session.source_format != "pi_session/v3":
            continue
        observations = {obs.record.line: obs for obs in session.observations}
        with Path(session.source_path).open("rb") as stream:
            for line, data in enumerate(stream, 1):
                if line > session.complete_lines:
                    break
                if obs := observations.get(line):
                    if hashlib.sha256(data).hexdigest() != obs.record.sha256:
                        raise ValueError("Pi record changed during export")
                    raw.setdefault(session.session_id, {})[obs.id] = data.decode("utf-8")
        if len(raw.get(session.session_id, {})) != len(observations):
            raise ValueError("Pi records disappeared during export")
    index = Layout.model_validate_json(layout.read_bytes()) if layout else Layout()
    placed = {worker.child_session_id for worker in index.workers}
    index.workers.extend(
        worker for worker in _subagent_workers(indexed) if worker.child_session_id not in placed
    )
    children = {worker.child_session_id: worker.parent.session_id for worker in index.workers}
    if len(children) != len(index.workers):
        raise ValueError("Each worker session can have only one recorded parent")
    for child in children:
        seen = {child}
        parent = children.get(child)
        while parent in children:
            if parent in seen:
                raise ValueError("Worker relationships contain a cycle")
            seen.add(parent)
            parent = children[parent]
    available = {session.session_id for session in indexed}
    if experiment and any(row.session and row.session not in available for row in experiment.runs):
        raise ValueError("An experiment run refers to an unavailable native session.")
    missing_workers = children.keys() - available
    required = [worker.parent for worker in index.workers] + [
        submission.source for submission in index.submissions
    ]
    evidence = [
        endpoint for handoff in index.handoffs for endpoint in (handoff.sender, handoff.receiver)
    ] + [submission.check for submission in index.submissions if submission.check]
    for entry in [
        *required,
        *[entry for entry in evidence if entry.session_id not in missing_workers],
    ]:
        if _key(entry) not in links:
            raise ValueError(
                f"Stage index refers to an unavailable Pi observation "
                f"{entry.observation_id!r} in session {entry.session_id!r}"
            )

    deliveries = []
    for path in submissions or []:
        delivery = SubmissionReceipt.model_validate_json(path.read_bytes())
        if run_bytes is None or hashlib.sha256(run_bytes).hexdigest() != delivery.run_sha256:
            raise ValueError("Submission receipt does not identify the supplied run.")
        if isinstance(delivery.check, Check):
            obs = links.get(_key(delivery.check))
            if obs is None or obs.record.sha256 != delivery.check_record_sha256:
                raise ValueError("Submission receipt does not identify an available audit record.")
        else:
            audit = completion_audit(receipt)
            if audit is None or delivery.check.finding_index >= len(audit.findings):
                raise ValueError(
                    "Submission receipt does not identify an available completion finding."
                )
        config = receipt.project.scoped_handoff if receipt and receipt.project else None
        is_scoped = config is not None and config.artifact == delivery.artifact
        if is_scoped != (delivery.scoped_decision is not None):
            raise ValueError("Submission receipt does not match the run's scoped handoff policy.")
        deliveries.append(delivery)

    known = available | children.keys()
    if not index.session_labels.keys() <= known or any(
        not label.strip() for label in index.session_labels.values()
    ):
        raise ValueError("Session labels must name known sessions and contain text")
    assigned = [session for stage in index.stages for session in stage.sessions]
    if len(assigned) != len(set(assigned)) or not set(assigned) <= known:
        raise ValueError(
            "Stage sessions must be unique and identified by a trace or worker relationship"
        )
    remaining = sorted(known - set(assigned))
    if observed_sessions is not None:
        by_format: dict[str, list[str]] = {}
        for session in indexed:
            by_format.setdefault(session.source_format, []).append(session.session_id)
            workspace = Path(session.workspace).name if session.workspace else "Saved session"
            short = session.session_id.rpartition("/agent-")[2][-8:]
            index.session_labels[session.session_id] = f"{session.label or workspace} ({short})"
        names = {
            "pi_session/v3": "Pi",
            "claude_jsonl/v1": "Claude Code",
            "codex_rollout/v1": "Codex",
            "gemini_jsonl/v1": "Gemini CLI",
            "antigravity_jsonl/v1": "Antigravity",
            "opencode_db/v1": "OpenCode",
            "opencode_export/v1": "OpenCode exports",
        }
        index.stages.extend(
            Stage(name=names[fmt], sessions=group) for fmt, group in sorted(by_format.items())
        )
        for source in record["sources"]:
            source.pop("source_path", None)
        record["observations"] = [
            {key: value for key, value in obs.items() if value is not None}
            for obs in record["observations"]
        ]
    elif other_sessions:
        if remaining:
            only_claude = claude_sessions and not (codex_sessions or antigravity_sessions)
            name = "Claude Code" if only_claude else "Runs"
            index.stages.append(Stage(name=name, sessions=remaining))
        names = {
            "claude_jsonl/v1": "Claude Code",
            "codex_rollout/v1": "Codex",
            "antigravity_jsonl/v1": "Antigravity",
        }
        by_session = {
            session.session_id: session.label or names[session.source_format]
            for session in indexed
        }
        for stage in index.stages:
            for number, identity in enumerate(stage.sessions, 1):
                name = by_session.get(identity, "Worker")
                if len(stage.sessions) > 1:
                    name += f" {number}"
                index.session_labels.setdefault(identity, name)
        # The dashboard links to normalized records. Keep native transcripts and paths local.
        for source in record["sources"]:
            source.pop("source_path", None)
    elif remaining:
        index.stages.append(
            Stage(
                name="Pi session" if len(known) == 1 else "Other recorded sessions",
                sessions=remaining,
            )
        )
    assets = files("kestrel.reports").joinpath("review_assets")
    versions = _version_review(
        index,
        links,
        receipt,
        available,
        deliveries,
    )
    payload = {
        "experiment": experiment.model_dump(mode="json") if experiment else None,
        "capture": capture,
        "run": receipt.model_dump(
            mode="json", exclude={"proposal_reviews": {"__all__": {"project", "transcript"}}},
        ) if receipt else None,
        "label": label,
        "missing_root": missing_root,
        "record": record,
        "raw": raw,
        "index": {
            **index.model_dump(mode="json"),
            "handoffs": [
                item.model_dump(mode="json", exclude_none=True) for item in index.handoffs
            ],
        },
        "versions": versions,
        "compliance": _compliance(receipt, index, links, versions, deliveries),
        "deliveries": [delivery.model_dump(mode="json") for delivery in deliveries],
        "follow_ups": [
            *(
                [receipt.preflight.audit.model_dump(mode="json")]
                if receipt and receipt.preflight and receipt.preflight.audit
                else []
            ),
            *[report.model_dump(mode="json") for report in audits],
        ],
        "coverage": viewed
        and {
            "viewed": viewed.model_dump(mode="json")["viewed"],
            "dispositions": {
                ref: evidence_views(ref, finding, viewed)
                for ref, finding in _disposed(record, receipt)
            },
        },
    }
    # JSON stays inert, including if a trace contains closing script tags.
    separators = (",", ":") if capture is not None else None
    replacements = {
        "DATA": json.dumps(payload, separators=separators).replace("<", "\\u003c"),
        "D3LICENSE": assets.joinpath("LICENSE").read_text(encoding="utf-8"),
        "D3": assets.joinpath("d3-hierarchy.min.js")
        .read_text(encoding="utf-8")
        .split("//# sourceMappingURL")[0],
        "CSS": assets.joinpath("review.bundle.css").read_text(encoding="utf-8"),
        "JS": assets.joinpath("review.bundle.js").read_text(encoding="utf-8"),
        "WORDMARK": base64.b64encode(assets.joinpath("futurehouse.svg").read_bytes()).decode(),
    }
    template = assets.joinpath("review.html").read_text(encoding="utf-8")
    html = re.sub(r"@@([A-Z0-9]+)@@", lambda match: replacements[match[1]], template)
    if replace_snapshot:
        atomic_write_text(out, html)
    else:
        with out.open("x", encoding="utf-8") as stream:
            stream.write(html)
