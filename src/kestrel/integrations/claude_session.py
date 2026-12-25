"""Read Claude Code project JSONL, one thread per file, without copying transcript content."""

import hashlib
import json
import math
import os
import re
from pathlib import Path

from kestrel.installation import _CLAUDE_MARKER
from kestrel.integrations.command_hooks import CLAUDE_WRITE_PATHS
from kestrel.integrations.tool_details import tool_command, tool_path
from kestrel.models.observation import (
    ModelTelemetry,
    Observation,
    ObservedSession,
    RecordedAdvisory,
    RecordRef,
)
from kestrel.models.usage import (
    ChildOverlap,
    Completeness,
    CostAmount,
    CostKind,
    ModelBreakdown,
    TokenCounts,
    UsageScope,
    UsageSnapshot,
    UsageSource,
)
from kestrel.verification import Audit


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _usage(message: dict, identity: str) -> UsageSnapshot | None:
    fields = message.get("usage")
    if not isinstance(fields, dict):
        return None
    received, output, cached, written = (
        _count(fields.get(key))
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        )
    )
    parts = [n for n in (received, output, cached, written) if n is not None]
    return UsageSnapshot(
        snapshot_id=identity,
        scope=UsageScope.EXECUTION,
        model=_text(message.get("model")),
        source=UsageSource.PROVIDER_OBSERVED,
        completeness=Completeness.PARTIAL,
        tokens=TokenCounts(
            input=received,
            output=output,
            cached=cached,
            total=sum(parts) if len(parts) == 4 else None,
        ),
        extra={"cache_write_tokens": written} if written is not None else {},
    )


def _model_tokens(fields: dict) -> tuple[TokenCounts, int | None]:
    received, output, cached, written = (
        _count(fields.get(key))
        for key in (
            "inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens",
        )
    )
    parts = (received, output, cached, written)
    return TokenCounts(
        input=received, output=output, cached=cached,
        total=None if None in parts else sum(parts),
    ), written


def _session_usage(row: dict, ref: RecordRef, *, current: bool) -> Observation:
    """Project Claude Code's cumulative session totals, which also cover subagent requests.

    The record is undocumented. A missing or unfamiliar field leaves that total empty and the
    snapshot's completeness unknown, so a reader can tell it from a session with no record.
    Claude Code computes the amount locally from list prices, so it stays an estimate.
    The record is excluded from additive usage because it repeats per-response counts.
    """

    def cost(value: object) -> CostAmount | None:
        if type(value) not in (int, float) or not 0 <= value < math.inf:
            return None
        return CostAmount(amount=value, currency="USD", kind=CostKind.ESTIMATE,
                          attribution_scope="claude_code_session")

    models, writes = [], []
    usage = row.get("modelUsage")
    for name, fields in (usage if isinstance(usage, dict) else {}).items():
        tokens, written = _model_tokens(fields if isinstance(fields, dict) else {})
        writes.append(written)
        models.append(ModelBreakdown(
            model=name, tokens=tokens,
            cost=cost(fields.get("costUSD")) if isinstance(fields, dict) else None,
        ))

    def total(field: str) -> int | None:
        counts = [getattr(item.tokens, field) for item in models]
        return sum(counts) if isinstance(usage, dict) and None not in counts else None

    amount = cost(row.get("totalCostUSD"))
    priced = row.get("hasUnknownModelCost")
    if amount is None or total("total") is None or type(priced) is not bool:
        completeness = Completeness.UNKNOWN
    else:
        completeness = (
            Completeness.COMPLETE if current and not priced else Completeness.PARTIAL
        )
    return Observation(
        id="session-usage",
        kind="session_usage",
        parent_id=None,
        record=ref,
        excluded_usage=True,
        usage=UsageSnapshot(
            snapshot_id="session-usage",
            scope=UsageScope.RUN,
            source=UsageSource.MIXED,
            completeness=completeness,
            child_overlap=ChildOverlap.OVERLAPPING,
            tokens=TokenCounts(**{
                field: total(field) for field in ("input", "output", "cached", "total")
            }),
            cost=amount,
            by_model=models,
            extra={"cache_write_tokens": sum(writes)} if writes and None not in writes else {},
        ),
    )


