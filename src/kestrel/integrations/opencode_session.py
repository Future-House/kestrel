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


def read_opencode_database(path: Path) -> list[ObservedSession]:
    """Read local session metadata from the OpenCode session_v2 SQLite store."""
    import sqlite3
    from contextlib import closing
    from datetime import UTC, datetime

    sessions = []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only = ON")
        db.execute("BEGIN")
        for session_id, workspace, parent, fork in db.execute(
            "SELECT id, directory, parent_id, fork_session_id FROM session_v2 ORDER BY id"
        ):
            observations = []
            digest = hashlib.sha256()
            rows = db.execute(
                """
                SELECT id, 'message', type, time_created, NULL, NULL
                FROM session_message WHERE session_id = ?
                UNION ALL
                SELECT message_id || ':' || ordinal, 'part', type, time_created,
                       json_extract(data, '$.tool'), json_extract(data, '$.state.status')
                FROM session_part WHERE session_id = ?
                ORDER BY 4, 2 DESC, 1
                """,
                (session_id, session_id),
            )
            line = 0
            for line, row in enumerate(rows, 1):
                identity, category, kind, timestamp, tool, status = row
                raw = json.dumps(row, separators=(",", ":")).encode()
                digest.update(raw + b"\n")
                if category == "message" and kind in {"user", "assistant"}:
                    observed = "user" if kind == "user" else "assistant_message"
                elif category == "part" and kind == "tool":
                    observed = "tool_result" if status in {"completed", "error"} else "tool_call"
                else:
                    continue
                observations.append(Observation(
                    id=identity, parent_id=None, kind=observed,
                    record=RecordRef(line=line, sha256=hashlib.sha256(raw).hexdigest()),
                    recorded_at=datetime.fromtimestamp(timestamp / 1000, UTC).isoformat(),
                    tool_name=_text(tool), failed=status == "error" if status else None,
                ))
            sessions.append(ObservedSession(
                source_format="opencode_db/v1", session_id=session_id, source_path=str(path),
                source_prefix_sha256=digest.hexdigest(), complete_lines=line,
                ignored_partial_tail=False, observations=observations, workspace=workspace,
                has_parent_session=bool(parent or fork),
            ))
    return sessions
