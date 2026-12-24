"""Read a saved Pi session without executing Pi or copying its content."""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
from collections.abc import Collection, Iterator
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO

from pydantic import ValidationError

from kestrel.models.observation import (
    ArtifactVersion,
    ModelTelemetry,
    Observation,
    ObservedSession,
    RecordedToolCall,
    RecordRef,
)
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
    reason = _text(message.get("stopReason"))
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
            "pi_stop_reason": reason,
            "truncated": reason == "length" if reason in ("length", "stop", "toolUse") else None,
            "provider_routing_change": None,
            "explicit_refusal": None,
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
            content = message.get("content")
            if isinstance(content, list):
                obs.tool_calls = [
                    RecordedToolCall(id=call_id, name=name)
                    for item in content
                    if (block := _object(item)).get("type") == "toolCall"
                    and (call_id := _text(block.get("id")))
                    and (name := _text(block.get("name")))
                ] or None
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
            obs.origin = "kestrel_reported"
            failed = data.get("failed")
            obs.failed = failed if isinstance(failed, bool) else None
    elif kind == "custom" and entry.get("customType") == "kestrel.artifact/v1":
        data = _object(entry.get("data"))
        obs.origin = "kestrel_reported"
        obs.kind = "artifact_version"
        obs.tool_call_id = _text(data.get("toolCallId"))
        with suppress(ValidationError):
            obs.artifact = ArtifactVersion.model_validate(data.get("version"))
    elif kind == "custom" and entry.get("customType") in ("kestrel.audit/v1", "kestrel.monitor/v1"):
        data = _object(entry.get("data"))
        obs.origin = "kestrel_reported"
        obs.kind = "verification"
        obs.tool_call_id = _text(data.get("toolCallId"))
        obs.probe_elapsed_seconds = _number(data.get("probeElapsedSeconds"))
        obs.monitor_reason = _text(data.get("reason"))
        obs.monitor_path = _text(data.get("changedPath"))
        if entry["customType"] == "kestrel.audit/v1":
            try:
                obs.audit = Audit.model_validate(data.get("audit"))
                obs.monitor_outcome = "checked"
            except ValidationError:
                obs.monitor_outcome = "unavailable"
                obs.monitor_reason = "invalid_audit_record"
        else:
            outcome = _text(data.get("outcome"))
            obs.monitor_outcome = outcome if outcome in _MONITOR_OUTCOMES else "unavailable"
    return obs


def _trace_lines(stream: BinaryIO) -> Iterator[bytes]:
    remaining = 8 * 1024 * 1024
    while raw := stream.readline(remaining + 1):
        remaining -= len(raw)
        if remaining < 0:
            raise ValueError("trace source exceeds 8 MiB")
        yield raw


def _visible_message(entry: dict, role: str) -> dict:
    content = _object(entry.get("message")).get("content")
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    text, calls = [], []
    for index, item in enumerate(content if isinstance(content, list) else []):
        block = _object(item)
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            text.append({"index": index, "text": block["text"]})
        elif role == "assistant" and block.get("type") == "toolCall":
            calls.append(
                {"index": index, "id": _text(block.get("id")), "name": _text(block.get("name"))}
            )
    return {"role": role, "text_blocks": text or None, "tool_calls": calls or None}


def read_pi_trace(
    path: Path, project: Path, roles: Collection[str]
) -> tuple[ObservedSession, dict[str, dict]]:
    """Read observations and selected visible content from the same authorized source bytes."""
    if not roles or set(roles) - {"user", "assistant"}:
        raise ValueError("select user or assistant trace text explicitly")
    project = project.resolve(strict=True)
    if not project.is_dir():
        raise ValueError("trace project must be a directory")
    path = path.parent.resolve(strict=True) / path.name
    content: dict[str, dict] = {}
    # Do not follow a replaced session symlink or block opening a named pipe.
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if path.is_symlink() or not path.is_file():
        raise ValueError("trace source must be a regular file, not a symlink")
    with open(path, "rb", opener=lambda p, _: os.open(p, flags)) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("trace source must be a regular file")
        session = _read_pi_session(path, _trace_lines(stream), project, roles, content)
    return session, content


def read_pi_session(path: Path) -> ObservedSession:
    """Read complete lines from one Pi v3 file, in file order across all branches."""
    with path.open("rb") as stream:
        return _read_pi_session(path, stream)


def _read_pi_session(
    path: Path,
    records: Iterator[bytes],
    project: Path | None = None,
    roles: Collection[str] = (),
    content: dict[str, dict] | None = None,
) -> ObservedSession:
    digest = hashlib.sha256()
    count = 0
    tail = False
    session_id = None
    workspace = None
    seen: dict[str, str] = {}
    observations = []
    selections: dict[str, tuple[str | None, str | None, RecordRef]] = {}
    for line, raw in enumerate(records, 1):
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
            workspace = _text(entry.get("cwd"))
            if project is not None:
                if entry.get("cwd") != str(project):
                    raise ValueError("session header cwd does not match the authorized project")
                if entry.get("parentSession") is not None:
                    raise ValueError("forked sessions may inherit content outside the project")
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
        obs = _observe(entry, RecordRef(line=line, sha256=checksum), kind, session_id)
        selection = selections.get(parent)
        if kind == "model_change":
            selection = (_text(entry.get("provider")), _text(entry.get("modelId")), obs.record)
        if selection is not None:
            selections[entry_id] = selection
        if obs.kind == "assistant" and obs.usage:
            obs.model_telemetry = ModelTelemetry(
                requested_provider=selection[0] if selection else None,
                requested_model=selection[1] if selection else None,
                request_record=selection[2] if selection else None,
                reported_provider=obs.usage.provider, reported_model=obs.usage.model,
                stop_reason=obs.usage.extra["pi_stop_reason"],
                truncated=obs.usage.extra["truncated"],
            )
        observations.append(obs)
        if content is not None and kind == "message" and obs.kind in roles:
            content[entry_id] = _visible_message(entry, obs.kind)
    if session_id is None:
        raise ValueError("missing complete Pi v3 session header")
    tool_links: dict[str, list[str]] = {}
    for obs in observations:
        if obs.kind == "tool_result" and obs.tool_call_id:
            tool_links.setdefault(obs.tool_call_id, []).append(obs.id)
    by_id = {obs.id: obs for obs in observations}

    def descends(leaf: Observation, ancestor: str) -> bool:
        parent = leaf.parent_id
        while parent is not None:
            if parent == ancestor:
                return True
            parent = by_id[parent].parent_id
        return False

    for obs in observations:
        if obs.kind not in ("verification", "artifact_version") or not obs.tool_call_id:
            continue
        ids = tool_links.get(obs.tool_call_id, [])
        if len(ids) == 1 and (descends(by_id[ids[0]], obs.id) or descends(obs, ids[0])):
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
        workspace=workspace,
    )
