"""Local Antigravity CLI hook and transcript adapter for checked native writes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field

from kestrel.integrations.advice import advisory_text
from kestrel.integrations.tool_details import exit_code, tool_command, tool_path
from kestrel.models.common import StrictModel
from kestrel.models.observation import Observation, ObservedSession, RecordedAdvisory, RecordRef
from kestrel.models.usage import Completeness, TokenCounts, UsageScope, UsageSnapshot, UsageSource
from kestrel.verification import Audit, audit
from kestrel.verification.builtins import BUILTINS

SOURCE_FORMAT = "antigravity_jsonl/v1"
_WRITES = {"write_file", "edit_file"}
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


def _hook(event: dict, project: Path, approval: Path, receipts: Path, phase: str, advise: bool):
    from kestrel.verification.run import check_approval, project_version

    root = project.parent
    if (
        project.resolve() != project
        or str(root) != event.get("cwd")
        or event.get("workspacePaths") != [str(root)]
        or receipts.resolve() != receipts
        or receipts.is_relative_to(root)
        or not receipts.is_dir()
    ):
        return {}
    conversation = _conversation(event.get("conversationId"))
    if event.get("rootConversationId") not in {None, "", conversation}:
        return {}
    plan, version = project_version(project)
    check_approval(approval, project, version)
    if phase == "pre-invocation":
        if event.get("hookEventName") != "PreInvocation":
            return {}
        end = event.get("initialNumSteps")
        if type(end) is not int:
            return {}
        steps = []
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
    path = Path(os.path.abspath(root / name))
    if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
        return {}
    result = audit(plan, root, BUILTINS, changed_path=path.relative_to(root))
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


def _attach_tool_details(calls: list[dict], results: list[Observation]) -> None:
    # The transcript lacks call IDs for ordinary results. Use only unique matches
    # within a planner response so mixed or parallel calls cannot cross-label results.
    for name in {result.tool_name for result in results}:
        matching_calls = [call for call in calls if call.get("name") == name]
        matching_results = [result for result in results if result.tool_name == name]
        if len(matching_calls) != 1 or len(matching_results) != 1:
            continue
        args = matching_calls[0].get("args")
        if not isinstance(args, dict):
            continue
        result = matching_results[0]
        if name == "run_command":
            result.tool_command = tool_command(args.get("CommandLine"))
        if name in _WRITES or name == "read_file":
            result.tool_path = result.workspace_path or tool_path(args.get("Path"))


def read_antigravity_session(path: Path) -> ObservedSession:
    """Read a CLI transcript copied into a UUID directory with optional Kestrel receipts."""
    folder = path.parent
    if folder.name == "logs" and folder.parent.name == ".system_generated":
        folder = folder.parent.parent
    conversation = _conversation(folder.name)
    receipts = path.with_suffix(".kestrel")
    known = {}
    for file in receipts.glob(f"{conversation}-*.json"):
        if file.is_symlink():
            raise ValueError("Antigravity receipt cannot be a symlink.")
        item = Receipt.model_validate_json(file.read_bytes())
        if item.conversation != conversation or item.step in known:
            raise ValueError("Conflicting Antigravity audit receipt.")
        known[item.step] = item

    digest = hashlib.sha256()
    seen = set()
    delivered: dict[str, RecordedAdvisory] = {}
    observations = []
    count = 0
    tail = False
    calls: list[dict] = []
    results: list[Observation] = []
    audit_obs = {}
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.endswith(b"\n"):
                tail = True
                break
            digest.update(raw)
            count += 1
            row = json.loads(raw)
            step = row.get("step_index")
            if type(step) is not int or step < 0 or step in seen:
                raise ValueError(f"Invalid Antigravity step at line {line}.")
            seen.add(step)
            stamp = _text(row.get("created_at"))
            ref = RecordRef(line=line, sha256=hashlib.sha256(raw).hexdigest())
            identity = f"step:{step}"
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
                # Antigravity reports cache reads separately from its input counter.
                # The shared cache field assumes the counter is a subset of input.
                counters = [row.get("input_tokens"), row.get("output_tokens")]
                inp, out = (v if type(v) is int and v >= 0 else None for v in counters)
                usage = None
                if inp is not None or out is not None:
                    usage = UsageSnapshot(
                        snapshot_id=identity,
                        scope=UsageScope.EXECUTION,
                        model=_text(row.get("model")),
                        source=UsageSource.PROVIDER_OBSERVED,
                        completeness=Completeness.PARTIAL,
                        tokens=TokenCounts(
                            input=inp,
                            output=out,
                            total=inp + out if inp is not None and out is not None else None,
                        ),
                    )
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
                observations.append(
                    Observation(
                        id=identity, parent_id=None, record=ref, kind="user", recorded_at=stamp
                    )
                )
            elif kind in {"GENERIC", "COMMAND_STATUS", "RUN_COMMAND"} or step in known:
                item = known.get(step)
                usable = item and row.get("status") == "DONE"
                workspace_path = item.audit.changed_path if usable else None
                code = exit_code(row.get("exit_code"))
                tool = (
                    item.tool if usable else "run_command"
                    if code is not None or kind in {"RUN_COMMAND", "COMMAND_STATUS"}
                    else "read_file" if content and "\nShowing lines " in content
                    else calls[0].get("name") if len(calls) == 1 and not results else None
                )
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
                    audit_obs[step] = obs
                    observations.append(obs)
    _attach_tool_details(calls, results)
    for step, obs in audit_obs.items():
        expected = known[step].advice
        match = delivered.get(expected.strip()) if expected else None
        if match and match.record.line > obs.record.line:
            obs.advisory = match
    if not count:
        raise ValueError("Expected a nonempty Antigravity transcript.")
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
    parser.add_argument("--approval", required=True, type=Path)
    parser.add_argument("--receipts", required=True, type=Path)
    parser.add_argument("--event", choices=("post-tool", "pre-invocation"), required=True)
    parser.add_argument("--advisory", action="store_true")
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
            )
            if isinstance(event, dict)
            else {}
        )
    except (OSError, ValueError, TypeError):
        response = {}
    print(json.dumps(response))


if __name__ == "__main__":
    main()
