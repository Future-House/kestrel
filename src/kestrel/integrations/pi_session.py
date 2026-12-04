"""Read a saved Pi session without executing Pi or copying its content."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from pydantic import ValidationError

from kestrel.models.observation import Observation, ObservedSession, RecordRef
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
from kestrel.verification import Audit

_MONITOR_OUTCOMES = {"checked", "no_matching_subject", "unavailable"}
_RUNTIME_EVENTS = {
    "session_start",
    "session_shutdown",
    "agent_start",
    "agent_settled",
    "session_compact_failed",
    "ui_prompt_start",
    "ui_prompt_end",
}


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
        elif role == "bashExecution":
            obs.kind = "user_bash"
            code = message.get("exitCode")
            obs.failed = (
                True
                if message.get("cancelled") is True
                else code != 0
                if type(code) is int
                else None
            )
        elif role in ("user", "system"):
            obs.kind = role
    elif kind in ("usage", "compaction", "branch_summary"):
        obs.excluded_usage = kind == "usage" or isinstance(entry.get("usage"), dict)
    elif kind == "custom_message" and entry.get("customType") == "kestrel.feedback/v1":
        obs.kind = "feedback"
        obs.origin = "kestrel_reported"
    elif kind == "custom" and entry.get("customType") == "kestrel.runtime/v1":
        data = _object(entry.get("data"))
        event = _text(data.get("event"))
        if event in _RUNTIME_EVENTS:
            obs.kind = event
            failed = data.get("failed")
            obs.failed = failed if isinstance(failed, bool) else None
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


def read_pi_session(path: Path) -> ObservedSession:
    """Read complete lines from one Pi v3 file, in file order across all branches."""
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
                has_parent = bool(entry.get("parentSession"))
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
    return ObservedSession(
        source_format="pi_session/v3",
        session_id=session_id,
        source_path=str(path.resolve()),
        source_prefix_sha256=digest.hexdigest(),
        complete_lines=count,
        ignored_partial_tail=tail,
        observations=observations,
        has_parent_session=has_parent,
    )
