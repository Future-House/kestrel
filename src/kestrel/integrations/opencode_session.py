"""Import directly recorded step token totals from one OpenCode 1.19.6 export."""

import hashlib
import json
from pathlib import Path

from kestrel.models.observation import Observation, ObservedSession, RecordRef
from kestrel.models.usage import Completeness, TokenCounts, UsageScope, UsageSnapshot, UsageSource


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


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
        steps = [part for part in parts if _object(part).get("type") == "step-finish"]
        step_ids = set()
        for part in steps:
            step_id = _text(part.get("id"))
            if (
                step_id is None
                or step_id in step_ids
                or part.get("messageID") != message
                or part.get("sessionID") != session
            ):
                raise ValueError("OpenCode export has an invalid or duplicate step identity")
            step_ids.add(step_id)
            total = _count(_object(part.get("tokens")).get("total"))
            obs_id = f"{message}:{step_id}"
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
        if not steps:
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
