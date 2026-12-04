"""Project a saved Pi session into linked observations without copying its content."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from kestrel.models.common import StrictModel
from kestrel.models.usage import (
    Completeness,
    CostAmount,
    CostKind,
    TokenCounts,
    UsageQuery,
    UsageScope,
    UsageSnapshot,
    UsageSource,
)
from kestrel.usage.aggregate import sum_snapshots
from kestrel.verification import Audit


class RecordRef(StrictModel):
    line: int
    sha256: str


class Observation(StrictModel):
    id: str
    parent_id: str | None
    record: RecordRef
    origin: Literal["harness_recorded", "kestrel_reported"] = "harness_recorded"
    kind: str
    recorded_at: str | None = None
    usage: UsageSnapshot | None = None
    thinking_level: str | None = None
    tool_name: str | None = None
    tool_call_id: str | None = None
    tool_result_id: str | None = None
    failed: bool | None = None
    excluded_usage: bool = False
    audit: Audit | None = None
    monitor_outcome: Literal["checked", "no_matching_subject", "unavailable"] | None = None
    probe_elapsed_seconds: float | None = None


class Summary(StrictModel):
    assistant_messages: int
    messages_with_token_total: int
    assistant_tokens: TokenCounts | None
    assistant_cache_write_tokens: int | None
    provider_reported_usd_subtotal: float | None
    catalog_estimated_usd_subtotal: float | None
    assistant_messages_without_cost: int
    assistant_failures_or_aborts: int
    excluded_usage_records: int
    tool_results: int
    tool_failures: int
    tool_results_without_outcome: int
    finding_counts: dict[str, int]
    audit_seconds_sum: float | None
    probe_seconds_sum: float | None
    probe_timed_records: int
    monitor_outcomes: dict[str, int]
    budget_usd: float | None
    budget_status: Literal["above", "within_assistant_scope", "indeterminate"] | None


class PublicationSummary(StrictModel):
    schema_version: Literal["kestrel.trajectory_publication/v1"] = (
        "kestrel.trajectory_publication/v1"
    )
    source_format: Literal["pi_session/v3"] = "pi_session/v3"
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


_MONITOR_OUTCOMES = {"checked", "no_matching_subject", "unavailable"}


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _number(value: object) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        if value >= 0 and math.isfinite(value):
            return float(value)
    except OverflowError:
        pass
    return None


def _assistant_usage(message: dict, entry_id: str, session_id: str) -> UsageSnapshot:
    usage = _object(message.get("usage"))
    total = _count(usage.get("totalTokens"))

    # Several Pi providers initialize ordinary counters to zero before usage arrives.
    # Keep a zero only when a positive total exists, or for an optional breakdown field.
    def counter(key: str) -> int | None:
        value = _count(usage.get(key))
        return value if total or value else None

    tokens = TokenCounts(
        input=counter("input"),
        output=counter("output"),
        total=total or None,
        cached=counter("cacheRead"),
        reasoning=_count(usage.get("reasoning")),
    )
    provider = _text(message.get("provider"))
    model = _text(message.get("model"))
    cost_fields = _object(usage.get("cost"))
    billed = cost_fields.get("totalFromProvider") is True
    amount = _number(cost_fields.get("total"))
    cost = None
    if amount is not None and (billed or amount > 0):
        cost = CostAmount(
            amount=amount,
            currency="USD",
            kind=CostKind.PROVIDER_OBSERVED if billed else CostKind.ESTIMATE,
            attribution_scope="pi_assistant_message",
        )
    return UsageSnapshot(
        snapshot_id=entry_id,
        scope=UsageScope.EXECUTION,
        query=UsageQuery(run_id=session_id, execution_id=entry_id, execution_type="pi_message"),
        provider=provider,
        model=model,
        source=(UsageSource.PROVIDER_OBSERVED if billed and cost else UsageSource.UNKNOWN),
        completeness=Completeness.PARTIAL,
        tokens=tokens,
        cost=cost,
        extra={
            "cache_write_tokens": counter("cacheWrite"),
            "pi_api": _text(message.get("api")),
            "catalog_components_usd": {
                component: _number(cost_fields.get(component))
                for component in ("input", "output", "cacheRead", "cacheWrite")
                if cost
            },
            "pricing_basis": (
                "pi_provider_reported" if billed else "pi_model_catalog" if cost else None
            ),
        },
    )


def _observe(entry: dict, ref: RecordRef, kind: str, session_id: str) -> Observation:
    obs = Observation(
        id=entry["id"],
        parent_id=entry.get("parentId"),
        record=ref,
        kind=kind,
        recorded_at=_text(entry.get("timestamp")),
    )
    if kind == "message":
        message = _object(entry.get("message"))
        role = message.get("role")
        if role == "assistant":
            obs.kind = "assistant"
            obs.usage = _assistant_usage(message, obs.id, session_id)
            obs.thinking_level = _text(message.get("thinkingLevel"))
            reason = _text(message.get("stopReason"))
            obs.failed = reason in ("error", "aborted") if reason else None
        elif role == "toolResult":
            obs.kind = "tool_result"
            obs.tool_call_id = _text(message.get("toolCallId"))
            obs.tool_name = _text(message.get("toolName"))
            failed = message.get("isError")
            obs.failed = failed if isinstance(failed, bool) else None
            obs.excluded_usage = isinstance(message.get("usage"), dict)
        elif role in ("user", "system"):
            obs.kind = role
    elif kind in ("usage", "compaction", "branch_summary"):
        obs.excluded_usage = kind == "usage" or isinstance(entry.get("usage"), dict)
    elif kind == "custom" and entry.get("customType") in ("kestrel.audit/v1", "kestrel.monitor/v1"):
        data = _object(entry.get("data"))
        obs.origin = "kestrel_reported"
        obs.kind = "verification"
        obs.tool_call_id = _text(data.get("toolCallId"))
        obs.probe_elapsed_seconds = _number(data.get("probeElapsedSeconds"))
        if entry["customType"] == "kestrel.audit/v1":
            try:
                obs.audit = Audit.model_validate(data.get("audit"))
                obs.monitor_outcome = "checked"
            except ValidationError:
                obs.monitor_outcome = "unavailable"
        else:
            outcome = _text(data.get("outcome"))
            obs.monitor_outcome = outcome if outcome in _MONITOR_OUTCOMES else "unavailable"
    return obs


def _summarize(observations: list[Observation], budget_usd: float | None) -> Summary:
    usage = [o.usage for o in observations if o.usage is not None]
    summed = sum_snapshots(usage)
    token_coverage = sum(u.tokens.total is not None for u in usage)
    tokens = summed.tokens if summed else None
    if tokens is not None and token_coverage != len(usage):
        # The generic aggregator can infer totals from input + output; in Pi, this
        # can omit cache reads/writes, so require an explicit total for every message.
        tokens.total = None
    cached_writes = [u.extra.get("cache_write_tokens") for u in usage]
    audits = [o.audit for o in observations if o.audit is not None]
    probes = [o.probe_elapsed_seconds for o in observations if o.probe_elapsed_seconds is not None]
    tools = [o for o in observations if o.kind == "tool_result"]
    costs = [u.cost for u in usage if u.cost is not None]
    reported = [c.amount for c in costs if c.kind == CostKind.PROVIDER_OBSERVED]
    estimated = [c.amount for c in costs if c.kind == CostKind.ESTIMATE]
    status = None
    if budget_usd is not None:
        known = sum(Decimal(str(cost)) for cost in reported + estimated)
        if known > Decimal(str(budget_usd)):
            status = "above"
        elif costs and len(costs) == len(usage):
            status = "within_assistant_scope"
        else:
            status = "indeterminate"
    return Summary(
        assistant_messages=len(usage),
        messages_with_token_total=token_coverage,
        assistant_tokens=tokens,
        assistant_cache_write_tokens=(
            sum(cached_writes) if cached_writes and None not in cached_writes else None
        ),
        provider_reported_usd_subtotal=math.fsum(reported) if reported else None,
        catalog_estimated_usd_subtotal=math.fsum(estimated) if estimated else None,
        assistant_messages_without_cost=len(usage) - len(costs),
        assistant_failures_or_aborts=sum(o.failed is True for o in observations if o.usage),
        excluded_usage_records=sum(o.excluded_usage for o in observations),
        tool_results=len(tools),
        tool_failures=sum(o.failed is True for o in tools),
        tool_results_without_outcome=sum(o.failed is None for o in tools),
        finding_counts=dict(Counter(f.status.value for a in audits for f in a.findings)),
        audit_seconds_sum=math.fsum(a.elapsed_seconds for a in audits) if audits else None,
        probe_seconds_sum=math.fsum(probes) if probes else None,
        probe_timed_records=len(probes),
        monitor_outcomes=dict(
            Counter(o.monitor_outcome for o in observations if o.monitor_outcome)
        ),
        budget_usd=budget_usd,
        budget_status=status,
    )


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


def read_pi_trajectory(path: Path, *, budget_usd: float | None = None) -> Trajectory:
    """Read complete lines from one Pi v3 file, in file order across all branches."""
    if budget_usd is not None and _number(budget_usd) is None:
        raise ValueError("budget must be a finite nonnegative USD amount")
    digest = hashlib.sha256()
    count = 0
    tail = False
    session_id = None
    seen: dict[str, str] = {}
    observations = []
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.endswith(b"\n"):
                tail = True
                break
            try:
                entry = _object(json.loads(raw))
            except (ValueError, UnicodeError) as exc:
                raise ValueError(f"invalid JSON at complete session line {line}") from exc
            digest.update(raw)
            count += 1
            if line == 1:
                session_id = _text(entry.get("id"))
                if entry.get("type") != "session" or entry.get("version") != 3 or not session_id:
                    raise ValueError("expected a Pi v3 session header")
                continue
            entry_id = _text(entry.get("id"))
            kind = _text(entry.get("type"))
            parent = entry.get("parentId")
            if (
                not entry_id
                or not kind
                or kind == "session"
                or (parent is not None and (not isinstance(parent, str) or parent not in seen))
            ):
                raise ValueError(f"invalid entry identity or parent at session line {line}")
            checksum = hashlib.sha256(raw).hexdigest()
            if entry_id in seen:
                if seen[entry_id] != checksum:
                    raise ValueError(f"conflicting duplicate entry at session line {line}")
                continue
            seen[entry_id] = checksum
            observations.append(
                _observe(entry, RecordRef(line=line, sha256=checksum), kind, session_id)
            )
    if session_id is None:
        raise ValueError("missing complete Pi v3 session header")
    tool_links: dict[str, list[str]] = {}
    for obs in observations:
        if obs.kind == "tool_result" and obs.tool_call_id:
            tool_links.setdefault(obs.tool_call_id, []).append(obs.id)
    for obs in observations:
        if obs.kind == "verification" and obs.tool_call_id:
            ids = tool_links.get(obs.tool_call_id, [])
            if len(ids) == 1:
                obs.tool_result_id = ids[0]
    summary = _summarize(observations, budget_usd)
    return Trajectory(
        session_id=session_id,
        source_path=str(path.resolve()),
        observations=observations,
        subject_verification=_by_subject(observations),
        publication=PublicationSummary(
            source_prefix_sha256=digest.hexdigest(),
            complete_lines=count,
            ignored_partial_tail=tail,
            summary=summary,
        ),
    )
