"""Read pinned Codex paginated rollouts and their linked audit receipts."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from uuid import UUID

from kestrel.integrations.advice import advisory_text
from kestrel.integrations.tool_details import exit_code, tool_command, tool_path
from kestrel.models.observation import (
    ModelTelemetry,
    Observation,
    ObservedSession,
    RecordedAdvisory,
    RecordRef,
)
from kestrel.models.usage import Completeness, TokenCounts, UsageScope, UsageSnapshot, UsageSource
from kestrel.verification import Audit

SOURCE_FORMAT = "codex_rollout/v1"
_DESKTOP_180 = "0.180.0-alpha.5.1"
_AUDIT_VERSIONS = {
    "0.176.0-alpha.11", "0.178.0-alpha.5", "0.179.0-alpha.5.1", "0.179.0", _DESKTOP_180,
}
_VERSIONS = {"0.174.0", *_AUDIT_VERSIONS}
_PATCH_HEADER = re.compile(r"\*\*\* (Add|Update) File: ([a-zA-Z0-9_][a-zA-Z0-9_.-]*)")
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


def _record(raw: bytes) -> tuple[object, dict, str | None]:
    record = json.loads(raw)
    if not isinstance(record, dict) or not isinstance(record.get("payload"), dict):
        raise ValueError("expected a Codex rollout record")
    return record.get("type"), record["payload"], _text(record.get("timestamp"))


def _paginated(kind: object, payload: dict, session_id: str | None) -> bool:
    return (
        kind == "session_meta"
        and session_id is not None
        and payload.get("id") == payload.get("session_id") == session_id
        and payload.get("history_mode") == "paginated"
    )


def _desktop_rollout_alias(path: Path, kind: object, payload: dict) -> bool:
    """A Desktop snapshot can have a rollout ID and a different app session ID."""
    identity, alias = _text(payload.get("id")), _text(payload.get("session_id"))
    if not (
        kind == "session_meta" and payload.get("history_mode") == "paginated"
        and payload.get("originator") == "Codex Desktop" and identity and alias
        and path.name.startswith("rollout-") and path.name.endswith(f"-{identity}.jsonl")
    ):
        return False
    try:
        return str(UUID(identity)) == identity and str(UUID(alias)) == alias
    except ValueError:
        return False


def _file_completion(kind: object, payload: dict, session_id: str) -> dict | None:
    if (
        kind != "event_msg"
        or payload.get("type") != "item_completed"
        or payload.get("thread_id") != session_id
    ):
        return None
    item = payload.get("item")
    return item if isinstance(item, dict) and item.get("type") == "FileChange" else None


def codex_patch_targets(event: dict, project: Path) -> tuple[tuple[Path, ...], Path]:
    """Bind completed root-level additions and updates to the native rollout."""
    if (
        event.get("tool_target_is_remote") is not False
        or event.get("parent_tool_use_id") is not None
    ):
        raise ValueError("expected a native local patch")
    tool_input = event.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        raise ValueError("expected a native patch payload")
    lines = command.splitlines()
    if len(lines) < 4 or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
        raise ValueError("expected a native add or update patch")
    root = project.parent
    if not project.is_absolute() or project.resolve() != project or event.get("cwd") != str(root):
        raise ValueError("patch is outside the approved study scope")

    actions = {}
    action = None
    wrote = False
    for line in lines[1:-1]:
        if header := _PATCH_HEADER.fullmatch(line):
            if action is not None and not wrote:
                raise ValueError("empty file patch")
            action, name = header.groups()
            target = root / name
            if (
                target in actions or target == project
                or target.resolve() != target or not target.is_file()
            ):
                raise ValueError("patch is outside the approved study scope")
            actions[target] = action
            wrote = False
        elif action and line.startswith(("+",) if action == "Add" else ("@@", " ", "+", "-")):
            wrote = True
        else:
            raise ValueError("unsupported patch body")
    if not actions or not wrote:
        raise ValueError("empty patch")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
    rollout = Path(event["transcript_path"])
    if (
        not rollout.is_absolute()
        or not rollout.is_relative_to(home / "sessions")
        or rollout.resolve() != rollout
        or not rollout.name.startswith("rollout-")
        or rollout.suffix != ".jsonl"
        or not rollout.is_file()
    ):
        raise ValueError("expected an active local Codex rollout")
    session_id, turn_id, call_id = map(
        _text, (event.get("session_id"), event.get("turn_id"), event.get("tool_use_id"))
    )
    if session_id is None or turn_id is None or call_id is None:
        raise ValueError("missing native patch identity")
    expected = {f"{'A' if action == 'Add' else 'M'} {target.name}"
                for target, action in actions.items()}
    response = event.get("tool_response")
    header = "Success. Updated the following files:\n"
    matched = re.fullmatch(
        r"Exit code: 0\nWall time: [0-9]+(?:\.[0-9]+)? seconds\nOutput:\n(.*)",
        response, re.S,
    ) if isinstance(response, str) else None
    stdout = matched[1] if matched else ""
    written = stdout.removeprefix(header).splitlines()
    if not stdout.startswith(header) or len(written) != len(expected) or set(written) != expected:
        raise ValueError("patch did not report a matching native success")
    receipt = None
    with rollout.open("rb") as stream:
        kind, meta, _ = _record(stream.readline())
        if not _paginated(kind, meta, session_id) or meta.get("cli_version") not in _AUDIT_VERSIONS:
            raise ValueError("unsupported Codex hook rollout")
        for raw in stream:
            if not raw.endswith(b"\n"):
                break
            kind, payload, _ = _record(raw)
            item = _file_completion(kind, payload, session_id)
            if item is None or payload.get("turn_id") != turn_id or item.get("id") != call_id:
                continue
            changes = item.get("changes")
            if (
                receipt is not None
                or item.get("status") != "completed"
                or item.get("stdout") != stdout
                or item.get("stderr") != ""
                or not isinstance(changes, dict)
                or set(changes) != {str(target) for target in actions}
                or any(
                    not isinstance(changes[str(target)], dict)
                    or changes[str(target)].get("type") != action.lower()
                    or changes[str(target)].get("move_path") is not None
                    for target, action in actions.items()
                )
            ):
                raise ValueError("native completion does not uniquely match the approved write")
            receipt = _receipt_path(rollout, hashlib.sha256(raw).hexdigest())
    if receipt is None:
        raise ValueError("missing completed native patch record")
    return tuple(actions), receipt


def _receipt_path(rollout: Path, completion: str) -> Path:
    return rollout.with_suffix(".kestrel") / f"{completion}.json"


def read_codex_audit(path: Path) -> Audit | None:
    if path.resolve() != path:
        raise ValueError("expected a local Codex audit receipt")
    if not path.is_file():
        return None
    return Audit.model_validate_json(path.read_bytes())


def save_codex_audit(path: Path, audit: Audit) -> Audit:
    """Publish at most one complete receipt per native completion; first write wins."""
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if path.resolve() != path:
        raise ValueError("expected a local Codex audit receipt")
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(audit.model_dump_json())
        try:
            os.link(tmp, path)
        except FileExistsError:
            saved = read_codex_audit(path)
            if saved is None:
                raise ValueError("missing Codex audit receipt") from None
            return saved
    finally:
        os.unlink(tmp)
    return audit


def read_codex_session(path: Path) -> ObservedSession:
    """Project saved response usage and tool records without fetching ancestor history."""
    digest = hashlib.sha256()
    session_id = None
    workspace = None
    has_parent = False
    read_receipts = False
    receipt_ids: set[str] = set()
    pending_advice: dict[str, Observation] = {}
    count = 0
    tail = False
    observations: list[Observation] = []
    responses: dict[tuple[str, str], UsageSnapshot] = {}
    calls: dict[str, set[str]] = {}
    requested: dict[str, tuple[str, RecordRef]] = {}
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.endswith(b"\n"):
                tail = True
                break
            try:
                kind, payload, timestamp = _record(raw)
            except (ValueError, UnicodeError) as exc:
                raise ValueError(f"invalid Codex record at complete line {line}") from exc
            digest.update(raw)
            count += 1
            if line == 1:
                session_id = _text(payload.get("id"))
                workspace = _text(payload.get("cwd"))
                version = _text(payload.get("cli_version"))
                strict_identity = _paginated(kind, payload, session_id)
                if version not in _VERSIONS or (
                    not strict_identity and not _desktop_rollout_alias(path, kind, payload)
                ):
                    raise ValueError("expected a supported Codex paginated rollout header")
                read_receipts = strict_identity and version in _AUDIT_VERSIONS
                header_sha256 = hashlib.sha256(raw).hexdigest()
                session_ids = {session_id, payload["session_id"]}
                has_parent = (
                    not strict_identity
                    or payload.get("forked_from_id") is not None
                    or payload.get("history_base") is not None
                )
                continue
            if kind == "session_meta":
                raise ValueError(f"unexpected Codex rollout header at line {line}")
            checksum = hashlib.sha256(raw).hexdigest()
            ref = RecordRef(line=line, sha256=checksum)
            if kind == "turn_context":
                turn, model = _text(payload.get("turn_id")), _text(payload.get("model"))
                if turn and model:
                    requested[turn] = (model, ref)
            elif (
                version == _DESKTOP_180 and kind == "event_msg"
                and payload.get("type") == "task_complete"
                and (turn := _text(payload.get("turn_id")))
                and payload.get("root_turn_id") == turn
            ):
                from kestrel.integrations.codex_handoff import review_handoff

                check = review_handoff(
                    path.resolve(), session_ids=session_ids, header_sha256=header_sha256,
                    turn=turn, workspace=workspace, record=ref, timestamp=timestamp,
                )
                if check is not None:
                    observations.append(check)
            elif kind == "event_msg" and payload.get("type") == "model_reroute":
                before, after = _text(payload.get("from_model")), _text(payload.get("to_model"))
                if before and after:
                    observations.append(Observation(
                        id=f"reroute:{line}", parent_id=None, record=ref, recorded_at=timestamp,
                        kind="model_reroute",
                        model_telemetry=ModelTelemetry(
                            requested_model=before, fallback_model=after,
                        ),
                    ))
            elif kind == "token_usage_record" and payload.get("thread_id") == session_id:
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
                selection = requested.get(turn)
                observations.append(
                    Observation(
                        id=obs_id,
                        parent_id=None,
                        record=ref,
                        kind="assistant",
                        recorded_at=timestamp,
                        usage=snapshot,
                        model_telemetry=ModelTelemetry(
                            requested_model=selection[0] if selection else None,
                            request_record=selection[1] if selection else None,
                            reported_model=snapshot.model,
                        ),
                    )
                )
            elif (
                kind == "response_item" and payload.get("type") == "message"
                and payload.get("role") == "developer"
            ):
                for part in payload.get("content") or []:
                    if (
                        isinstance(part, dict)
                        and (text := _text(part.get("text")))
                        and (check := pending_advice.pop(text, None))
                    ):
                        check.advisory = RecordedAdvisory(
                            message=text, record=ref, recorded_at=timestamp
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
                    *({"McpToolCall", "UserMessage", "AgentMessage", "Extension"}
                      if version == _DESKTOP_180 else set()),
                ):
                    continue
                call_id = _text(item.get("id"))
                if item["type"] in {"UserMessage", "AgentMessage", "Extension"}:
                    observations.append(Observation(
                        id=f"line:{line}", parent_id=None, record=ref, recorded_at=timestamp,
                        kind={
                            "UserMessage": "user", "AgentMessage": "assistant_message",
                            "Extension": "extension_activity",
                        }[item["type"]],
                    ))
                    continue
                names = calls.get(call_id, set()) if call_id else set()
                status = item.get("status")
                is_command = item.get("type") == "CommandExecution"
                if item["type"] == "McpToolCall":
                    tool = _text(item.get("tool"))
                elif len(names) == 1:
                    tool = next(iter(names))
                else:
                    tool = "exec_command" if is_command else "apply_patch"
                changes = item.get("changes")
                paths = list(changes) if isinstance(changes, dict) else []
                if is_command and isinstance(item.get("parsed_cmd"), list):
                    paths = [
                        part.get("path") for part in item["parsed_cmd"]
                        if isinstance(part, dict) and part.get("type") == "read"
                        and part.get("path")
                    ]
                observations.append(
                    Observation(
                        id=f"line:{line}",
                        parent_id=None,
                        record=ref,
                        kind="tool_result",
                        recorded_at=timestamp,
                        tool_call_id=call_id,
                        tool_name=tool,
                        tool_command=tool_command(item.get("command"), workspace or item.get("cwd"))
                        if is_command else None,
                        tool_path=(
                            tool_path(paths[0], workspace or item.get("cwd"))
                            if len(paths) == 1 else None
                        ),
                        tool_exit_code=exit_code(item.get("exit_code")) if is_command else None,
                        failed=False
                        if status == "completed"
                        else (True if status in ("failed", "declined") else None),
                    )
                )
                if (
                    read_receipts
                    and status == "completed"
                    and item.get("type") == "FileChange"
                    and checksum not in receipt_ids
                    and (saved := read_codex_audit(_receipt_path(path.resolve(), checksum)))
                    is not None
                ):
                    receipt_ids.add(checksum)
                    # The verified completion gives the tree a stable tool and artifact even
                    # when another native call name was recorded for the same identifier.
                    observations[-1].tool_name = "apply_patch"
                    observations[-1].workspace_path = saved.changed_path
                    check = Observation(
                        id=f"audit:{checksum}",
                        parent_id=f"line:{line}",
                        record=ref,
                        kind="verification",
                        origin="kestrel_reported",
                        recorded_at=timestamp,
                        tool_call_id=call_id,
                        tool_name="apply_patch",
                        tool_result_id=f"line:{line}",
                        audit=saved,
                        monitor_outcome="checked",
                    )
                    observations.append(check)
                    if text := advisory_text(saved):
                        pending_advice[text] = check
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
        workspace=workspace,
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
