"""Read Gemini CLI 0.72.0 main-session JSONL and its linked Kestrel audit receipts."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from kestrel.models.observation import Observation, ObservedSession, RecordRef
from kestrel.models.usage import Completeness, TokenCounts, UsageScope, UsageSnapshot, UsageSource
from kestrel.verification import Audit

_RECEIPT = re.compile(r"\[kestrel\.audit/v1:([0-9a-f]{64})\]\n?</hook_context>\s*\Z")


def _config() -> Path:
    configured = os.environ.get("GEMINI_CLI_HOME")
    return ((Path(configured).expanduser() if configured else Path.home()) / ".gemini").resolve()


def _receipts(path: Path) -> Path:
    return path.with_suffix(".kestrel")


def save_gemini_audit(event: dict, delivery: str, audit: Audit) -> str:
    """Save once per hook delivery without modifying the native transcript."""
    path = Path(event["transcript_path"])
    store = (_config() / "tmp").resolve()
    if (
        not path.is_absolute()
        or path.resolve() != path
        or not path.is_relative_to(store)
        or not path.is_file()
    ):
        raise ValueError("Gemini audit requires a local native transcript path")
    project, directory, name = path.relative_to(store).parts
    if (
        not project
        or directory != "chats"
        or not name.startswith("session-")
        or path.suffix != ".jsonl"
    ):
        raise ValueError("Gemini audit requires a main-session transcript")
    session_id = event["session_id"]
    with path.open("rb") as stream:
        header = json.loads(stream.readline(65536))
    if (
        not isinstance(header, dict)
        or header.get("kind") != "main"
        or header.get("sessionId") != session_id
        or header.get("projectHash")
        != hashlib.sha256(str(Path(event["cwd"]).resolve()).encode()).hexdigest()
    ):
        raise ValueError("Gemini audit transcript does not match the hook session and workspace")
    folder = _receipts(path)
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.resolve() != folder:
        raise ValueError("Gemini audit receipt directory must be local")
    final = folder / f"{delivery}.json"
    payload = {"session_id": session_id, "audit": audit.model_dump(mode="json")}
    fd, tmp = tempfile.mkstemp(dir=folder)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(payload, out, separators=(",", ":"))
        try:
            os.link(tmp, final)
        except FileExistsError:
            # A redelivery cannot replace a receipt for an earlier version of the evidence.
            saved = _receipt_audit(final, session_id)
            if saved is None or saved.model_dump(exclude={"elapsed_seconds"}) != audit.model_dump(
                exclude={"elapsed_seconds"}
            ):
                raise ValueError("Gemini audit delivery conflicts with its saved receipt") from None
    finally:
        os.unlink(tmp)
    return f"[kestrel.audit/v1:{delivery}]"


def _receipt_audit(path: Path, session_id: str) -> Audit | None:
    if path.resolve() != path or not path.is_file():
        return None
    payload = json.loads(path.read_bytes())
    if not isinstance(payload, dict) or payload.get("session_id") != session_id:
        raise ValueError("Gemini audit receipt does not match the selected session")
    return Audit.model_validate(payload.get("audit"))


def _receipt(call: dict, call_id: str) -> str | None:
    parts = call.get("result")
    if (
        call.get("name") != "write_file"
        or call.get("status") != "success"
        or not isinstance(parts, list)
    ):
        return None
    for part in parts:
        response = part.get("functionResponse") if isinstance(part, dict) else None
        if (
            not isinstance(response, dict)
            or response.get("id") != call_id
            or response.get("name") != "write_file"
        ):
            continue
        body = response.get("response")
        text = body.get("output") if isinstance(body, dict) else None
        match = _RECEIPT.search(text) if isinstance(text, str) else None
        if match:
            return match[1]
    return None


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _read(path: Path, *, expected_hash: str | None) -> ObservedSession | None:
    digest = hashlib.sha256()
    messages: dict[str, Observation] = {}
    results: dict[str, Observation] = {}
    receipts: dict[str, tuple[str, RecordRef]] = {}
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
                if receipt := _receipt(call, call_id):
                    receipts.setdefault(receipt, (call_id, reference))
    if session_id is None or workspace is None:
        raise ValueError("missing complete Gemini CLI main-session header")
    checks = []
    for receipt, (call_id, reference) in receipts.items():
        result = results[call_id]
        saved = _receipt_audit(_receipts(path.resolve()) / f"{receipt}.json", session_id)
        if saved is not None and not result.failed and result.tool_name == "write_file":
            checks.append(
                Observation(
                    id=f"audit:{receipt}",
                    parent_id=None,
                    kind="verification",
                    origin="kestrel_reported",
                    record=reference,
                    tool_name=result.tool_name,
                    tool_call_id=call_id,
                    tool_result_id=result.id,
                    audit=saved,
                    monitor_outcome="checked",
                )
            )
    observations = sorted(
        (*messages.values(), *results.values(), *checks), key=lambda o: (o.record.line, o.id)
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
        config = _config()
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
