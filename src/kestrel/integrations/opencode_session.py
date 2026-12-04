"""Import saved step token totals and Kestrel audits from an OpenCode 1.19.6 export."""

import hashlib
import json
from pathlib import Path

from kestrel.models.observation import Observation, ObservedSession, RecordRef
from kestrel.models.usage import Completeness, TokenCounts, UsageScope, UsageSnapshot, UsageSource
from kestrel.verification import Audit


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _saved_audit(part: object) -> object:
    tool = _object(part)
    state = _object(tool.get("state"))
    if (
        tool.get("type") == "tool"
        and tool.get("tool") == "write"
        and state.get("status") == "completed"
    ):
        return _object(state.get("metadata")).get("kestrel.audit/v1")
    return None


def read_opencode_session(path: Path) -> ObservedSession:
    """Read one compact export; its complete JSON document is the source record."""
    raw = path.read_bytes()
    if not raw or b"\n" in raw.removesuffix(b"\n"):
        raise ValueError(
            "Supply a compact OpenCode export (pipe through python -m json.tool --compact)."
        )
    export = _object(json.loads(raw))
    metadata = _object(export.get("info"))
    session = _text(metadata.get("id"))
    entries = export.get("messages")
    if session is None or metadata.get("version") != "1.19.6" or not isinstance(entries, list):
        raise ValueError("expected an OpenCode 1.19.6 session export")
    digest = hashlib.sha256(raw).hexdigest()
    ref = RecordRef(line=1, sha256=digest)
    observations = []
    seen = set()
    for entry in entries:
        info = _object(_object(entry).get("info"))
        message = _text(info.get("id"))
        if message is None or message in seen or info.get("sessionID") != session:
            raise ValueError("OpenCode export has an invalid or duplicate message identity")
        seen.add(message)
        if info.get("role") != "assistant":
            continue
        parts = entry.get("parts")
        if not isinstance(parts, list):
            raise ValueError("OpenCode assistant message lacks its saved parts")
        recorded = [
            part
            for part in parts
            if _object(part).get("type") == "step-finish" or _saved_audit(part) is not None
        ]
        part_ids = set()
        for part in recorded:
            step_id = _text(part.get("id"))
            if (
                step_id is None
                or step_id in part_ids
                or part.get("messageID") != message
                or part.get("sessionID") != session
            ):
                raise ValueError("OpenCode export has an invalid or duplicate part identity")
            part_ids.add(step_id)
            obs_id = f"{message}:{step_id}"
            if part.get("type") == "tool":
                call_id = _text(part.get("callID"))
                if call_id is None:
                    raise ValueError("OpenCode audit lacks its write call identity")
                observations.append(
                    Observation(
                        id=obs_id + ":verification",
                        parent_id=None,
                        kind="verification",
                        origin="kestrel_reported",
                        record=ref,
                        tool_name="write",
                        tool_call_id=call_id,
                        audit=Audit.model_validate(_saved_audit(part)),
                        monitor_outcome="checked",
                    )
                )
                continue
            total = _count(_object(part.get("tokens")).get("total"))
            # Message tokens can describe only the last step. The other token
            # counters and catalog cost can default to zero when not measured.
            observations.append(
                Observation(
                    id=obs_id,
                    parent_id=None,
                    kind="assistant",
                    record=ref,
                    usage=UsageSnapshot(
                        snapshot_id=obs_id,
                        scope=UsageScope.EXECUTION,
                        model=_text(info.get("modelID")),
                        provider=_text(info.get("providerID")),
                        source=UsageSource.PROVIDER_OBSERVED
                        if total is not None
                        else UsageSource.UNKNOWN,
                        completeness=Completeness.PARTIAL,
                        tokens=TokenCounts(total=total),
                    ),
                )
            )
        if not any(part.get("type") == "step-finish" for part in recorded):
            observations.append(
                Observation(
                    id=message,
                    parent_id=None,
                    kind="assistant",
                    record=ref,
                )
            )
    return ObservedSession(
        source_format="opencode_export/v1",
        session_id=session,
        source_path=str(path.resolve()),
        source_prefix_sha256=digest,
        complete_lines=1,
        ignored_partial_tail=False,
        observations=observations,
        has_parent_session=metadata.get("parentID") is not None,
    )
