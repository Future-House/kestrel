"""Read usage and typed tool completions from Gemini CLI 0.72.0 main-session JSONL."""

import hashlib
import json
import os
from pathlib import Path

from kestrel.models.observation import Observation, ObservedSession, RecordRef
from kestrel.models.usage import Completeness, TokenCounts, UsageScope, UsageSnapshot, UsageSource


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _read(path: Path, *, expected_hash: str | None) -> ObservedSession | None:
    digest = hashlib.sha256()
    messages: dict[str, Observation] = {}
    results: dict[str, Observation] = {}
    count = 0
    tail = False
    session_id = workspace = None
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.endswith(b"\n"):
                tail = True
                break
            try:
                row = json.loads(raw)
                if not isinstance(row, dict):
                    raise ValueError
            except (ValueError, UnicodeError) as exc:
                raise ValueError(f"invalid Gemini record at complete line {line}") from exc
            count += 1
            digest.update(raw)
            if line == 1:
                session_id, workspace = _text(row.get("sessionId")), _text(row.get("projectHash"))
                if session_id is None or workspace is None or row.get("kind") != "main":
                    raise ValueError("expected a Gemini CLI main-session JSONL header")
                if expected_hash is not None and workspace != expected_hash:
                    return None
                continue
            metadata = row.get("$set")
            if isinstance(metadata, dict):
                if ("sessionId" in metadata and metadata["sessionId"] != session_id) or (
                    "projectHash" in metadata and metadata["projectHash"] != workspace
                ):
                    raise ValueError(
                        "Gemini session or project identity changed; select an intact log."
                    )
                continue
            # Native patch records change content and tool-result bodies, ordering,
            # or visibility. They do not undo resource use already in saved rows.
            role = row.get("type")
            if role not in ("user", "gemini"):
                continue
            message_id = _text(row.get("id"))
            if message_id is None:
                raise ValueError(f"missing Gemini message identity at line {line}")
            previous = messages.get(message_id)
            kind = "assistant" if role == "gemini" else "user"
            if previous is not None and previous.kind != kind:
                raise ValueError(f"conflicting Gemini message role at line {line}")
            reference = RecordRef(line=line, sha256=hashlib.sha256(raw).hexdigest())
            timestamp = _text(row.get("timestamp"))
            tokens = row.get("tokens")
            usage = None
            if role == "gemini" and isinstance(tokens, dict):
                usage = UsageSnapshot(
                    snapshot_id=message_id,
                    scope=UsageScope.EXECUTION,
                    model=_text(row.get("model")),
                    source=UsageSource.PROVIDER_OBSERVED,
                    completeness=Completeness.PARTIAL,
                    tokens=TokenCounts(
                        input=_count(tokens.get("input")),
                        output=_count(tokens.get("output")),
                        total=_count(tokens.get("total")),
                        cached=_count(tokens.get("cached")) or None,
                        reasoning=_count(tokens.get("thoughts")) or None,
                    ),
                )
            # Gemini appends full revisions of a message as the tool state changes.
            # Keep the latest row with usage, preserving its exact source reference.
            if previous is None or usage is not None:
                messages[message_id] = Observation(
                    id=f"message:{message_id}",
                    parent_id=None,
                    kind=kind,
                    record=reference,
                    recorded_at=timestamp,
                    usage=usage,
                )
            calls = row.get("toolCalls") if role == "gemini" else None
            if not isinstance(calls, list):
                continue
            for call in calls:
                if not isinstance(call, dict) or call.get("status") not in ("success", "error"):
                    continue
                call_id, name = _text(call.get("id")), _text(call.get("name"))
                if call_id is None or name is None:
                    continue
                results[call_id] = Observation(
                    id=f"tool:{call_id}",
                    parent_id=None,
                    kind="tool_result",
                    record=reference,
                    recorded_at=_text(call.get("timestamp")),
                    tool_call_id=call_id,
                    tool_name=name,
                    failed=call["status"] == "error",
                )
    if session_id is None or workspace is None:
        raise ValueError("missing complete Gemini CLI main-session header")
    observations = sorted(
        (*messages.values(), *results.values()), key=lambda o: (o.record.line, o.id)
    )
    return ObservedSession(
        source_format="gemini_jsonl/v1",
        session_id=session_id,
        source_path=str(path.resolve()),
        source_prefix_sha256=digest.hexdigest(),
        complete_lines=count,
        ignored_partial_tail=tail,
        observations=observations,
    )


def read_gemini_sessions(
    paths: list[Path] | None, *, separate: bool = False
) -> list[ObservedSession]:
    """Select explicit files or use Gemini's local launch-project registry and hash."""
    directory = None
    project_hash = None
    if not paths:
        project = str(Path.cwd().resolve())
        project_hash = hashlib.sha256(project.encode()).hexdigest()
        configured = os.environ.get("GEMINI_CLI_HOME")
        config = (Path(configured).expanduser() if configured else Path.home()) / ".gemini"
        try:
            registry = json.loads((config / "projects.json").read_bytes())
            slug = registry["projects"][project]
        except (FileNotFoundError, KeyError, TypeError) as exc:
            raise ValueError(
                "No Gemini CLI registry entry for this directory; select files explicitly."
            ) from exc
        if not isinstance(slug, str) or Path(slug).name != slug or slug in ("", ".."):
            raise ValueError("Invalid Gemini CLI project directory name.")
        directory = config / "tmp" / slug / "chats"
        if directory.resolve() != config.resolve() / "tmp" / slug / "chats":
            raise ValueError(
                "Refusing to discover logs through a symlinked Gemini project directory."
            )
        paths = sorted(
            p for p in directory.glob("session-*.jsonl") if p.is_file() and not p.is_symlink()
        )
    selected = []
    snapshots = {}
    owners: dict[str, str] = {}
    for path in paths:
        session = _read(path, expected_hash=project_hash)
        if session is None:
            continue
        fingerprint = (session.source_prefix_sha256, session.ignored_partial_tail)
        if snapshots.setdefault(session.session_id, fingerprint) != fingerprint:
            raise ValueError("Conflicting Gemini snapshots; select one file per native session.")
        if not separate:
            for obs in session.observations:
                if obs.kind == "user":
                    continue  # Gemini can reuse a generated initial user message ID.
                if owners.setdefault(obs.id, session.session_id) != session.session_id:
                    raise ValueError(
                        "Gemini transcripts share native records; select one for usage."
                    )
        selected.append(session)
    if not selected:
        raise ValueError(f"No Gemini CLI main-session JSONL logs found in {directory}.")
    return selected