def _parent(path: Path, session: str) -> tuple[str, str | None, str]:
    """Identify what launched a subagent from the sidecar Claude Code saves beside it."""
    try:
        meta = json.loads(path.with_suffix(".meta.json").read_bytes())
    except (OSError, ValueError):
        meta = None
    if not isinstance(meta, dict):
        meta = {}
    outer, kind = _text(meta.get("parentAgentId")), _text(meta.get("agentType"))
    return (
        f"{session}/agent-{outer}" if outer else session,
        _text(meta.get("toolUseId")),
        f"{kind} subagent" if kind else "Subagent",
    )


def _read(path: Path, *, expected_workspace: str | None = None) -> ObservedSession | None:
    # Claude Code names a subagent transcript after the agent ID that every row repeats.
    agent = path.stem.removeprefix("agent-") if path.name.startswith("agent-") else None
    digest = hashlib.sha256()
    records: dict[str, str] = {}
    assistants: dict[str, Observation] = {}
    observations: list[Observation] = []
    tools: dict[str, set[str]] = {}
    tool_arguments: dict[str, tuple[str | None, str | None]] = {}
    tool_paths: dict[str, str] = {}
    draft_requests: dict[str, Observation] = {}
    audits: dict[str, tuple[Audit, RecordRef, str | None]] = {}
    monitors: dict[str, tuple[str, str | None, RecordRef]] = {}
    totals: dict[str | None, tuple[dict, RecordRef]] = {}
    last_response = 0
    deliveries: dict[str, list[RecordedAdvisory]] = {}
    count = 0
    tail = False
    session = None
    workspace = None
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
                raise ValueError(f"invalid Claude record at complete line {line}") from exc
            digest.update(raw)
            count += 1
            kind = row.get("type")
            if kind == "cost-state":
                # Totals are cumulative, so the last record supersedes earlier ones.
                # A record that names no session is unrecognized, so its values are not used.
                owner = _text(row.get("sessionId"))
                totals[owner] = (
                    row if owner else {},
                    RecordRef(line=line, sha256=hashlib.sha256(raw).hexdigest()),
                )
            if (
                row.get("isSidechain") is not (agent is not None)
                or (agent is not None and row.get("agentId") != agent)
            ):
                continue
            startup = row.get("attachment") if kind == "attachment" else None
            if (
                isinstance(startup, dict)
                and startup.get("type") == "hook_success"
                and startup.get("hookEvent") == "SessionStart"
                and startup.get("exitCode") == 0
                and (startup_session := _text(row.get("sessionId")))
            ):
                try:
                    receipt = json.loads(startup.get("stdout") or "{}")
                except (TypeError, ValueError):
                    receipt = {}
                if (
                    isinstance(receipt, dict)
                    and receipt.get("kestrel.protocol_start/v1") == "draft_requested"
                ):
                    draft_requests.setdefault(
                        startup_session,
                        Observation(
                            id="protocol-draft-requested",
                            kind="protocol_draft_requested",
                            parent_id=None,
                            origin="kestrel_reported",
                            record=RecordRef(line=line, sha256=hashlib.sha256(raw).hexdigest()),
                            recorded_at=_text(row.get("timestamp")),
                        ),
                    )
            if kind == "attachment" and session is not None and row.get("sessionId") == session:
                attachment = row.get("attachment")
                if not isinstance(attachment, dict) or attachment.get("hookEvent") != "PostToolUse":
                    continue
                call = _text(attachment.get("toolUseID"))
                if call is None:
                    continue
                if attachment.get("type") == "hook_additional_context":
                    content = attachment.get("content")
                    # Keep only candidate Kestrel advice, then verify it against the audit output.
                    if (
                        isinstance(content, list)
                        and len(content) == 1
                        and isinstance(content[0], str)
                        and len(content[0]) <= 4096
                        and content[0].startswith("Kestrel verification (advisory):\n")
                    ):
                        deliveries.setdefault(call, []).append(
                            RecordedAdvisory(
                                message=content[0],
                                record=RecordRef(line=line, sha256=hashlib.sha256(raw).hexdigest()),
                                recorded_at=_text(row.get("timestamp")),
                            )
                        )
                elif attachment.get("type") == "hook_non_blocking_error":
                    command = _text(attachment.get("command")) or ""
                    if _CLAUDE_MARKER in command and " --mode " in command:
                        monitors[call] = (
                            "unavailable", "audit_launch_failed",
                            RecordRef(line=line, sha256=hashlib.sha256(raw).hexdigest()),
                        )
                elif (
                    attachment.get("type") == "hook_success"
                    and attachment.get("exitCode") == 0
                    and (stdout := _text(attachment.get("stdout")))
                ):
                    try:
                        payload = json.loads(stdout)
                    except ValueError:
                        continue  # Other successful hooks need not return JSON.
                    if not isinstance(payload, dict):
                        continue
                    if isinstance(receipt := payload.get("kestrel.monitor/v1"), dict):
                        outcome = receipt.get("outcome")
                        monitors[call] = (
                            outcome if outcome == "no_matching_subject" else "unavailable",
                            _text(receipt.get("reason")),
                            RecordRef(line=line, sha256=hashlib.sha256(raw).hexdigest()),
                        )
                    if "kestrel.audit/v1" in payload:
                        audit = Audit.model_validate(payload["kestrel.audit/v1"])
                        context = payload.get("hookSpecificOutput")
                        advice = (
                            _text(context.get("additionalContext"))
                            if isinstance(context, dict)
                            else None
                        )
                        if call in audits and (audits[call][0], audits[call][2]) != (
                            audit,
                            advice,
                        ):
                            raise ValueError(
                                f"conflicting Claude audit for one tool call at line {line}"
                            )
                        audits.setdefault(
                            call,
                            (
                                audit,
                                RecordRef(line=line, sha256=hashlib.sha256(raw).hexdigest()),
                                advice,
                            ),
                        )
            if kind not in ("user", "assistant"):
                continue
            row_session, uuid = _text(row.get("sessionId")), _text(row.get("uuid"))
            message = row.get("message")
            if row_session is None or uuid is None or not isinstance(message, dict):
                raise ValueError(f"invalid Claude message identity at line {line}")
            if session is None:
                if expected_workspace is not None and row.get("cwd") != expected_workspace:
                    return None
                session = row_session
                workspace = _text(row.get("cwd"))
            if row_session != session:
                raise ValueError(f"mixed Claude session identities at line {line}")
            checksum = hashlib.sha256(raw).hexdigest()
            if uuid in records:
                if records[uuid] != checksum:
                    raise ValueError(f"conflicting Claude record identity at line {line}")
                continue
            records[uuid] = checksum
            ref = RecordRef(line=line, sha256=checksum)
            timestamp = _text(row.get("timestamp"))
            if kind == "assistant" and message.get("model") != "<synthetic>":
                last_response = line
                # Claude repeats one API response across content-block rows. Keep one
                # complete saved row, rather than combining counters from different rows.
                message_id = _text(message.get("id"))
                identity = f"response:{message_id}" if message_id else f"row:{uuid}"
                sample = _usage(message, identity) if message_id else None
                reason = _text(message.get("stop_reason"))
                telemetry = ModelTelemetry(
                    reported_model=_text(message.get("model")),
                    stop_reason=reason,
                    signal_record=ref if reason else None,
                    explicit_refusal=reason if reason == "refusal" else None,
                    truncated=(
                        reason == "max_tokens" if reason in {
                            "max_tokens", "end_turn", "stop_sequence", "tool_use", "refusal",
                        } else None
                    ),
                )
                current = Observation(
                    id=identity,
                    kind="assistant",
                    parent_id=None,
                    record=ref,
                    recorded_at=timestamp,
                    usage=sample,
                    model_telemetry=telemetry,
                )
                prior = assistants.get(identity)
                if prior is None or _usage_rank(current) > _usage_rank(prior):
                    assistants[identity] = current
                elif _usage_rank(current) == _usage_rank(prior) and current.usage != prior.usage:
                    raise ValueError(f"conflicting Claude response usage at line {line}")
                if prior and prior.model_telemetry and prior.model_telemetry.stop_reason:
                    if reason and prior.model_telemetry.stop_reason != reason:
                        raise ValueError(f"conflicting Claude stop reasons at line {line}")
                    assistants[identity].model_telemetry = prior.model_telemetry
                elif reason:
                    # The final stop metadata can arrive on a different row from usage.
                    assistants[identity].model_telemetry = telemetry
            elif kind == "user":
                observations.append(
                    Observation(
                        id=f"row:{uuid}",
                        kind="user",
                        parent_id=None,
                        record=ref,
                        recorded_at=timestamp,
                    )
                )
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for index, block in enumerate(content):
                if not isinstance(block, dict):
                    continue
                shape = block.get("type")
                if kind == "assistant" and shape == "tool_use":
                    call, name = _text(block.get("id")), _text(block.get("name"))
                    if call is None or name is None:
                        continue
                    tools.setdefault(call, set()).add(name)
                    args = block.get("input")
                    if isinstance(args, dict):
                        cwd = _text(row.get("cwd"))
                        details = (
                            tool_command(args.get("command"), cwd) if name == "Bash" else None,
                            tool_path(args.get(CLAUDE_WRITE_PATHS.get(name, "file_path")), cwd)
                            if name == "Read" or name in CLAUDE_WRITE_PATHS else None,
                        )
                        tool_arguments.setdefault(call, details)
                    if (
                        name in CLAUDE_WRITE_PATHS
                        and isinstance(args, dict)
                        and (file_path := _text(args.get(CLAUDE_WRITE_PATHS[name])))
                        and (cwd := _text(row.get("cwd")))
                    ):
                        local = Path(os.path.abspath(Path(cwd) / file_path))
                        if local.is_relative_to(cwd) and local != Path(cwd):
                            tool_paths.setdefault(call, local.relative_to(cwd).as_posix())
                    event, failed, denial = "tool_call", None, None
                elif kind == "user" and shape == "tool_result":
                    call = _text(block.get("tool_use_id"))
                    if call is None:
                        continue
                    names = tools.get(call, set())
                    name = next(iter(names)) if len(names) == 1 else None
                    failed = block.get("is_error")
                    failed = failed if type(failed) is bool else None
                    # Claude Code marks a refused permission on the row, not in the result.
                    denial = _text(row.get("toolDenialKind")) if failed else None
                    event = "tool_result"
                else:
                    continue
                command, target = tool_arguments.get(call, (None, None)) if name else (None, None)
                observations.append(
                    Observation(
                        id=f"block:{uuid}:{index}",
                        kind=event,
                        parent_id=None,
                        record=ref,
                        recorded_at=timestamp,
                        tool_call_id=call,
                        tool_name=name,
                        workspace_path=tool_paths.get(call),
                        tool_command=command,
                        tool_path=target,
                        failed=failed,
                        tool_denial=denial,
                    )
                )
    if session is None:
        raise ValueError("expected a Claude Code transcript with messages from its own thread")
    checks = []
    for result in observations:
        if (
            result.kind != "tool_result"
            or result.failed is True
            or result.tool_name not in CLAUDE_WRITE_PATHS
        ):
            continue
        saved = audits.pop(result.tool_call_id, None)
        monitor = monitors.pop(result.tool_call_id, None)
        if saved is None and monitor is not None:
            outcome, reason, ref = monitor
            checks.append(
                Observation(
                    id=f"{result.id}:verification",
                    parent_id=None,
                    kind="verification",
                    origin="kestrel_reported",
                    record=ref,
                    tool_name=result.tool_name,
                    tool_call_id=result.tool_call_id,
                    tool_result_id=result.id,
                    monitor_outcome=outcome,
                    monitor_reason=reason,
                )
            )
        if saved is not None:
            audit, ref, advice = saved
            delivery = next(
                (
                    item
                    for item in deliveries.get(result.tool_call_id, [])
                    if item.message == advice and item.record.line > ref.line
                ),
                None,
            )
            checks.append(
                Observation(
                    id=f"{result.id}:verification",
                    parent_id=None,
                    kind="verification",
                    origin="kestrel_reported",
                    record=ref,
                    tool_name=result.tool_name,
                    tool_call_id=result.tool_call_id,
                    tool_result_id=result.id,
                    audit=audit,
                    advisory=delivery,
                    monitor_outcome="checked",
                )
            )
    if saved_totals := [totals[owner] for owner in (session, None) if owner in totals]:
        record, ref = max(saved_totals, key=lambda item: item[1].line)
        observations.append(_session_usage(record, ref, current=ref.line > last_response))
    if session in draft_requests:
        observations.append(draft_requests[session])
    observations.extend((*assistants.values(), *checks))
    observations.sort(key=lambda o: (o.record.line, o.id))
    parent = call = label = None
    if agent is not None:
        parent, call, label = _parent(path, session)
        session = f"{session}/agent-{agent}"
    return ObservedSession(
        source_format="claude_jsonl/v1",
        workspace=workspace,
        session_id=session,
        parent_session_id=parent,
        parent_tool_call_id=call,
        label=label,
        source_path=str(path.resolve()),
        source_prefix_sha256=digest.hexdigest(),
        complete_lines=count,
        ignored_partial_tail=tail,
        observations=observations,
    )


