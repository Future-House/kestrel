"""Advisory proposal reviews for native desktop save hooks."""

import fcntl
import hashlib
import json
import os
import stat
from collections import Counter
from pathlib import Path
from typing import Literal
from uuid import UUID

from kestrel.integrations.claude_session import read_claude_session
from kestrel.integrations.codex_session import codex_patch_targets, read_codex_session
from kestrel.verification import Status
from kestrel.verification.run import (
    ConfirmationChecks,
    ProposalReview,
    external_path,
    project_version,
    rerun_audit,
    rerun_inputs,
    review_digest,
)

BUDGET = 320
Harness = Literal["codex", "claude-code", "antigravity"]


def read_reviews(journal: Path) -> list[ProposalReview]:
    if not journal.is_file():
        raise ValueError("Expected a regular proposal review journal.")
    with journal.open("rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_SH)
        return [ProposalReview.model_validate_json(line) for line in stream]


def _path(root: Path, value: object) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    target = Path(os.path.abspath(root / value))
    if target.is_relative_to(root) and target.resolve() == target and target.is_file():
        return target
    return None


def _message(checks: ConfirmationChecks) -> tuple[str, str]:
    findings = [
        item
        for item in (checks.audit.findings if checks.audit else [])
        if item.requirement.level == "required"
    ]
    if checks.status == "complete":
        count = sum(len(item.comparisons or []) for item in findings)
        lead = (
            f"{count} reported values match the saved source."
            if count
            else ("Required review evidence passed.")
        )
        message = (
            lead + " Ask the scientist to review the endpoint change. See `kestrel run status`."
        )
    elif findings and checks.assessment is None:
        message = "Rerun evidence needs correction. Inspect `kestrel run status`."
    else:
        message = "Rerun evidence check unavailable. Inspect `kestrel run status` before review."
    changed = [
        [
            item.subject_id,
            item.requirement.id,
            item.status,
            item.detail,
            [value.model_dump(mode="json") for value in item.comparisons or []],
        ]
        for item in findings
        if item.status != Status.PASSED
    ]
    fingerprint = hashlib.sha256(json.dumps([message, checks.detail, changed]).encode()).hexdigest()
    return message, fingerprint


def review_hook(
    raw: bytes, project: Path, journal: Path, harness: Harness, *, isolated: bool = False,
) -> dict:
    event = json.loads(raw)
    root = project.parent
    if event.get("cwd") != str(root) or project.resolve() != project:
        return {}
    original = None
    step = None
    if harness == "antigravity":
        if (
            event.get("hookEventName") != "PostToolUse"
            or event.get("error")
            or event.get("workspacePaths") != [str(root)]
        ):
            return {}
        session, transcript = event.get("conversationId"), event.get("transcriptPath")
        if (
            not isinstance(session, str)
            or str(UUID(session)) != session
            or event.get("rootConversationId") not in {None, "", session}
            or not isinstance(transcript, str)
            or Path(transcript)
            != Path.home()
            / ".gemini/antigravity/brain"
            / session
            / ".system_generated/logs/transcript.jsonl"
        ):
            return {}
        call = event.get("toolCall")
        if not isinstance(call, dict) or call.get("name") not in {"write_file", "edit_file"}:
            return {}
        call_id = call.get("id")
        step = event.get("stepIdx")
        if type(step) is not int or step < 0:
            return {}
        args = call.get("args")
        targets = (_path(root, args.get("Path") if isinstance(args, dict) else None),)
        original = event.get("result")
    else:
        if event.get("hook_event_name") != "PostToolUse":
            return {}
        session, call_id = event.get("session_id"), event.get("tool_use_id")
        transcript = event.get("transcript_path")
        if harness == "codex":
            if event.get("tool_name") != "apply_patch":
                return {}
            targets, _ = codex_patch_targets(event, project)
        else:
            if event.get("tool_name") not in {"Write", "Edit", "MultiEdit"}:
                return {}
            targets = (_path(root, event["tool_input"].get("file_path")),)
    if not all(isinstance(value, str) and value for value in (session, call_id)):
        return {}
    spec, version = project_version(project)
    rerun = spec.protocol.rerun
    if rerun is None or root / rerun.review_artifact not in targets:
        return {}
    inputs = rerun_inputs(spec, project, allow_missing=True)
    assert inputs is not None
    digest = review_digest(version, inputs) if set(inputs) == set(rerun.inputs) else None
    checks = rerun_audit(project, version, inputs, changed=rerun.review_artifact, isolated=isolated)
    message, fingerprint = _message(checks)
    suffix = "\n\n" + message if isinstance(original, str) and original else message

    # Serialize the budget decision across parallel tool completions.
    journal = external_path(journal, project)
    fd = os.open(journal, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+", encoding="utf-8") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a regular proposal review journal.")
        fcntl.flock(stream, fcntl.LOCK_EX)
        previous = [
            entry
            for entry in map(ProposalReview.model_validate_json, stream)
            if (entry.project, entry.harness, entry.session) == (str(project), harness, session)
        ]
        sent = [entry for entry in previous if entry.feedback == "emitted"]
        cost = len(suffix.encode())
        feedback = "emitted"
        if harness == "antigravity" and not isinstance(original, str):
            feedback = "unavailable"
        elif sent and sent[-1].fingerprint == fingerprint:
            feedback = "unchanged"
        elif sum(row.context_bytes for row in sent) + cost > BUDGET:
            feedback = "budget"
        entry = ProposalReview(
            harness=harness,
            project=str(project),
            session=session,
            tool_call=call_id,
            transcript=transcript if isinstance(transcript, str) else None,
            hook_sha256=hashlib.sha256(raw).hexdigest(),
            review_digest=digest,
            project_sha256=version.project_sha256,
            input_sha256=inputs,
            checks=checks,
            fingerprint=fingerprint,
            context_bytes=cost if feedback == "emitted" else 0,
            feedback=feedback,
            context_sha256=hashlib.sha256(message.encode()).hexdigest()
            if feedback == "emitted"
            else None,
            turn_id=event.get("turn_id") if harness == "codex" else None,
            native_step=step,
        )
        stream.write(entry.model_dump_json() + "\n")
    if feedback != "emitted":
        return {}
    if harness == "antigravity":
        return {"overwriteResult": original + suffix}
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": message}}


def reconcile_trace(path: Path, reviews: list[ProposalReview]) -> None:
    """Record native Codex/Claude delivery evidence from an operator-selected finished trace."""
    harness = "codex" if path.name.startswith("rollout-") else "claude-code"
    read = read_codex_session if harness == "codex" else read_claude_session
    observed = read(path)
    relevant = [
        row for row in reviews if row.harness == harness and row.session == observed.session_id
    ]
    if not relevant or observed.ignored_partial_tail:
        raise ValueError("Expected a finished Codex or Claude trace for a proposal session.")
    counts = Counter()
    with path.open("rb") as stream:
        for line in stream:
            record = json.loads(line)
            if harness == "claude-code":
                attachment = record.get("attachment", {})
                if (
                    record.get("sessionId") != observed.session_id
                    or attachment.get("type") != "hook_additional_context"
                    or attachment.get("hookEvent") != "PostToolUse"
                ):
                    continue
                for message in attachment.get("content", []):
                    if isinstance(message, str):
                        key = (
                            attachment.get("toolUseID"),
                            hashlib.sha256(message.encode()).hexdigest(),
                        )
                        counts[key] += 1
            else:
                payload = record.get("payload", {})
                meta = payload.get("internal_chat_message_metadata_passthrough", {})
                if (
                    record.get("type") != "response_item"
                    or payload.get("role") != "developer"
                    or not isinstance(meta, dict)
                ):
                    continue
                for block, kind in zip(
                    payload.get("content", []),
                    meta.get("content_item_kinds", []),
                    strict=False,
                ):
                    message = block.get("text")
                    if kind == "hooks.additional_context" and isinstance(message, str):
                        counts[
                            (meta.get("turn_id"), hashlib.sha256(message.encode()).hexdigest())
                        ] += 1
    completed = {
        observation.tool_call_id
        for observation in observed.observations
        if observation.kind == "tool_result" and observation.failed is not True
    }
    for row in relevant:
        if row.feedback != "emitted":
            continue
        key = (row.turn_id if harness == "codex" else row.tool_call), row.context_sha256
        if row.tool_call in completed and counts[key]:
            counts[key] -= 1
            row.delivery = "recorded"
        else:
            row.delivery = "missing"
