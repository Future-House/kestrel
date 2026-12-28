"""Local Antigravity hook and transcript adapter for checked native writes."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field

from kestrel.integrations.advice import advisory_text
from kestrel.integrations.antigravity_handoff import (
    HANDOFF_SCHEMA,
    HandoffReceipt,
    pending_handoff_steps,
    stop_handoff_hook,
)
from kestrel.integrations.tool_details import exit_code, tool_command, tool_path
from kestrel.models.common import StrictModel
from kestrel.models.observation import Observation, ObservedSession, RecordedAdvisory, RecordRef
from kestrel.models.usage import (
    Completeness,
    CostAmount,
    CostKind,
    TokenCounts,
    UsageScope,
    UsageSnapshot,
    UsageSource,
)
from kestrel.verification import Audit, Project, audit
from kestrel.verification.builtins import BUILTINS

SOURCE_FORMAT = "antigravity_jsonl/v1"
_WRITES = {"write_file", "edit_file"}
_PRODUCTS = ("antigravity", "antigravity-cli", "antigravity-ide")
_WRITE_MARKERS = ("Created file.", "Overwrote file.", "Appended to file.")
_EDIT_MARKERS = ("Applied ", "Edited file.", "Successfully edited", "Replaced ")
_INJECTION = "The following system message was injected by a PreInvocation hook:\n"
_INJECTION_END = "\n</SYSTEM_MESSAGE>"


class Receipt(StrictModel):
    schema_version: Literal["kestrel.antigravity_audit/v1"] = "kestrel.antigravity_audit/v1"
    conversation: str
    step: int = Field(ge=0)
    tool: Literal["write_file", "edit_file"]
    tool_call_id: str
    audit: Audit
    advice: str | None = None


def _conversation(value: object) -> str:
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("Expected a native Antigravity conversation UUID.")
    return value


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    amount = float(value)
    return amount if math.isfinite(amount) and amount >= 0 else None


def _provider_cost(row: dict) -> CostAmount | None:
    usd = _number(row.get("cost_usd"))
    if usd is not None:
        return CostAmount(
            amount=usd,
            currency="USD",
            kind=CostKind.PROVIDER_OBSERVED,
            attribution_scope="antigravity_planner_response",
        )
    raw = row.get("cost")
    if isinstance(raw, dict):
        amount = _number(raw.get("amount") if "amount" in raw else raw.get("total"))
        currency = _text(raw.get("currency")) or "USD"
        if amount is not None:
            return CostAmount(
                amount=amount,
                currency=currency,
                kind=CostKind.PROVIDER_OBSERVED,
                attribution_scope="antigravity_planner_response",
            )
    return None


def _planner_usage(identity: str, row: dict) -> UsageSnapshot | None:
    # Antigravity reports cache_read_tokens separately from input_tokens, matching Claude.
    inp = _count(row.get("input_tokens"))
    out = _count(row.get("output_tokens"))
    cached = _count(row.get("cache_read_tokens"))
    reasoning = _count(row.get("reasoning_tokens"))
    if reasoning is None:
        reasoning = _count(row.get("thinking_tokens"))
    cost = _provider_cost(row)
    if inp is None and out is None and cached is None and reasoning is None and cost is None:
        return None
    total = (
        inp + out + (cached or 0)
        if inp is not None and out is not None
        else None
    )
    return UsageSnapshot(
        snapshot_id=identity,
        scope=UsageScope.EXECUTION,
        model=_text(row.get("model")),
        source=UsageSource.PROVIDER_OBSERVED,
        completeness=Completeness.PARTIAL,
        tokens=TokenCounts(
            input=inp,
            output=out,
            cached=cached,
            reasoning=reasoning,
            total=total,
        ),
        cost=cost,
    )


def _arg_str(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            return value
        if isinstance(decoded, str) and decoded:
            return decoded
    return value


def _native_receipt_dir(transcript_path: object, conversation: str, root: Path) -> Path | None:
    if not isinstance(transcript_path, str) or not transcript_path:
        return None
    transcript = Path(transcript_path)
    if not transcript.is_absolute() or transcript.name not in {
        "transcript.jsonl",
        "transcript_full.jsonl",
    }:
        return None
    home = Path.home()
    allowed = {
        home / ".gemini" / product / "brain" / conversation / ".system_generated" / "logs"
        for product in _PRODUCTS
    }
    if transcript.parent not in allowed:
        return None
    receipts = transcript.with_name("transcript.kestrel")
    if receipts.is_symlink() or receipts.parent.is_symlink():
        return None
    if os.path.abspath(receipts).startswith(str(root) + os.sep) or Path(
        os.path.abspath(receipts)
    ).is_relative_to(root):
        return None
    receipts.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not stat.S_ISDIR(receipts.lstat().st_mode) or receipts.resolve() != receipts:
        return None
    return receipts


def _receipt_dirs(path: Path) -> list[Path]:
    dirs = [path.with_suffix(".kestrel")]
    if path.name == "transcript_full.jsonl":
        canonical = path.with_name("transcript.kestrel")
        if canonical not in dirs:
            dirs.append(canonical)
    return dirs


def _workspace_trusted(root: Path, event: dict) -> Path | None:
    cwd_raw = event.get("cwd")
    if not isinstance(cwd_raw, str) or not cwd_raw:
        return None
    cwd = Path(cwd_raw)
    if not cwd.is_absolute() or cwd.resolve() != cwd or not cwd.is_relative_to(root):
        return None
    workspaces = event.get("workspacePaths")
    if not isinstance(workspaces, list) or not workspaces:
        return None
    trusted = False
    for entry in workspaces:
        if not isinstance(entry, str) or not entry:
            return None
        ws = Path(entry)
        if not ws.is_absolute() or ws.resolve() != ws:
            return None
        if root.is_relative_to(ws):
            trusted = True
    return cwd if trusted else None


def _hook(
    event: dict,
    project: Path,
    approval: Path | None,
    receipts: Path | None,
    phase: str,
    advise: bool,
    *,
    handoff_sha256: str | None = None,
):
    from kestrel.verification.run import check_approval, project_version

    if phase == "stop":
        if handoff_sha256 is None:
            return {}
        return stop_handoff_hook(
            event,
            project,
            handoff_sha256,
            approval,
            receipts_override=receipts,
            advisory=advise,
        )

    root = project.parent
    if project.resolve() != project:
        return {}
    cwd = _workspace_trusted(root, event)
    if cwd is None:
        return {}
    conversation = _conversation(event.get("conversationId"))
    if event.get("rootConversationId") not in {None, "", conversation}:
        return {}
    if receipts is None:
        receipts = _native_receipt_dir(event.get("transcriptPath"), conversation, root)
        if receipts is None:
            return {}
    elif receipts.resolve() != receipts or receipts.is_relative_to(root) or not receipts.is_dir():
        return {}
    if phase == "pre-invocation":
        if event.get("hookEventName") != "PreInvocation":
            return {}
        end = event.get("initialNumSteps")
        if type(end) is not int:
            return {}
        steps: list[dict] = []
        if handoff_sha256 is not None:
            steps.extend(pending_handoff_steps(receipts, conversation, advisory=advise))
        if not advise and handoff_sha256 is not None:
            return {"injectSteps": steps} if steps else {}
        if approval is not None:
            plan, version = project_version(project)
            check_approval(approval, project, version)
        else:
            plan = Project.model_validate_json(project.read_bytes())
            _, version = project_version(project)
        for path in sorted(receipts.glob(f"{conversation}-*.json")):
            item = Receipt.model_validate_json(path.read_bytes())
            if (
                not item.advice
                or item.step >= end
                or item.conversation != conversation
                or item.audit.protocol_sha256 != version.protocol_sha256
            ):
                continue
            try:
                with path.with_suffix(".issued").open("x", encoding="utf-8") as stream:
                    stream.write(datetime.now(UTC).isoformat())
            except FileExistsError:
                continue
            steps.append(
                {
                    "systemMessage": {
                        "systemMessage": item.advice,
                        "metadata": {"source": "kestrel", "toolCallId": item.tool_call_id},
                    }
                }
            )
        return {"injectSteps": steps} if steps else {}
    if approval is not None:
        plan, version = project_version(project)
        check_approval(approval, project, version)
    else:
        plan = Project.model_validate_json(project.read_bytes())
        _, version = project_version(project)
    if event.get("hookEventName") != "PostToolUse" or event.get("error"):
        return {}
    call = event.get("toolCall")
    if not isinstance(call, dict) or call.get("name") not in _WRITES:
        return {}
    args = call.get("args")
    name = _text(args.get("Path")) if isinstance(args, dict) else None
    step = event.get("stepIdx")
    call_id = _text(call.get("id"))
    if not name or not call_id or type(step) is not int or step < 0:
        return {}
    path = Path(os.path.abspath(cwd / name))
    if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
        return {}
    changed = None if path == project else path.relative_to(root)
    result = audit(plan, root, BUILTINS, changed_path=changed)
    if not result.findings:
        return {}
    advice = advisory_text(result) if advise else None
    receipt = Receipt(
        conversation=conversation,
        step=step,
        tool=call["name"],
        tool_call_id=call_id,
        audit=result,
        advice=advice,
    )
    receipt_path = receipts / f"{conversation}-{step:012d}.json"
    with receipt_path.open("x", encoding="utf-8") as stream:
        stream.write(receipt.model_dump_json())
    return {}


def _infer_tool(
    kind: object,
    code: int | None,
    content: str | None,
    calls: list[dict],
    results: list[Observation],
) -> str | None:
    if code is not None or kind in {"RUN_COMMAND", "COMMAND_STATUS"}:
        return "run_command"
    if content:
        if "\nShowing lines " in content or content.startswith("Showing lines "):
            return "read_file"
        tail = content.rstrip().rsplit("\n", 1)[-1]
        if tail in _WRITE_MARKERS:
            return "write_file"
        if any(tail.startswith(marker) for marker in _EDIT_MARKERS) and any(
            call.get("name") == "edit_file" for call in calls
        ):
            return "edit_file"
    if len(calls) == 1 and not results:
        name = calls[0].get("name")
        return name if isinstance(name, str) and name else None
    return None


def _receipt_matches_step(
    item: Receipt,
    row: dict,
    code: int | None,
    inferred_tool: str | None,
    calls: list[dict],
) -> bool:
    if row.get("type") != "GENERIC" or row.get("status") != "DONE" or code is not None:
        return False
    if inferred_tool is not None and inferred_tool != item.tool:
        return False
    if calls:
        matching_calls = [call for call in calls if call.get("name") == item.tool]
        if not matching_calls:
            return False
        if len(matching_calls) == 1 and item.audit.changed_path:
            args = matching_calls[0].get("args")
            raw_path = _arg_str(args.get("Path")) if isinstance(args, dict) else None
            if raw_path and Path(raw_path).name != Path(item.audit.changed_path).name:
                return False
    return True


def _attach_tool_details(calls: list[dict], results: list[Observation]) -> None:
    # The transcript lacks call IDs for ordinary results. Use only unique matches
    # within a planner response so mixed or parallel calls cannot cross-label results.
    for name in {result.tool_name for result in results if result.tool_name}:
        matching_calls = [call for call in calls if call.get("name") == name]
        matching_results = [result for result in results if result.tool_name == name]
        if len(matching_calls) != 1 or len(matching_results) != 1:
            continue
        args = matching_calls[0].get("args")
        if not isinstance(args, dict):
            continue
        result = matching_results[0]
        if name == "run_command":
            result.tool_command = tool_command(_arg_str(args.get("CommandLine")))
        if name in _WRITES or name == "read_file":
            result.tool_path = result.workspace_path or tool_path(_arg_str(args.get("Path")))


def read_antigravity_session(path: Path) -> ObservedSession:
    """Read a native Antigravity transcript in a UUID directory with optional Kestrel receipts."""
    folder = path.parent
    if folder.name == "logs" and folder.parent.name == ".system_generated":
        folder = folder.parent.parent
    conversation = _conversation(folder.name)
    known: dict[int, Receipt] = {}
    handoffs: dict[str, tuple[HandoffReceipt, bool]] = {}
    for receipts in _receipt_dirs(path):
        if receipts.is_symlink():
            raise ValueError("Antigravity receipt directory cannot be a symlink.")
        if not receipts.is_dir():
            continue
        for file in sorted(receipts.glob("*.json")):
            if file.is_symlink():
                raise ValueError("Antigravity receipt cannot be a symlink.")
            raw_bytes = file.read_bytes()
            if file.name.startswith("handoff-") or json.loads(raw_bytes).get(
                "schema_version"
            ) == HANDOFF_SCHEMA:
                handoff = HandoffReceipt.model_validate_json(raw_bytes)
                if handoff.conversation != conversation:
                    raise ValueError("Conflicting Antigravity handoff receipt.")
                warned = file.with_suffix(".warned").is_file()
                existing = handoffs.get(handoff.fingerprint)
                if existing is None or (warned and not existing[1]):
                    handoffs[handoff.fingerprint] = (handoff, warned)
                continue
            item = Receipt.model_validate_json(raw_bytes)
            if item.conversation != conversation or item.step in known:
                raise ValueError("Conflicting Antigravity audit receipt.")
            known[item.step] = item

    digest = hashlib.sha256()
    seen: dict[int, int] = {}
    delivered: dict[str, RecordedAdvisory] = {}
    observations = []
    count = 0
    tail = False
    last_ref: RecordRef | None = None
    last_stamp: str | None = None
    calls: list[dict] = []
    results: list[Observation] = []
    audit_obs: dict[int, tuple[Observation, Observation, str | None]] = {}
    ambiguous_steps: set[int] = set()
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.endswith(b"\n"):
                tail = True
                break
            digest.update(raw)
            count += 1
            row = json.loads(raw)
            step = row.get("step_index")
            if type(step) is not int or step < 0:
                raise ValueError(f"Invalid Antigravity step at line {line}.")
            occurrence = seen.get(step, 0) + 1
            seen[step] = occurrence
            stamp = _text(row.get("created_at"))
            ref = RecordRef(line=line, sha256=hashlib.sha256(raw).hexdigest())
            last_ref = ref
            last_stamp = stamp
            identity = f"step:{step}" if occurrence == 1 else f"step:{step}:line:{line}"
            kind = row.get("type")
            content = _text(row.get("content"))
            if kind == "SYSTEM_MESSAGE" and content and content.endswith(_INJECTION_END):
                _, separator, body = content.partition(_INJECTION)
                message = body.removesuffix(_INJECTION_END).strip()
                if separator and message.startswith("Kestrel verification (advisory):\n"):
                    delivered[message] = RecordedAdvisory(
                        message=message, record=ref, recorded_at=stamp
                    )
            if kind == "PLANNER_RESPONSE":
                usage = _planner_usage(identity, row)
                observations.append(
                    Observation(
                        id=identity,
                        parent_id=None,
                        record=ref,
                        kind="assistant",
                        recorded_at=stamp,
                        usage=usage,
                    )
                )
                _attach_tool_details(calls, results)
                calls = [call for call in row.get("tool_calls") or [] if isinstance(call, dict)]
                results = []
            elif kind == "USER_INPUT":
                _attach_tool_details(calls, results)
                calls = []
                results = []
                observations.append(
                    Observation(
                        id=identity, parent_id=None, record=ref, kind="user", recorded_at=stamp
                    )
                )
            elif kind in {"GENERIC", "COMMAND_STATUS", "RUN_COMMAND"}:
                item = known.get(step)
                code = exit_code(row.get("exit_code"))
                inferred = _infer_tool(kind, code, content, calls, results)
                usable = bool(
                    item
                    and step not in ambiguous_steps
                    and _receipt_matches_step(item, row, code, inferred, calls)
                )
                if usable and step in audit_obs:
                    prev_result, prev_audit, prev_inferred = audit_obs.pop(step)
                    ambiguous_steps.add(step)
                    observations.remove(prev_audit)
                    prev_result.tool_name = prev_inferred
                    prev_result.tool_call_id = None
                    prev_result.workspace_path = None
                    usable = False
                workspace_path = item.audit.changed_path if usable else None
                tool = item.tool if usable else inferred
                result = Observation(
                    id=identity,
                    parent_id=None,
                    record=ref,
                    kind="tool_result",
                    recorded_at=stamp,
                    tool_name=tool,
                    tool_call_id=item.tool_call_id if usable else None,
                    workspace_path=workspace_path,
                    tool_exit_code=code,
                    failed=True if row.get("status") in {"FAILED", "ERROR"} or code else None,
                )
                observations.append(result)
                results.append(result)
                if usable:
                    obs = Observation(
                        id=f"{identity}:audit",
                        parent_id=identity,
                        record=ref,
                        kind="verification",
                        origin="kestrel_reported",
                        recorded_at=stamp,
                        tool_name=item.tool,
                        tool_result_id=identity,
                        tool_call_id=item.tool_call_id,
                        audit=item.audit,
                        monitor_outcome="checked",
                    )
                    audit_obs[step] = (result, obs, inferred)
                    observations.append(obs)
    _attach_tool_details(calls, results)
    for step, (_, obs, _) in audit_obs.items():
        expected = known[step].advice
        match = delivered.get(expected.strip()) if expected else None
        if match and match.record.line > obs.record.line:
            obs.advisory = match
    if not count or last_ref is None:
        raise ValueError("Expected a nonempty Antigravity transcript.")
    for handoff, warned in sorted(
        handoffs.values(), key=lambda pair: (pair[0].recorded_at, pair[0].fingerprint)
    ):
        if handoff.verification_state == "incomplete" or handoff.audit is None:
            outcome: Literal["checked", "no_matching_subject", "unavailable"] = "unavailable"
            reason = handoff.incomplete_reason or "audit_unavailable"
        elif not handoff.audit.findings:
            outcome = "no_matching_subject"
            reason = None
        else:
            outcome = "checked"
            reason = (
                "in_session_warning_undelivered"
                if handoff.warning and handoff.delivery == "pending_user_markdown" and not warned
                else None
            )
        advisory_match = (
            delivered.get(handoff.advice.strip()) if handoff.advice else None
        )
        observations.append(
            Observation(
                id=f"handoff:{handoff.fingerprint[:16]}",
                parent_id=None,
                record=last_ref,
                kind="verification",
                origin="kestrel_reported",
                recorded_at=handoff.recorded_at or last_stamp,
                tool_name="handoff_audit",
                audit=handoff.audit,
                advisory=advisory_match,
                monitor_outcome=outcome,
                monitor_reason=reason,
            )
        )
    return ObservedSession(
        source_format=SOURCE_FORMAT,
        session_id=conversation,
        source_path=str(path.resolve()),
        source_prefix_sha256=digest.hexdigest(),
        complete_lines=count,
        ignored_partial_tail=tail,
        observations=observations,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--approval", type=Path, default=None)
    parser.add_argument("--receipts", type=Path, default=None)
    parser.add_argument("--event", choices=("post-tool", "pre-invocation", "stop"), required=True)
    parser.add_argument("--advisory", action="store_true")
    parser.add_argument("--handoff-sha256", default=None)
    options = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ValueError("Oversized hook envelope.")
        event = json.loads(raw)
        response = (
            _hook(
                event,
                options.project,
                options.approval,
                options.receipts,
                options.event,
                options.advisory,
                handoff_sha256=options.handoff_sha256,
            )
            if isinstance(event, dict)
            else {}
        )
    except (OSError, ValueError, TypeError):
        response = {}
    print(json.dumps(response))


if __name__ == "__main__":
    main()