def _usage_rank(observation: Observation) -> tuple[int, int]:
    if observation.usage is None:
        return (-1, 0)
    tokens = observation.usage.tokens
    return (tokens.output if tokens.output is not None else -1, 6 - len(tokens.missing_names()))


def read_claude_session(path: Path) -> ObservedSession:
    """Read one explicitly selected Claude Code session or subagent transcript."""
    session = _read(path)
    assert session is not None  # No workspace filter for explicitly selected files.
    return session


def read_claude_sessions(
    paths: list[Path] | None, *, separate: bool = False
) -> list[ObservedSession]:
    """Select explicit transcripts, or discover only the current launch directory's transcripts."""
    cwd = str(Path.cwd().resolve())
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    config = Path(configured).expanduser() if configured else Path.home() / ".claude"
    slug = re.sub(r"[^a-zA-Z0-9]", "-", cwd)
    directory = config / "projects" / slug
    candidates = paths or []
    if not paths and directory.resolve() == config.resolve() / "projects" / slug:
        candidates = sorted(
            p for p in directory.glob("*.jsonl") if p.is_file() and not p.is_symlink()
        )
    selected = []
    snapshots = {}
    owners: dict[str, str] = {}
    for path in candidates:
        # Project slugs can collide. The native record, not the slug, scopes discovery.
        session = _read(path, expected_workspace=None if paths else cwd)
        if session is None:
            continue
        fingerprint = (session.source_prefix_sha256, session.ignored_partial_tail)
        if snapshots.setdefault(session.session_id, fingerprint) != fingerprint:
            raise ValueError("Conflicting Claude snapshots; select one file per native session.")
        # A genuine Claude fork rewrites sessionId but retains copied message and
        # block identities. Mark overlapping snapshots, without guessing direction.
        if not separate:
            for obs in session.observations:
                if owners.setdefault(obs.id, session.session_id) != session.session_id:
                    raise ValueError(
                        "Claude transcripts share native records. Select one for usage, "
                        "or use report for separate summaries."
                    )
        selected.append(session)
    if not selected:
        raise ValueError(
            f"No Claude transcripts for this directory in {directory}; select files explicitly."
        )
    return selected
