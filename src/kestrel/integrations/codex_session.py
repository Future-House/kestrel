"""Read the local records of a Codex 0.174.0 paginated rollout."""

import hashlib
import json
from pathlib import Path

from kestrel.models.observation import Observation, ObservedSession, RecordRef
from kestrel.models.usage import Completeness, TokenCounts, UsageScope, UsageSnapshot, UsageSource

SOURCE_FORMAT = "codex_rollout/v1"
_VERSION = "0.174.0"
_COUNTERS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "total": "total_tokens",
    "cached": "cached_input_tokens",
    "reasoning": "reasoning_output_tokens",
}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def read_codex_session(path: Path) -> ObservedSession:
    """Project saved response usage and tool records without fetching ancestor history."""
    digest = hashlib.sha256()
    session_id = None
    has_parent = False
    count = 0
    tail = False
    observations: list[Observation] = []
    responses: dict[tuple[str, str], UsageSnapshot] = {}
    calls: dict[str, set[str]] = {}
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.endswith(b"\n"):
                tail = True
                break
            try:
                record = json.loads(raw)
                if not isinstance(record, dict) or not isinstance(record.get("payload"), dict):
                    raise ValueError
            except (ValueError, UnicodeError) as exc:
                raise ValueError(f"invalid Codex record at complete line {line}") from exc
            digest.update(raw)
            count += 1
            kind, payload = record.get("type"), record["payload"]
            if line == 1:
                session_id = _text(payload.get("id"))
                if (
                    kind != "session_meta"
                    or session_id is None
                    or session_id != payload.get("session_id")
                    or payload.get("cli_version") != _VERSION
                    or payload.get("history_mode") != "paginated"
                ):
                    raise ValueError(f"expected a Codex {_VERSION} paginated rollout header")
                has_parent = (
                    payload.get("forked_from_id") is not None
                    or payload.get("history_base") is not None
                )
                continue
            if kind == "session_meta":
                raise ValueError(f"unexpected Codex rollout header at line {line}")
            timestamp = _text(record.get("timestamp"))
            checksum = hashlib.sha256(raw).hexdigest()
            ref = RecordRef(line=line, sha256=checksum)
            if kind == "token_usage_record" and payload.get("thread_id") == session_id:
                # Only this rollout's per-response measurement is additive, never
                # cumulative turn/thread totals or event_msg token_count snapshots.
                turn = _text(payload.get("turn_id"))
                response = _text(payload.get("response_id"))
                if turn is None or response is None:
                    raise ValueError(f"missing Codex response identity at line {line}")
                usage = payload.get("usage")
                measured = isinstance(usage, dict)
                usage = usage if measured else {}
                totals = TokenCounts(
                    **{name: _count(usage.get(key)) for name, key in _COUNTERS.items()}
                )
                cache_write = _count(usage.get("cache_write_input_tokens"))
                obs_id = f"response:{json.dumps((turn, response), separators=(',', ':'))}"
                snapshot = UsageSnapshot(
                    snapshot_id=obs_id,
                    scope=UsageScope.EXECUTION,
                    model=_text(payload.get("model")),
                    collected_at=timestamp,
                    source=UsageSource.PROVIDER_OBSERVED if measured else UsageSource.UNKNOWN,
                    completeness=Completeness.PARTIAL,
                    tokens=totals,
                    extra={"cache_write_tokens": cache_write} if cache_write is not None else {},
                )
                previous = responses.get((turn, response))
                if previous is not None:
                    if previous.model_dump(exclude={"collected_at"}) != snapshot.model_dump(
                        exclude={"collected_at"}
                    ):
                        raise ValueError(f"conflicting Codex response usage at line {line}")
                    continue
                responses[turn, response] = snapshot
                observations.append(
                    Observation(
                        id=obs_id,
                        parent_id=None,
                        record=ref,
                        kind="assistant",
                        recorded_at=timestamp,
                        usage=snapshot,
                    )
                )
            elif kind == "response_item" and payload.get("type") in (
                "custom_tool_call",
                "function_call",
            ):
                call_id, name = _text(payload.get("call_id")), _text(payload.get("name"))
                if call_id is None or name is None:
                    continue
                calls.setdefault(call_id, set()).add(name)
                observations.append(
                    Observation(
                        id=f"line:{line}",
                        parent_id=None,
                        record=ref,
                        kind="tool_call",
                        recorded_at=timestamp,
                        tool_call_id=call_id,
                        tool_name=name,
                    )
                )
            elif (
                kind == "event_msg"
                and payload.get("type") == "item_completed"
                and payload.get("thread_id") == session_id
            ):
                item = payload.get("item")
                if not isinstance(item, dict) or item.get("type") not in (
                    "FileChange",
                    "CommandExecution",
                ):
                    continue
                call_id = _text(item.get("id"))
                names = calls.get(call_id, set()) if call_id else set()
                status = item.get("status")
                observations.append(
                    Observation(
                        id=f"line:{line}",
                        parent_id=None,
                        record=ref,
                        kind="tool_result",
                        recorded_at=timestamp,
                        tool_call_id=call_id,
                        tool_name=next(iter(names)) if len(names) == 1 else None,
                        failed=False
                        if status == "completed"
                        else (True if status in ("failed", "declined") else None),
                    )
                )
    if session_id is None:
        raise ValueError("missing complete Codex rollout header")
    return ObservedSession(
        source_format=SOURCE_FORMAT,
        session_id=session_id,
        source_path=str(path.resolve()),
        source_prefix_sha256=digest.hexdigest(),
        complete_lines=count,
        ignored_partial_tail=tail,
        observations=observations,
        has_parent_session=has_parent,
    )


def read_codex_sessions(paths: list[Path] | None) -> list[ObservedSession]:
    """Require explicit local paths and one complete prefix per native rollout."""
    if not paths:
        raise ValueError("Supply at least one local Codex rollout path explicitly.")
    sessions = []
    seen = {}
    for path in paths:
        session = read_codex_session(path)
        identity = (session.source_prefix_sha256, session.ignored_partial_tail)
        if seen.setdefault(session.session_id, identity) != identity:
            raise ValueError("Conflicting Codex snapshots; select one file per native session.")
        sessions.append(session)
    return sessions
